"""Annual voltage-schedule pipeline.

Phase A  stage-1 AC OPF for every hour (parallel by day, checkpointed)
Phase B  switched-shunt discretisation for the whole year (sequential DP,
         the last step of a day is the initial step of the next day)
Phase C  stage-2 ORPD + power-flow verification (parallel by day, checkpointed)
Phase D  merge daily parts into the final schedule files
"""

from __future__ import annotations

import json
import logging
import pickle
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from pypower.idx_bus import VM
from pypower.idx_gen import GEN_BUS, GEN_STATUS, PG

from .config import VSCConfig
from .dataset import HOURS, KPGDataset
from .network import CONV, SHUNT, build_hour
from .shunt import count_switches, schedule_device
from .solver import apply_switched_shunts, shunt_targets, stage1, stage2, verify_pf

log = logging.getLogger(__name__)

_DS: KPGDataset | None = None
_CFG: VSCConfig | None = None


def _init_worker(cfg: VSCConfig) -> None:
    global _DS, _CFG
    _CFG = cfg
    _DS = KPGDataset(cfg.year_root, cfg.year)


def _timestamp(year: int, day: int, hour: int) -> datetime:
    """Start of hour ``hour`` (1..24) of ``day`` (1-based)."""
    return datetime(year, 1, 1) + timedelta(days=day - 1, hours=hour - 1)


# ---------------------------------------------------------------------------
# Phase A
def _stage1_day(day: int, out: Path) -> tuple[int, dict]:
    ds, cfg = _DS, _CFG
    prof = ds.day(day)
    n_dev = len(ds.switched_shunts)
    pg, vm, tgt, relax, cost = [], [], np.full((HOURS, n_dev), np.nan), [], []
    for h in range(1, HOURS + 1):
        net = build_hour(ds, prof, h, cfg)
        res = stage1(net, cfg, ds.nominal_kv())
        relax.append(res.relaxation)
        if res.success:
            pg.append(res.result["gen"][net.kind != SHUNT, PG])
            vm.append(res.result["bus"][:, VM])
            cost.append(float(res.result["f"]))
            tgt[h - 1] = shunt_targets(net, res, n_dev)
        else:
            pg.append(None)
            vm.append(None)
            cost.append(np.nan)
    data = {"pg": pg, "vm": vm, "target": tgt, "relax": relax, "cost": cost}
    with open(out / f"day_{day:03d}.pkl", "wb") as fh:
        pickle.dump(data, fh)
    return day, {"failed": sum(r == "failed" for r in relax)}


# ---------------------------------------------------------------------------
# Phase C
def _stage2_day(day: int, steps_mvar: np.ndarray, s1_dir: Path, out: Path) -> tuple[int, dict]:
    ds, cfg = _DS, _CFG
    with open(s1_dir / f"day_{day:03d}.pkl", "rb") as fh:
        s1 = pickle.load(fh)
    prof = ds.day(day)
    kv = ds.nominal_kv()
    bus_ids = ds.bus_ids
    gen_rows, bus_rows, summ = [], [], []
    for h in range(1, HOURS + 1):
        ts = _timestamp(ds.year, day, h)
        net = build_hour(ds, prof, h, cfg)
        ppc = apply_switched_shunts(net, steps_mvar[h - 1], ds.bus_index, ds.switched_shunts)
        t0 = time.perf_counter()
        res = stage2(net, ppc, s1["pg"][h - 1], s1["vm"][h - 1], cfg, kv)
        if res.success:
            vset = res.result["bus"][:, VM]
            pg = res.result["gen"][:, PG]
        else:  # fall back to stage-1 voltages (or the case voltages)
            vset = s1["vm"][h - 1] if s1["vm"][h - 1] is not None else ppc["bus"][:, VM]
            pg = s1["pg"][h - 1] if s1["pg"][h - 1] is not None else ppc["gen"][:, PG]
        ppc_v = dict(ppc)
        ppc_v["gen"] = ppc["gen"].copy()
        ppc_v["gen"][:, PG] = pg
        pf = verify_pf(ppc_v, vset)

        kind = net.kind[net.kind != SHUNT]
        ref = net.ref[net.kind != SHUNT]
        on = ppc["gen"][:, GEN_STATUS] > 0
        for i in np.flatnonzero(on):
            if kind[i] == CONV:
                uid, utype = int(ds.gen_ids[ref[i]]), str(ds.gen_types[ref[i]])
            else:
                uid, utype = int(bus_ids[ref[i]]), str(kind[i])
            gen_rows.append(
                (ts, day, h, utype, uid, int(ppc["gen"][i, GEN_BUS]), pg[i], pf.qg[i],
                 vset[ds.bus_index[int(ppc["gen"][i, GEN_BUS])]], bool(pf.q_limited[i]))
            )
        vm = pf.vm if pf.converged else vset
        bus_rows.append(vm)
        lo = np.array([cfg.voltage_bands[int(k)].target - cfg.voltage_bands[int(k)].deadband for k in kv])
        hi = np.array([cfg.voltage_bands[int(k)].target + cfg.voltage_bands[int(k)].deadband for k in kv])
        vmin_lim, vmax_lim = net.ppc["bus"][:, 12], net.ppc["bus"][:, 11]
        summ.append({
            "timestamp": ts, "day": day, "hour": h,
            "stage1": s1["relax"][h - 1], "stage2": res.relaxation,
            "pf_converged": pf.converged,
            "gen_cost_1000krw": s1["cost"][h - 1],
            "losses_mw_stage2": res.info.get("losses_mw", np.nan),
            "losses_mw_pf": pf.losses_mw,
            "vmin_pu": float(vm.min()), "vmax_pu": float(vm.max()),
            "n_bus_outside_band": int(((vm < lo - 1e-4) | (vm > hi + 1e-4)).sum()),
            "n_bus_outside_limits": int(((vm < vmin_lim - 1e-4) | (vm > vmax_lim + 1e-4)).sum()),
            "n_units_q_limited": int(pf.q_limited.sum()),
            "n_units_online": int(on.sum()),
            "stage2_seconds": time.perf_counter() - t0,
        })
    gen_df = pd.DataFrame(gen_rows, columns=[
        "timestamp", "day", "hour", "unit_type", "unit_id", "bus_id",
        "p_mw", "q_mvar", "v_set_pu", "q_limited"])
    bus_df = pd.DataFrame(np.array(bus_rows), columns=bus_ids)
    bus_df.insert(0, "timestamp", [_timestamp(ds.year, day, h) for h in range(1, HOURS + 1)])
    data = {"gen": gen_df, "bus": bus_df, "summary": pd.DataFrame(summ)}
    with open(out / f"day_{day:03d}.pkl", "wb") as fh:
        pickle.dump(data, fh)
    return day, {"stage2_failed": int((data["summary"]["stage2"] == "failed").sum())}


# ---------------------------------------------------------------------------
def _run_parallel(fn, days, args, cfg: VSCConfig, label: str):
    t0 = time.time()
    done = 0
    if cfg.workers <= 1:
        _init_worker(cfg)
        for d in days:
            fn(d, *args(d))
            done += 1
            log.info("%s day %d (%d/%d, %.0fs)", label, d, done, len(days), time.time() - t0)
        return
    with ProcessPoolExecutor(cfg.workers, initializer=_init_worker, initargs=(cfg,)) as ex:
        futs = {ex.submit(fn, d, *args(d)): d for d in days}
        for f in as_completed(futs):
            d, info = f.result()
            done += 1
            log.info("%s day %d done %s (%d/%d, %.0fs)", label, d, info, done, len(days), time.time() - t0)


def discretise_shunts(ds: KPGDataset, cfg: VSCConfig, days: list[int], s1_dir: Path) -> pd.DataFrame:
    """Phase B: sequential DP over the year, carrying the step across days."""
    devs = ds.switched_shunts
    state = [0] * len(devs)  # all switched devices start at step 0 (out of service)
    rows = []
    for day in days:
        with open(s1_dir / f"day_{day:03d}.pkl", "rb") as fh:
            tgt = pickle.load(fh)["target"]
        for j, dev in enumerate(devs):
            path = schedule_device(np.array(dev.steps), tgt[:, j], cfg.max_switch_per_day,
                                   cfg.switch_penalty, cfg.step_scale_mvar, initial=state[j])
            n_sw = count_switches(path, state[j])
            state[j] = int(path[-1])
            for h in range(HOURS):
                rows.append((_timestamp(ds.year, day, h + 1), day, h + 1, dev.bus_id, dev.kind,
                             int(path[h]), dev.steps[path[h]], tgt[h, j], n_sw))
    return pd.DataFrame(rows, columns=["timestamp", "day", "hour", "bus_id", "device_type", "step",
                                       "q_mvar_nominal", "q_mvar_continuous", "switches_in_day"])


def run_year(cfg: VSCConfig, out_dir: str | Path, days: list[int] | None = None) -> dict:
    out = Path(out_dir)
    s1_dir, s2_dir = out / "parts/stage1", out / "parts/stage2"
    s1_dir.mkdir(parents=True, exist_ok=True)
    s2_dir.mkdir(parents=True, exist_ok=True)
    ds = KPGDataset(cfg.year_root, cfg.year)
    days = list(days or range(1, ds.n_days + 1))
    t0 = time.time()

    todo = [d for d in days if not (s1_dir / f"day_{d:03d}.pkl").exists()]
    log.info("phase A: stage-1 OPF for %d days (%d cached)", len(todo), len(days) - len(todo))
    _run_parallel(_stage1_day, todo, lambda d: (s1_dir,), cfg, "stage1")

    log.info("phase B: switched-shunt discretisation")
    shunt_df = discretise_shunts(ds, cfg, days, s1_dir)
    n_dev = len(ds.switched_shunts)
    steps = {d: g["q_mvar_nominal"].to_numpy().reshape(HOURS, n_dev, order="F")
             for d, g in shunt_df.groupby("day", sort=False)}
    # rows are ordered day -> device -> hour, so reshape column-major per day
    fingerprint = {d: float(np.round(v.sum(), 6)) for d, v in steps.items()}

    todo = []
    for d in days:
        f = s2_dir / f"day_{d:03d}.pkl"
        meta = s2_dir / f"day_{d:03d}.shunt"
        if f.exists() and meta.exists() and meta.read_text() == repr(fingerprint[d]):
            continue
        meta.write_text(repr(fingerprint[d]))
        f.unlink(missing_ok=True)
        todo.append(d)
    log.info("phase C: stage-2 ORPD + PF for %d days", len(todo))
    _run_parallel(_stage2_day, todo, lambda d: (steps[d], s1_dir, s2_dir), cfg, "stage2")

    log.info("phase D: writing results")
    parts = []
    for d in days:
        with open(s2_dir / f"day_{d:03d}.pkl", "rb") as fh:
            parts.append(pickle.load(fh))
    gen = pd.concat([p["gen"] for p in parts], ignore_index=True)
    bus = pd.concat([p["bus"] for p in parts], ignore_index=True)
    summ = pd.concat([p["summary"] for p in parts], ignore_index=True)
    gen.to_csv(out / "generator_voltage_schedule.csv.gz", index=False, float_format="%.5f")
    shunt_df.to_csv(out / "shunt_schedule.csv", index=False, float_format="%.3f")
    bus.to_csv(out / "bus_voltage.csv.gz", index=False, float_format="%.5f")
    summ.to_csv(out / "hourly_summary.csv", index=False, float_format="%.5f")
    report = summarise(summ, shunt_df, cfg, time.time() - t0)
    (out / "summary.json").write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    return report


def summarise(summ: pd.DataFrame, shunt_df: pd.DataFrame, cfg: VSCConfig, seconds: float) -> dict:
    per_dev = shunt_df.groupby(["bus_id", "day"])["switches_in_day"].first().groupby("bus_id")
    return {
        "year": cfg.year,
        "hours": int(len(summ)),
        "stage1_relaxations": summ["stage1"].value_counts().to_dict(),
        "stage2_relaxations": summ["stage2"].value_counts().to_dict(),
        "pf_converged_hours": int(summ["pf_converged"].sum()),
        "vmin_pu": float(summ["vmin_pu"].min()),
        "vmax_pu": float(summ["vmax_pu"].max()),
        "hours_with_bus_outside_band": int((summ["n_bus_outside_band"] > 0).sum()),
        "hours_with_bus_outside_limits": int((summ["n_bus_outside_limits"] > 0).sum()),
        "mean_losses_mw_pf": float(summ["losses_mw_pf"].mean()),
        "annual_losses_gwh_pf": float(summ["losses_mw_pf"].sum() / 1000),
        "hours_with_q_limited_units": int((summ["n_units_q_limited"] > 0).sum()),
        "shunt_switches_per_year": per_dev.sum().astype(int).to_dict(),
        "max_switches_per_day": cfg.max_switch_per_day,
        "runtime_seconds": round(seconds, 1),
        "config": {k: (v if not hasattr(v, "__dict__") else vars(v)) for k, v in vars(cfg).items()
                   if k not in ("voltage_bands",)} | {
            "voltage_bands": {k: vars(v) for k, v in cfg.voltage_bands.items()}},
    }
