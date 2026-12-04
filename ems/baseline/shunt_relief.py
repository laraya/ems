"""Relieve the voltage violations of one baseline hour with switched shunts only.

No OPF: the baseline hour (economic dispatch, commitment, generator voltage
set-points of the case) is kept as it is and only the step of the switched
shunts (``step_*_mvar`` of the bus metadata, 13 sites) is changed. Every
candidate is checked with the baseline AC load flow (pandapower engine of
``ems.baseline.network`` with its reactive-limit and slack outer loops).

Search: exhaustive by number of operated devices. All single-device step
changes are tried first, then all pairs, ... up to ``max_ops``. The first
device count with a solution clearing every violation is the minimum number
of operated devices. Among the solutions with that count the one with the
smallest total |dQ| (Mvar), then the lowest maximum voltage, is chosen.

    python -m ems.baseline.shunt_relief --config configs/baseline_2025.toml \
        --timestamp "2025-06-28 14:00" --out results/shunt_relief
"""

from __future__ import annotations

import argparse
import itertools
import json
import logging
import time
import warnings
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from ems.vsc.dataset import KPGDataset

from .config import BaselineConfig, criterion_limits
from .network import BaselineModel


@dataclass
class Candidate:
    ops: tuple[tuple[int, int], ...]  # (device position, new step)
    converged: bool
    vm: np.ndarray | None = None
    n_viol: int = -1
    vmax: float = np.nan
    vmin: float = np.nan
    dq_mvar: float = 0.0
    losses_mw: float = np.nan
    n_q_limited: int = -1
    slack_mw: float = np.nan
    sum_excess: float = np.nan  # sum over buses of the excess beyond the criterion (pu)
    gens: pd.DataFrame | None = None


class ShuntRelief:
    """One baseline hour whose switched-shunt steps can be changed.

    Works with the pandapower engine (``ems.baseline.network``) and the MATPOWER
    engine (``ems.baseline.mpw``, ``kpg_baseline_pf.m``) of the baseline, both
    with the package's outer loops (``native = false``)."""

    def __init__(self, cfg: BaselineConfig):
        warnings.filterwarnings("ignore", category=FutureWarning)
        logging.getLogger("pandapower").setLevel(logging.ERROR)
        if cfg.engine not in ("pandapower", "matpower") or cfg.native:
            raise ValueError("shunt relief uses the pandapower or MATPOWER baseline engine with native = false")
        self.cfg = cfg
        self.label = ""  # figure titles
        self.ds = KPGDataset(cfg.year_root, cfg.year)
        if cfg.engine == "matpower":
            from .mpw import BS, MatpowerModel

            self.m = MatpowerModel(self.ds, cfg)
            self._bs = BS
        else:
            self.m = BaselineModel(self.ds, cfg)
        self.vmin, self.vmax = criterion_limits(self.ds, cfg)
        self.dev = self.ds.switched_shunts
        name_of = dict(zip(self.ds.bus_meta.index, self.ds.bus_meta["name_Korean"]))
        self.dev_name = [f"{name_of.get(d.bus_id, d.bus_id)}({d.bus_id}) {d.kind}" for d in self.dev]
        if cfg.engine == "pandapower":
            net = self.m.net
            self.sh_idx = [int(net.shunt.index[net.shunt.name == f"SH{d.bus_id}"][0]) for d in self.dev]
        else:
            self.sh_idx = [int(self.ds.bus_index[d.bus_id]) for d in self.dev]

    # ------------------------------------------------------------------
    def reproduce(self, day: int, hour: int) -> dict:
        """Run the day up to ``hour`` with warm starts, as the baseline runner does."""
        prof = self.ds.day(day)
        warm = False
        for h in range(1, hour + 1):
            info = self.m.set_hour(prof, h)
            self.set_q({})
            ok, _ = self.m.run(warm)
            warm = ok
        if not ok:
            raise RuntimeError(f"base load flow failed (day {day}, hour {hour})")
        self.capture_base(info)
        return info

    def capture_base(self, info: dict) -> None:
        """Keep the solved base state of the current hour (warm start of every candidate)."""
        self.info = info
        if self.cfg.engine == "pandapower":
            self.base_res = self.m.net.res_bus[["vm_pu", "va_degree"]].copy()
        else:
            self.base_V = self.m.V.copy()

    def restore_base(self) -> None:
        """Back to the base shunt state and base solution (warm start of the next hour)."""
        self.set_q({})
        if self.cfg.engine == "pandapower":
            self.m.net.res_bus.loc[:, ["vm_pu", "va_degree"]] = self.base_res.to_numpy()
        else:
            self.m.V = self.base_V.copy()

    def set_q(self, q: dict[int, float]) -> None:
        """Rated Mvar (at 1 pu, + capacitive) of each switched shunt; missing devices at step 0."""
        if self.cfg.engine == "matpower":  # also clears hypothetical shunts of an earlier call
            self.m.mpc["bus"][:, self._bs] = self.m.bus0[:, self._bs]
        for k, (d, i) in enumerate(zip(self.dev, self.sh_idx)):
            mvar = q.get(k, d.steps[0])
            if self.cfg.engine == "pandapower":
                self.m.net.shunt.at[i, "q_mvar"] = -mvar  # pandapower: q > 0 absorbs
            else:  # bus Bs (MW at 1 pu, + capacitive); the base state is already in bus0
                self.m.mpc["bus"][i, self._bs] = self.m.bus0[i, self._bs] + mvar - d.steps[0]

    def evaluate(self, ops: tuple[tuple[int, int], ...]) -> Candidate:
        c = self.evaluate_q({k: self.dev[k].steps[s] for k, s in ops})
        c.ops = tuple(ops)
        return c

    def evaluate_q(self, q: dict[int, float], extra: dict[int, float] | None = None) -> Candidate:
        """Load flow with the given shunt Mvar, warm-started from the base solution.

        ``extra``: hypothetical additional shunts {bus_id: Mvar at 1 pu, + capacitive}
        that are not in the data (MATPOWER engine only)."""
        self.set_q(q)
        if extra:
            if self.cfg.engine != "matpower":
                raise NotImplementedError("hypothetical shunts need the MATPOWER engine")
            for b, mvar in extra.items():
                self.m.mpc["bus"][self.ds.bus_index[b], self._bs] += mvar
        if self.cfg.engine == "pandapower":
            self.m.net.res_bus.loc[:, ["vm_pu", "va_degree"]] = self.base_res.to_numpy()
        else:
            self.m.V = self.base_V.copy()
        ok, _ = self.m.run(warm=True)
        dq = float(sum(abs(v - self.dev[k].steps[0]) for k, v in q.items()))
        if not ok:
            return Candidate((), False, dq_mvar=dq)
        r = self.m.results(self.info)
        vm = r["vm"]
        tol = self.cfg.violation_tol_pu
        over, under = vm > self.vmax + tol, vm < self.vmin - tol
        excess = np.where(over, vm - self.vmax, 0.0) + np.where(under, self.vmin - vm, 0.0)
        g = r["gens"][["name", "bus", "p_mw_res", "q_mvar_res", "min_q_mvar", "max_q_mvar"]].copy()
        g["q_limited"] = np.asarray(r["q_limited"], bool)
        return Candidate((), True, vm, int((over | under).sum()), float(vm.max()), float(vm.min()), dq,
                         r["losses_mw"], int(g.q_limited.sum()), r["slack_mw"], float(excess.sum()), g)

    def options(self) -> list[list[tuple[int, int]]]:
        """Per device the step changes away from the base state (step 0)."""
        return [[(k, s) for s in range(1, len(d.steps))] for k, d in enumerate(self.dev)]

    def search(self, max_ops: int = 3) -> tuple[int, list[Candidate], int, Candidate | None]:
        """Fewest operated devices clearing every violation (exhaustive up to ``max_ops``).

        Returns (device count or 0, solutions with that count, load flows run,
        the candidate with the smallest remaining excess when nothing clears)."""
        opts = self.options()
        n_eval, best = 0, None
        for n in range(1, max_ops + 1):
            sols = []
            for devs in itertools.combinations(range(len(self.dev)), n):
                for ops in itertools.product(*(opts[k] for k in devs)):
                    c = self.evaluate(ops)
                    n_eval += 1
                    if not c.converged:
                        continue
                    if c.n_viol == 0:
                        sols.append(c)
                    if best is None or self._rank(c) < self._rank(best):
                        best = c
            if sols:
                sols.sort(key=lambda c: (c.dq_mvar, c.vmax))
                return n, sols, n_eval, None
        return 0, [], n_eval, best

    def solve_hour(self, max_ops: int | None = None) -> dict:
        """Fewest operated devices clearing every violation of the current hour.

        1. every single step change (all devices, all steps);
        2. if none clears: combinations of the step changes that reduce the
           violation on their own (sum of the excess), one step per device,
           2, 3, ... devices (up to ``max_ops``).
        A step change that does not reduce the violation alone (capacitors
        switched in against an overvoltage, a shunt at a bus whose voltage a
        generator holds) is not combined; the exhaustive searches of the
        documented hours confirm that this loses no solution.

        Returns base, the solutions with the fewest devices (empty when none),
        the best partial candidate and the number of load flows."""
        base = self.evaluate(())
        out = {"base": base, "solutions": [], "best": None, "n_load_flows": 1, "n_helpful": 0}
        if not base.converged or base.n_viol == 0:
            return out
        singles = [self.evaluate((o,)) for opt in self.options() for o in opt]
        out["n_load_flows"] += len(singles)
        tried = [c for c in singles if c.converged]
        sols = [c for c in tried if c.n_viol == 0]
        helpful = [c for c in tried if c.sum_excess < base.sum_excess - 1e-9]
        out["n_helpful"] = len(helpful)
        by_dev: dict[int, list] = {}
        for c in helpful:
            by_dev.setdefault(c.ops[0][0], []).append(c.ops[0])
        n_max = len(by_dev) if max_ops is None else min(max_ops, len(by_dev))
        n = 2
        while not sols and n <= n_max:
            for devs in itertools.combinations(sorted(by_dev), n):
                for ops in itertools.product(*(by_dev[k] for k in devs)):
                    c = self.evaluate(ops)
                    out["n_load_flows"] += 1
                    if c.converged:
                        tried.append(c)
                        if c.n_viol == 0:
                            sols.append(c)
            n += 1
        if sols:
            n_ops = min(len(c.ops) for c in sols)
            out["solutions"] = sorted((c for c in sols if len(c.ops) == n_ops), key=lambda c: (c.dq_mvar, c.vmax))
        elif tried:
            best = min(tried, key=self._rank)
            out["best"] = best if best.sum_excess < base.sum_excess - 1e-9 else None
        return out

    @staticmethod
    def _rank(c: Candidate) -> tuple:
        # remaining excess (rounded: devices at generator-held buses change it by ~1e-15 only),
        # then fewer devices, then less Mvar
        return round(c.sum_excess, 9), len(c.ops), c.dq_mvar

    def describe(self, ops) -> str:
        return ", ".join(f"{self.dev_name[k]} {self.dev[k].steps[0]:g}→{self.dev[k].steps[s]:g} Mvar" for k, s in ops)


def day_hour(ts: datetime, year: int) -> tuple[int, int]:
    if ts.year != year:
        raise ValueError(f"{ts} is not in {year}")
    return ts.timetuple().tm_yday, ts.hour + 1


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default="configs/baseline_2025.toml")
    ap.add_argument("--timestamp", required=True, help='hour to relieve, e.g. "2025-06-28 14:00" (hour-beginning)')
    ap.add_argument("--max-ops", type=int, default=3)
    ap.add_argument("--hypothetical", action="append", default=[], metavar="BUS:MVAR",
                    help="also sweep a hypothetical additional shunt at BUS from 0 to MVAR (e.g. 136:-600), "
                         "25 Mvar steps, MATPOWER engine only; repeatable")
    ap.add_argument("--out", default="results/shunt_relief")
    a = ap.parse_args(argv)

    cfg = BaselineConfig.from_toml(a.config)
    ts = pd.Timestamp(a.timestamp).to_pydatetime()
    day, hour = day_hour(ts, cfg.year)
    sr = ShuntRelief(cfg)
    sr.reproduce(day, hour)
    sr.label = f"{ts:%Y-%m-%d %H:%M}, {cfg.engine}"
    base = sr.evaluate(())
    t0 = time.perf_counter()
    n, sols, n_eval, best = sr.search(a.max_ops)
    secs = time.perf_counter() - t0
    singles = [sr.evaluate(((k, s),)) for opt in sr.options() for k, s in opt]
    caps_max = sr.evaluate(tuple((k, len(d.steps) - 1) for k, d in enumerate(sr.dev) if d.kind == "SC"))
    hyp = {}
    for spec in a.hypothetical:
        b, lo = spec.split(":")
        b, lo = int(b), float(lo)
        mvars = np.arange(0.0, lo - 1e-9 if lo < 0 else lo + 1e-9, -25.0 if lo < 0 else 25.0)
        hyp[b] = [(m, sr.evaluate_q({}, {b: m})) for m in mvars]
    write_report(sr, ts, base, n, sols, best, singles, caps_max, hyp, n_eval, secs, Path(a.out), a.max_ops)


def write_report(sr: ShuntRelief, ts, base: Candidate, n: int, sols: list[Candidate], best: Candidate | None,
                 singles: list[Candidate], caps_max: Candidate, hyp: dict, n_eval: int, secs: float, out: Path,
                 max_ops: int) -> None:
    out.mkdir(parents=True, exist_ok=True)
    ds = sr.ds
    name_of = dict(zip(ds.bus_meta.index, ds.bus_meta["name_Korean"]))
    kv = ds.case["bus"][:, 9]
    tol = sr.cfg.violation_tol_pu
    watch = list(np.flatnonzero((base.vm > sr.vmax + tol) | (base.vm < sr.vmin - tol)))
    after = sols[0] if sols else best

    rows = []
    for c in singles:
        (k, s), = c.ops
        row = {"device": sr.dev_name[k], "step": s, "mvar": sr.dev[k].steps[s], "converged": c.converged,
               "n_violating_buses": c.n_viol, "sum_excess_pu": c.sum_excess, "vmax_pu": c.vmax,
               "losses_mw": c.losses_mw, "slack_mw": c.slack_mw, "n_q_limited": c.n_q_limited}
        for i in watch:
            row[f"V_{ds.bus_ids[i]}"] = c.vm[i] if c.converged else np.nan
        rows.append(row)
    singles_df = pd.DataFrame(rows)
    singles_df.to_csv(out / "single_operations.csv", index=False, encoding="utf-8-sig")

    bus_df = pd.DataFrame({"bus_id": ds.bus_ids, "name": [name_of.get(b, "") for b in ds.bus_ids], "kv": kv,
                           "vm_base_pu": base.vm, "vm_after_pu": after.vm if after else np.nan,
                           "vm_caps_max_pu": caps_max.vm})
    bus_df["dv_pu"] = bus_df.vm_after_pu - bus_df.vm_base_pu
    bus_df.to_csv(out / "bus_voltage_before_after.csv", index=False, encoding="utf-8-sig")

    hyp_rows = []
    for b, pts in hyp.items():
        for m, c in pts:
            row = {"bus_id": b, "added_mvar": m, "converged": c.converged, "n_violating_buses": c.n_viol,
                   "sum_excess_pu": c.sum_excess, "vmax_pu": c.vmax}
            for i in watch:
                row[f"V_{ds.bus_ids[i]}"] = c.vm[i] if c.converged else np.nan
            hyp_rows.append(row)
    if hyp_rows:
        pd.DataFrame(hyp_rows).to_csv(out / "hypothetical_shunts.csv", index=False, encoding="utf-8-sig")

    def cand(c: Candidate) -> dict:
        return {"operation": sr.describe(c.ops), "dq_mvar": c.dq_mvar, "n_violating_buses": c.n_viol,
                "sum_excess_pu": c.sum_excess, "vmax_pu": c.vmax, "vmin_pu": c.vmin, "losses_mw": c.losses_mw,
                "slack_mw": c.slack_mw, "n_q_limited": c.n_q_limited,
                "remaining_violations": {f"{name_of.get(ds.bus_ids[i], '')}({ds.bus_ids[i]})": float(c.vm[i])
                                         for i in watch if c.vm[i] > sr.vmax[i] + tol}}

    summary = {
        "timestamp": str(ts), "engine": sr.cfg.engine, "criterion_pu": [float(sr.vmin.min()), float(sr.vmax.max())],
        "tol_pu": tol,
        "switched_shunts": [{"device": sr.dev_name[k], "steps_mvar": list(d.steps)} for k, d in enumerate(sr.dev)],
        "base": {"violating_buses": [{"bus_id": int(ds.bus_ids[i]), "name": name_of.get(ds.bus_ids[i], ""),
                                      "kv": float(kv[i]), "vm_pu": float(base.vm[i])} for i in watch],
                 "sum_excess_pu": base.sum_excess, "vmax_pu": base.vmax, "losses_mw": base.losses_mw,
                 "slack_mw": base.slack_mw, "n_q_limited": base.n_q_limited},
        "max_operated_devices_searched": max_ops, "min_operated_devices": n,
        "n_load_flows": n_eval, "search_seconds": round(secs, 1),
        "solutions": [cand(c) for c in sols],
        "best_without_full_relief": cand(best) if best is not None else None,
        "all_capacitors_at_max": cand(caps_max),
    }
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=float))
    figures(sr, base, after, caps_max, singles_df, hyp, watch, out)
    print(json.dumps({k: summary[k] for k in ("timestamp", "min_operated_devices", "n_load_flows", "search_seconds",
                                              "solutions", "best_without_full_relief")},
                     ensure_ascii=False, indent=2, default=float))


# ---------------------------------------------------------------------------
# figures
# ---------------------------------------------------------------------------
REACTOR_COLOR = ["#257de0", "#f47230"]  # categorical slots 1, 2: Samcheok, Yeongam (data order)
AFTER_COLOR = "#f47230"
CAP_GRAY = "#a8a8a8"
BASE_GRAY = "#8a8a8a"
CAP_BLUE = "#6a4ce2"  # slot 7


def figures(sr: ShuntRelief, base: Candidate, after: Candidate | None, caps_max: Candidate, singles: pd.DataFrame,
            hyp: dict, watch: list[int], out: Path) -> None:
    from .report import INK2, _style

    plt = _style()
    ds = sr.ds
    name_of = dict(zip(ds.bus_meta.index, ds.bus_meta["name_Korean"]))
    vlim = float(sr.vmax[watch[0]]) if watch else 1.05
    tol = sr.cfg.violation_tol_pu
    worst = watch[int(np.argmax(base.vm[watch]))] if watch else int(np.argmax(base.vm))
    wb = int(ds.bus_ids[worst])

    # ---- 1. every switched shunt, step by step ---------------------------------
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(11, 4.3))
    reactors = [k for k, d in enumerate(sr.dev) if d.kind != "SC"]
    cap_done = False
    for k, d in enumerate(sr.dev):
        sub = singles[singles.device == sr.dev_name[k]].sort_values("mvar")
        x = np.r_[d.steps[0], sub.mvar.to_numpy()]
        nv = np.r_[base.n_viol, sub.n_violating_buses.to_numpy()]
        vw = np.r_[base.vm[worst], sub[f"V_{wb}"].to_numpy()]
        if k in reactors:
            col, lw, lab, z = REACTOR_COLOR[reactors.index(k) % 2], 2, f"{sr.dev_name[k]} (리액터)", 3
        else:
            col, lw, z = CAP_GRAY, 1.2, 2
            lab = "커패시터 11대 (각 설비)" if not cap_done else None
            cap_done = True
        for ax, y in ((a1, nv), (a2, vw)):
            ax.plot(x, y, color=col, lw=lw, marker="o", ms=5, mec="white", mew=1, label=lab, zorder=z)
    a1.set_title("단계별 조작 — 위반 모선 수")
    a1.set_ylabel("기준 초과 모선 수")
    a2.set_title(f"단계별 조작 — 최고 전압 모선 {name_of.get(wb, '')}({wb}) 전압")
    a2.set_ylabel("전압 (pu)")
    a2.axhline(vlim + tol, color=INK2, lw=1, ls="--")
    a2.text(a2.get_xlim()[1], vlim + tol, f"기준 {vlim:g} pu (+허용오차) ", color=INK2, va="bottom", ha="right",
            fontsize=8.5)
    for ax in (a1, a2):
        ax.set_xlabel("조상설비 투입량 (Mvar, + 커패시터 / − 리액터, 0 = baseline)")
        ax.grid(axis="y")
        ax.axvline(0, color="#c2c2c2", lw=0.8, zorder=0)
    a1.set_ylim(bottom=0)
    a1.legend(loc="center right", fontsize=8.5, frameon=False)
    fig.suptitle(f"{sr.label} — 개폐형 조상설비 13개소를 한 대씩 단계별로 조작 (나머지는 baseline 상태)",
                 x=0.01, ha="left", fontsize=10.5, fontweight="bold")
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(out / "fig_step_sweep.png", dpi=150)
    plt.close(fig)

    # ---- 2. violating buses: base vs best operation vs all capacitors at max -----
    if watch:
        order = sorted(watch, key=lambda i: base.vm[i])
        h = 0.42 * len(order) + 2.4
        fig, ax = plt.subplots(figsize=(8.6, h))
        y = np.arange(len(order))
        lab_after = "최선 조작 후: " + (sr.describe(after.ops) if after is not None else "-")
        for j, i in enumerate(order):
            ax.plot([base.vm[i], after.vm[i]], [j, j], color="#d9d9d9", lw=2, zorder=1)
        ax.scatter([caps_max.vm[i] for i in order], y, s=42, color=CAP_BLUE, marker="D", edgecolor="white",
                   lw=1, zorder=3, label="커패시터 11대 모두 최대 단계")
        ax.scatter([base.vm[i] for i in order], y, s=50, color=BASE_GRAY, edgecolor="white", lw=1, zorder=3,
                   label="baseline (조상설비 조작 없음)")
        ax.scatter([after.vm[i] for i in order], y, s=50, color=AFTER_COLOR, edgecolor="white", lw=1, zorder=4,
                   label=lab_after)
        ax.axvline(vlim + tol, color=INK2, lw=1, ls="--")
        ax.set_ylim(-0.6, len(order) - 0.1)
        ax.text(vlim + tol, len(order) - 0.45, f" 기준 {vlim:g} pu", color=INK2, fontsize=8.5, va="center")
        ax.set_yticks(y, [f"{name_of.get(ds.bus_ids[i], '')}({ds.bus_ids[i]}) {int(ds.case['bus'][i, 9])}kV"
                          for i in order])
        ax.set_xlabel("전압 (pu)")
        ax.grid(axis="x")
        ax.set_title(f"{sr.label} — baseline 위반 모선 {len(order)}개의 전압")
        fig.legend(*ax.get_legend_handles_labels(), loc="lower left", bbox_to_anchor=(0.01, 0.01), ncol=1,
                   fontsize=8.5, frameon=False)
        fig.subplots_adjust(left=1.75 / 8.6, right=0.97, bottom=1.5 / h, top=1 - 0.4 / h)
        fig.savefig(out / "fig_bus_voltage.png", dpi=150)
        plt.close(fig)

    # ---- 3. hypothetical larger / additional reactors -------------------------------
    if hyp:
        fig, axes = plt.subplots(1, len(hyp), figsize=(5.4 * len(hyp), 4.3), squeeze=False)
        # highlighted: the worst bus and the buses still violating after the best operation
        left = [i for i in watch if after is not None and after.vm[i] > sr.vmax[i] + tol]
        hi = list(dict.fromkeys([worst] + left))[:3]
        hcol = dict(zip(hi, ["#f47230", "#257de0", "#00b894"]))
        for ax, (b, pts) in zip(axes[0], hyp.items()):
            m = np.array([p[0] for p in pts])
            vm = np.array([p[1].vm for p in pts])
            nv = np.array([p[1].n_viol for p in pts])
            for i in watch:
                if i in hcol:
                    continue
                ax.plot(m, vm[:, i], color=CAP_GRAY, lw=1, zorder=2)
            for i, col in hcol.items():
                ax.plot(m, vm[:, i], color=col, lw=2, zorder=3,
                        label=f"{name_of.get(ds.bus_ids[i], '')}({ds.bus_ids[i]})")
            ax.plot([], [], color=CAP_GRAY, lw=1, label="그 밖의 baseline 위반 모선")
            ax.axhline(vlim + tol, color=INK2, lw=1, ls="--")
            k = next((k for k, d in enumerate(sr.dev) if d.bus_id == b), None)
            if k is not None:
                real = min(sr.dev[k].steps)
                ax.axvline(real, color="#c2c2c2", lw=1, zorder=0)
                ax.text(real, ax.get_ylim()[0], f" 실제 설비 {real:g} Mvar", ha="left", va="bottom", fontsize=8.5,
                        color=INK2)
            for i, col in hcol.items():  # reactor size at which the bus drops below the criterion
                x = crossing(m, vm[:, i], vlim + tol)
                if x is not None and x != 0:
                    ax.plot([x], [vlim + tol], "o", ms=7, color=col, mec="white", mew=1.2, zorder=4)
                    ax.annotate(f"{x:.0f} Mvar", (x, vlim + tol), xytext=(4, -12), textcoords="offset points",
                                fontsize=8.5, color=INK2)
            clear = np.flatnonzero(nv == 0)
            if len(clear):
                ax.text(0.02, 0.03, f"모든 위반 해소: {m[clear[0]]:g} Mvar", transform=ax.transAxes, fontsize=8.5,
                        color=INK2)
            ax.invert_xaxis()
            ax.set_xlabel(f"{name_of.get(b, '')}({b})에 추가하는 리액터 (Mvar, 가상)")
            ax.set_ylabel("전압 (pu)")
            ax.set_title(f"가상: {name_of.get(b, '')}({b}) 리액터 용량을 키우면")
            ax.grid(axis="y")
            ax.legend(loc="upper right", fontsize=8, frameon=True, facecolor="white", edgecolor="none", framealpha=0.9)
        fig.suptitle(f"{sr.label} — 데이터에 없는 리액터 용량 (민감도 확인용, 25 Mvar 간격)", x=0.01, ha="left",
                     fontsize=10.5, fontweight="bold")
        fig.tight_layout(rect=(0, 0, 1, 0.93))
        fig.savefig(out / "fig_hypothetical.png", dpi=150)
        plt.close(fig)


def crossing(x: np.ndarray, y: np.ndarray, level: float) -> float | None:
    """First x where y falls to ``level`` (linear interpolation), None if it never does."""
    below = np.flatnonzero(y <= level)
    if not len(below):
        return None
    j = below[0]
    if j == 0:
        return float(x[0])
    return float(x[j - 1] + (level - y[j - 1]) * (x[j] - x[j - 1]) / (y[j] - y[j - 1]))


if __name__ == "__main__":
    main()
