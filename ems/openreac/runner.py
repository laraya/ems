"""Annual OpenReac voltage-control pipeline for KPG 193.

Per hour the IIDM network is reset to its base variant and updated with the
hourly net load, commitment, economic dispatch and hydro / pumped-storage
output. Then

Pass 1  reactive OPF with the 13 switched shunts as variable (continuous
        susceptance, rounded to the nearest section)
Phase B daily discretisation of the shunt sections with a switching limit
        (dynamic programming, shared with ``ems.vsc``)
Pass 2  reactive OPF with the shunt sections fixed -> generator voltage targets

The reactive OPF is OpenReac's ACOPF: by default the open-source Pyomo/Ipopt
port in ``pyomo_reac`` (``backend = "pyomo"``), or the original AMPL
implementation through pypowsybl (``backend = "ampl"``).
Verify  OpenLoadFlow AC load flow with reactive limits

``mode = "baseline"`` skips OpenReac: case voltage targets, switched shunts
off. It runs without AMPL and serves as the reference case.
"""

from __future__ import annotations

import json
import logging
import multiprocessing as mp
import pickle
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from ems.vsc.dataset import HOURS, DayProfile, KPGDataset
from ems.vsc.shunt import count_switches, schedule_device

from .config import ORConfig
from .dispatch import economic_dispatch
from .iidm import (BASE_KV, G_VG, build_network, bus_id, conv_gen_id, neutral_tap, shunt_id, tap_steps,
                   voltage_limits)
from .taps import schedule_taps, tap_operations

log = logging.getLogger(__name__)
BASE_VARIANT, WORK_VARIANT = "InitialState", "hour"


def _ts(year: int, day: int, hour: int) -> datetime:
    return datetime(year, 1, 1) + timedelta(days=day - 1, hours=hour - 1)


class HourlyModel:
    """One IIDM network plus the hourly update / OpenReac / load-flow steps."""

    def __init__(self, ds: KPGDataset, cfg: ORConfig):
        import pypowsybl as pp  # imported lazily so ems.vsc does not need it

        self.pp = pp
        self.ds, self.cfg = ds, cfg
        self.n = build_network(ds, cfg)
        case = ds.case
        self.kv = case["bus"][:, BASE_KV]
        self.conv_ids = [conv_gen_id(int(g)) for g in ds.gen_ids]
        gb = case["gen"][:, 0].astype(int)
        self.conv_vset = np.array([case["gen"][i, G_VG] * self.kv[ds.bus_index[b]] for i, b in enumerate(gb)])
        gc = case["gencost"]
        self.cost_a, self.cost_b = gc[:, 4], gc[:, 5]
        self.pmin, self.pmax = case["gen"][:, 9], case["gen"][:, 8]
        gens = self.n.get_generators()
        self.hydro_ids = [g for g in gens.index if g[0] == "H"]
        self.psh_ids = [g for g in gens.index if g[0] == "P"]
        self.switched = [shunt_id(d.bus_id) for d in ds.switched_shunts]
        self.fixed = [shunt_id(d.bus_id) for d in ds.fixed_shunts]
        self.main_buses = [bus_id(int(b)) for b in ds.bus_ids]
        self.case_vmin, self.case_vmax = case["bus"][:, 12], case["bus"][:, 11]
        self.band_vmin, self.band_vmax = voltage_limits(ds, cfg)
        # auxiliary voltage-class buses (busbars of the other voltage inside a
        # substation): same limits as the main buses of their nominal voltage
        vl = self.n.get_voltage_levels()
        aux = vl[vl.index.str.contains("x")]
        self.aux_vl, self.aux_kv = list(aux.index), aux.nominal_v.to_numpy()
        lvl = self.kv.astype(int)

        def per_kv(vals, agg):
            table = {k: agg(vals[lvl == k]) for k in np.unique(lvl)}
            return np.array([table[int(k)] for k in self.aux_kv])

        self.aux_band = (per_kv(self.band_vmin, np.max), per_kv(self.band_vmax, np.min))
        self.aux_case = (per_kv(self.case_vmin, np.min), per_kv(self.case_vmax, np.max))
        # on-load tap changers
        self.taps = list(self.n.get_ratio_tap_changers().index) if cfg.tap_control else []
        self.tap_rho = tap_steps(cfg) if cfg.tap_control else np.array([1.0])
        self.tap_neutral = neutral_tap(cfg) if cfg.tap_control else 0
        tr = self.n.get_2_windings_transformers()
        self.tap_meta = tr.loc[self.taps, ["rated_u1", "rated_u2", "voltage_level2_id"]] if self.taps else None
        self.lf_params = pp.loadflow.Parameters(
            use_reactive_limits=True, distributed_slack=True,
            balance_type=pp.loadflow.BalanceType.PROPORTIONAL_TO_GENERATION_P_MAX)

    # ------------------------------------------------------------------
    def set_hour(self, prof: DayProfile, hour: int, sections: list[int] | None,
                 taps: list[int] | None = None) -> dict:
        ds, n, h = self.ds, self.n, hour - 1
        n.clone_variant(BASE_VARIANT, WORK_VARIANT, True)
        n.set_working_variant(WORK_VARIANT)

        p_load = prof.demand_p[h] - prof.pv[h] * ds.cap_solar - prof.wind[h] * ds.cap_wind
        n.update_loads(id=[f"L{b}" for b in ds.bus_ids], p0=p_load, q0=prof.demand_q[h])

        hp = {f"H{b}": prof.hydro[h, i] * ds.cap_hydro[i] for i, b in enumerate(ds.bus_ids) if ds.cap_hydro[i] > 0}
        pp_ = {f"P{b}": prof.psh[h, i] * ds.cap_psh[i] for i, b in enumerate(ds.bus_ids) if ds.cap_psh[i] > 0}
        hyd = {**hp, **pp_}
        n.update_generators(id=list(hyd), target_p=list(hyd.values()),
                            connected=[abs(v) > 1e-6 for v in hyd.values()])

        on = prof.commitment[h]
        demand = (p_load.sum() - sum(hyd.values())) * (1 + self.cfg.loss_factor)
        ed = economic_dispatch(self.cost_a, self.cost_b, self.pmin, self.pmax, on, demand)
        n.update_generators(id=self.conv_ids, target_p=ed.p, connected=on.tolist(),
                            target_v=self.conv_vset)

        if sections is not None:
            n.update_shunt_compensators(id=self.switched, section_count=list(sections))
        if taps is not None and self.taps:
            n.update_ratio_tap_changers(id=self.taps, tap=[int(t) for t in taps])
        return {"dispatch_status": ed.status, "lambda": ed.marginal_cost, "demand_mw": float(demand)}

    def _set_limits(self, vmin: np.ndarray, vmax: np.ndarray, aux: tuple[np.ndarray, np.ndarray]) -> None:
        ids = [f"VL{b}" for b in self.ds.bus_ids] + self.aux_vl
        kv = np.r_[self.kv, self.aux_kv]
        self.n.update_voltage_levels(id=ids, low_voltage_limit=np.r_[vmin, aux[0]] * kv,
                                     high_voltage_limit=np.r_[vmax, aux[1]] * kv)

    def openreac(self, variable_shunts: bool, variable_taps: bool = False) -> tuple[bool, str, dict]:
        """Run the reactive OPF on the working variant and apply its results.

        Tries the operating band first, then (optionally) the case limits.
        """
        attempts = [("band", self.band_vmin, self.band_vmax, self.aux_band)]
        if self.cfg.fallback_to_case_limits:
            attempts.append(("case_limits", self.case_vmin, self.case_vmax, self.aux_case))
        indicators: dict = {}
        variable_taps = variable_taps and bool(self.taps)
        for k, (name, vmin, vmax, aux) in enumerate(attempts):
            self._set_limits(vmin, vmax, aux)
            if self.cfg.backend == "pyomo":
                ok, indicators = self._run_pyomo(variable_shunts, variable_taps)
            else:
                ok, indicators = self._run_ampl(variable_shunts, variable_taps)
            if not ok:
                continue
            # A solution that needs reactive slack ("investment") does not hold
            # these limits with the real equipment: try the next, wider limits.
            slack = abs(float(indicators.get("slack_pos_mvar", 0) or 0)) + abs(
                float(indicators.get("slack_neg_mvar", 0) or 0))
            if slack > self.cfg.max_reactive_slack_mvar and k < len(attempts) - 1:
                continue
            return True, name if slack <= self.cfg.max_reactive_slack_mvar else f"{name}+slack", indicators
        return False, "failed", indicators

    def _run_pyomo(self, variable_shunts: bool, variable_taps: bool) -> tuple[bool, dict]:
        from . import pyomo_reac

        cfg = self.cfg
        # warm start from a load flow (OpenReac starts from a DC load flow)
        self.pp.loadflow.run_ac(self.n, self.lf_params)
        opts = pyomo_reac.ReacOptions(
            coeff_alpha=cfg.active_power_variation_rate,
            penalty_units_reactive=cfg.penalty_units_reactive,
            reactive_slack_buses=cfg.reactive_slack_buses_mode,
            penalty_transfo_ratio=cfg.penalty_transfo_ratio,
            ipopt_executable=cfg.ipopt_executable,
        )
        opts.ipopt_options.update(cfg.ipopt_options)
        r = pyomo_reac.solve(self.n, opts, self.switched if variable_shunts else None,
                             self.taps if variable_taps else None)
        ind = {"final_status": r.status, "objective_value": r.objective,
               "slack_pos_mvar": r.slack_pos_mvar, "slack_neg_mvar": r.slack_neg_mvar}
        if r.ok:
            pyomo_reac.apply(self.n, r)
        return r.ok, ind

    def _run_ampl(self, variable_shunts: bool, variable_taps: bool) -> tuple[bool, dict]:
        import pypowsybl.voltage_initializer as vi

        cfg = self.cfg
        p = vi.VoltageInitializerParameters()
        if variable_shunts:
            p.add_variable_shunt_compensators(self.switched)
        if variable_taps:
            p.add_variable_two_windings_transformers(self.taps)
        p.set_penalty_transfo_ratio(cfg.penalty_transfo_ratio)
        p.set_active_power_variation_rate(cfg.active_power_variation_rate)
        p.set_penalty_units_reactive(cfg.penalty_units_reactive)
        p.set_low_impedance_threshold(1e-6)  # keep the 1e-5 pu auxiliary transformers
        p.set_reactive_slack_buses_mode(getattr(vi.VoltageInitializerReactiveSlackBusesMode,
                                                cfg.reactive_slack_buses_mode))
        p.set_log_level_ampl(getattr(vi.VoltageInitializerLogLevelAmpl, cfg.log_level_ampl))
        p.set_log_level_solver(getattr(vi.VoltageInitializerLogLevelSolver, cfg.log_level_solver))
        res = vi.run(self.n, p)
        ok = res.status == vi.VoltageInitializerStatus.OK
        if ok:
            res.apply_all_modifications(self.n)
        return ok, dict(res.indicators)

    def switched_sections(self) -> np.ndarray:
        sh = self.n.get_shunt_compensators()
        return sh.loc[self.switched, "section_count"].to_numpy(int)

    def tap_positions(self) -> np.ndarray:
        if not self.taps:
            return np.zeros(0, int)
        return self.n.get_ratio_tap_changers().loc[self.taps, "tap"].to_numpy(int)

    def loadflow(self) -> dict:
        pp = self.pp
        r = pp.loadflow.run_ac(self.n, self.lf_params)[0]
        b = self.n.get_buses().set_index("voltage_level_id")
        vm = b.loc[[f"VL{x}" for x in self.ds.bus_ids], "v_mag"].to_numpy() / self.kv
        vm_aux = b.loc[self.aux_vl, "v_mag"].to_numpy() / self.aux_kv
        g = self.n.get_generators(all_attributes=True)
        g = g[g.connected]
        q_inj = -g.q
        at_lim = ((q_inj >= g.max_q - 1e-3) | (q_inj <= g.min_q + 1e-3)) & (g.max_q - g.min_q > 1e-3)
        return {"status": r.status.name, "vm": vm, "vm_aux": vm_aux, "gens": g, "q_limited": at_lim,
                "losses_mw": float(-g.p.sum() - self.n.get_loads().p.sum())}


# ---------------------------------------------------------------------------
_M: HourlyModel | None = None


def _init(cfg: ORConfig) -> None:
    global _M
    _M = HourlyModel(KPGDataset(cfg.year_root, cfg.year), cfg)


def _pass1_day(day: int, out: Path) -> tuple[int, dict]:
    m = _M
    prof = m.ds.day(day)
    nsw, ntap = len(m.switched), len(m.taps)
    sec, status, info = np.zeros((HOURS, nsw), int), [], []
    taps = np.full((HOURS, ntap), m.tap_neutral, int)
    for h in range(1, HOURS + 1):
        info.append(m.set_hour(prof, h, None))
        if m.cfg.mode == "openreac":
            ok, relax, _ = m.openreac(variable_shunts=True, variable_taps=m.cfg.tap_control)
            status.append(relax)
            sec[h - 1] = m.switched_sections() if ok else -1
            taps[h - 1] = m.tap_positions() if ok else -1
        else:
            status.append("baseline")
    with open(out / f"day_{day:03d}.pkl", "wb") as fh:
        pickle.dump({"sections": sec, "taps": taps, "status": status, "dispatch": info}, fh)
    return day, {"failed": status.count("failed")}


def _pass2_day(day: int, sections: np.ndarray, taps: np.ndarray, p1_dir: Path, out: Path) -> tuple[int, dict]:
    m = _M
    ds = m.ds
    with open(p1_dir / f"day_{day:03d}.pkl", "rb") as fh:
        p1 = pickle.load(fh)
    prof = ds.day(day)
    gen_rows, bus_rows, summ = [], [], []
    for h in range(1, HOURS + 1):
        ts = _ts(ds.year, day, h)
        t0 = time.perf_counter()
        m.set_hour(prof, h, sections[h - 1], taps[h - 1] if m.taps else None)
        if m.cfg.mode == "openreac":
            ok, relax, ind = m.openreac(variable_shunts=False, variable_taps=False)
        else:
            ok, relax, ind = True, "baseline", {}
        lf = m.loadflow()
        g = lf["gens"]
        bus_kv = {f"VL{b}": m.kv[i] for i, b in enumerate(ds.bus_ids)}
        for gid, row in g.iterrows():
            gen_rows.append((ts, day, h, gid, int(row.voltage_level_id[2:]), -row.p, -row.q,
                             row.target_v / bus_kv[row.voltage_level_id], bool(lf["q_limited"][gid])))
        vm = lf["vm"]
        vm_aux = lf["vm_aux"]
        bus_rows.append(vm)
        lo = np.maximum(m.band_vmin, m.case_vmin)
        hi = np.minimum(m.band_vmax, m.case_vmax)
        summ.append({
            "timestamp": ts, "day": day, "hour": h,
            "pass1": p1["status"][h - 1], "pass2": relax, "loadflow": lf["status"],
            "dispatch": p1["dispatch"][h - 1]["dispatch_status"],
            "losses_mw": lf["losses_mw"],
            "vmin_pu": float(np.nanmin(vm)), "vmax_pu": float(np.nanmax(vm)),
            "n_bus_outside_band": int(((vm < lo - 1e-4) | (vm > hi + 1e-4)).sum()),
            "n_bus_outside_limits": int(((vm < m.case_vmin - 1e-4) | (vm > m.case_vmax + 1e-4)).sum()),
            "n_aux_bus_outside_band": int(((vm_aux < m.aux_band[0] - 1e-4) | (vm_aux > m.aux_band[1] + 1e-4)).sum()),
            "aux_vmin_pu": float(np.nanmin(vm_aux)) if len(vm_aux) else np.nan,
            "aux_vmax_pu": float(np.nanmax(vm_aux)) if len(vm_aux) else np.nan,
            "n_units_q_limited": int(lf["q_limited"].sum()),
            "n_units_online": int(len(g)),
            "seconds": time.perf_counter() - t0,
            **{f"or_{k}": v for k, v in ind.items() if k in ("final_status", "objective_value",
                                                              "slack_pos_mvar", "slack_neg_mvar")},
        })
    gen_df = pd.DataFrame(gen_rows, columns=["timestamp", "day", "hour", "unit_id", "bus_id",
                                             "p_mw", "q_mvar", "v_set_pu", "q_limited"])
    bus_df = pd.DataFrame(np.array(bus_rows), columns=ds.bus_ids)
    bus_df.insert(0, "timestamp", [_ts(ds.year, day, h) for h in range(1, HOURS + 1)])
    with open(out / f"day_{day:03d}.pkl", "wb") as fh:
        pickle.dump({"gen": gen_df, "bus": bus_df, "summary": pd.DataFrame(summ)}, fh)
    return day, {"failed": sum(s["pass2"] == "failed" for s in summ)}


def _parallel(fn, days, args, cfg: ORConfig, label: str) -> None:
    t0 = time.time()
    if cfg.workers <= 1:
        _init(cfg)
        for i, d in enumerate(days, 1):
            _, info = fn(d, *args(d))
            log.info("%s day %d %s (%d/%d, %.0fs)", label, d, info, i, len(days), time.time() - t0)
        return
    ctx = mp.get_context("spawn")  # the PowSyBl native library is not fork-safe
    with ProcessPoolExecutor(cfg.workers, mp_context=ctx, initializer=_init, initargs=(cfg,)) as ex:
        futs = [ex.submit(fn, d, *args(d)) for d in days]
        for i, f in enumerate(as_completed(futs), 1):
            d, info = f.result()
            log.info("%s day %d %s (%d/%d, %.0fs)", label, d, info, i, len(days), time.time() - t0)


def discretise_taps(m_taps: list[str], cfg: ORConfig, year: int, days: list[int], p1_dir: Path,
                    meta: pd.DataFrame | None) -> tuple[dict, pd.DataFrame]:
    """Daily OLTC schedules with an operation budget, carried across days."""
    n_pos = cfg.tap_positions
    neutral = neutral_tap(cfg)
    rho = tap_steps(cfg)
    state = [neutral] * len(m_taps)
    out, frames = {}, []
    for day in days:
        with open(p1_dir / f"day_{day:03d}.pkl", "rb") as fh:
            tp = pickle.load(fh).get("taps", np.zeros((HOURS, 0), int))
        chosen = np.full((HOURS, len(m_taps)), neutral, int)
        ops = np.zeros(len(m_taps), int)
        for j in range(len(m_taps)):
            target = np.where(tp[:, j] >= 0, tp[:, j], np.nan).astype(float)
            if cfg.mode == "baseline":
                path = np.full(HOURS, neutral)
            else:
                path = schedule_taps(n_pos, target, cfg.max_tap_ops_per_day, cfg.tap_op_penalty, state[j])
            ops[j] = tap_operations(path, state[j])
            state[j] = int(path[-1])
            chosen[:, j] = path
        out[day] = chosen
        if m_taps:
            hrs = np.repeat(np.arange(1, HOURS + 1), len(m_taps))
            frames.append(pd.DataFrame({
                "timestamp": [_ts(year, day, int(h)) for h in hrs], "day": day, "hour": hrs,
                "transformer_id": np.tile(m_taps, HOURS),
                "kv_side1": np.tile(meta.rated_u1.to_numpy(), HOURS) if meta is not None else np.nan,
                "kv_side2": np.tile(meta.rated_u2.to_numpy(), HOURS) if meta is not None else np.nan,
                "tap": chosen.ravel(), "rho": rho[chosen.ravel()],
                "tap_pass1": tp.ravel() if tp.size else -1,
                "ops_in_day": np.tile(ops, HOURS),
            }))
    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    return out, df


def discretise(ds: KPGDataset, cfg: ORConfig, days: list[int], p1_dir: Path) -> tuple[dict, pd.DataFrame]:
    devs = ds.switched_shunts
    state = [0] * len(devs)
    out, rows = {}, []
    for day in days:
        with open(p1_dir / f"day_{day:03d}.pkl", "rb") as fh:
            sec = pickle.load(fh)["sections"]
        chosen = np.zeros_like(sec)
        for j, dev in enumerate(devs):
            if cfg.mode == "baseline":
                path = np.zeros(HOURS, int)
                target = np.full(HOURS, np.nan)
            else:
                steps = np.array(dev.steps)
                target = np.where(sec[:, j] >= 0, steps[np.clip(sec[:, j], 0, len(steps) - 1)], np.nan)
                path = schedule_device(steps, target, cfg.max_switch_per_day, cfg.switch_penalty,
                                       cfg.step_scale_mvar, initial=state[j])
            n_sw = count_switches(path, state[j])
            state[j] = int(path[-1])
            chosen[:, j] = path
            for h in range(HOURS):
                rows.append((_ts(ds.year, day, h + 1), day, h + 1, dev.bus_id, dev.kind, int(path[h]),
                             dev.steps[path[h]], target[h], n_sw))
        out[day] = chosen
    df = pd.DataFrame(rows, columns=["timestamp", "day", "hour", "bus_id", "device_type", "step",
                                     "q_mvar_nominal", "q_mvar_openreac_pass1", "switches_in_day"])
    return out, df


def _tap_info(ds: KPGDataset, cfg: ORConfig) -> tuple[list[str], pd.DataFrame]:
    """Tap-changer ids in network order, built without starting a worker."""
    from .iidm import build_network

    n = build_network(ds, cfg)
    ids = list(n.get_ratio_tap_changers().index)
    return ids, n.get_2_windings_transformers().loc[ids, ["rated_u1", "rated_u2"]]


def _tap_summary(tap_df: pd.DataFrame) -> dict:
    daily = tap_df.groupby(["transformer_id", "day"])["ops_in_day"].first()
    per_tr = daily.groupby("transformer_id").sum()
    off = tap_df["rho"].sub(1.0).abs() > 1e-9
    return {
        "tap_transformers": int(per_tr.size),
        "tap_operations_per_year_total": int(per_tr.sum()),
        "tap_operations_per_transformer_year": {"mean": float(per_tr.mean()), "max": int(per_tr.max())},
        "tap_share_of_hours_off_neutral": float(off.mean()),
        "tap_rho_range": [float(tap_df["rho"].min()), float(tap_df["rho"].max())],
    }


def run_year(cfg: ORConfig, out_dir: str | Path, days: list[int] | None = None) -> dict:
    out = Path(out_dir)
    p1_dir, p2_dir = out / "parts/pass1", out / "parts/pass2"
    p1_dir.mkdir(parents=True, exist_ok=True)
    p2_dir.mkdir(parents=True, exist_ok=True)
    ds = KPGDataset(cfg.year_root, cfg.year)
    days = list(days or range(1, ds.n_days + 1))
    t0 = time.time()

    todo = [d for d in days if not (p1_dir / f"day_{d:03d}.pkl").exists()]
    log.info("pass 1 (%s) for %d days", cfg.mode, len(todo))
    _parallel(_pass1_day, todo, lambda d: (p1_dir,), cfg, "pass1")

    sections, shunt_df = discretise(ds, cfg, days, p1_dir)
    tap_ids, tap_meta = [], None
    if cfg.tap_control:
        tap_ids, tap_meta = _tap_info(ds, cfg)
    log.info("tap scheduling for %d transformers", len(tap_ids))
    taps, tap_df = discretise_taps(tap_ids, cfg, ds.year, days, p1_dir, tap_meta)
    todo = []
    for d in days:
        f, meta = p2_dir / f"day_{d:03d}.pkl", p2_dir / f"day_{d:03d}.sections"
        key = sections[d].tobytes().hex() + ":" + taps[d].tobytes().hex()
        if f.exists() and meta.exists() and meta.read_text() == key:
            continue
        meta.write_text(key)
        f.unlink(missing_ok=True)
        todo.append(d)
    log.info("pass 2 + load flow for %d days", len(todo))
    _parallel(_pass2_day, todo, lambda d: (sections[d], taps[d], p1_dir, p2_dir), cfg, "pass2")

    parts = []
    for d in days:
        with open(p2_dir / f"day_{d:03d}.pkl", "rb") as fh:
            parts.append(pickle.load(fh))
    gen = pd.concat([p["gen"] for p in parts], ignore_index=True)
    bus = pd.concat([p["bus"] for p in parts], ignore_index=True)
    summ = pd.concat([p["summary"] for p in parts], ignore_index=True)
    gen.to_csv(out / "generator_voltage_schedule.csv.gz", index=False, float_format="%.5f")
    shunt_df.to_csv(out / "shunt_schedule.csv", index=False, float_format="%.3f")
    if len(tap_df):
        tap_df.to_csv(out / "tap_schedule.csv.gz", index=False, float_format="%.5f")
    bus.to_csv(out / "bus_voltage.csv.gz", index=False, float_format="%.5f")
    summ.to_csv(out / "hourly_summary.csv", index=False, float_format="%.5f")
    sw = shunt_df.groupby(["bus_id", "day"])["switches_in_day"].first().groupby("bus_id").sum()
    report = {
        "year": cfg.year, "mode": cfg.mode, "hours": int(len(summ)),
        "pass1": summ["pass1"].value_counts().to_dict(),
        "pass2": summ["pass2"].value_counts().to_dict(),
        "loadflow": summ["loadflow"].value_counts().to_dict(),
        "dispatch": summ["dispatch"].value_counts().to_dict(),
        "vmin_pu": float(summ["vmin_pu"].min()), "vmax_pu": float(summ["vmax_pu"].max()),
        "hours_with_bus_outside_band": int((summ["n_bus_outside_band"] > 0).sum()),
        "hours_with_bus_outside_limits": int((summ["n_bus_outside_limits"] > 0).sum()),
        "annual_losses_gwh": float(summ["losses_mw"].sum() / 1000),
        "hours_with_q_limited_units": int((summ["n_units_q_limited"] > 0).sum()),
        "shunt_switches_per_year": {int(k): int(v) for k, v in sw.items()},
        "hours_with_aux_bus_outside_band": int((summ.get("n_aux_bus_outside_band", pd.Series(dtype=int)) > 0).sum()),
        **(_tap_summary(tap_df) if len(tap_df) else {}),
        "runtime_seconds": round(time.time() - t0, 1),
    }
    (out / "summary.json").write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    return report
