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


class ShuntRelief:
    def __init__(self, cfg: BaselineConfig):
        warnings.filterwarnings("ignore", category=FutureWarning)
        logging.getLogger("pandapower").setLevel(logging.ERROR)
        if cfg.engine != "pandapower" or cfg.native:
            raise ValueError("shunt relief uses the pandapower baseline engine (engine = pandapower, native = false)")
        self.cfg = cfg
        self.ds = KPGDataset(cfg.year_root, cfg.year)
        self.m = BaselineModel(self.ds, cfg)
        self.vmin, self.vmax = criterion_limits(self.ds, cfg)
        net = self.m.net
        self.dev = self.ds.switched_shunts
        name_of = dict(zip(self.ds.bus_meta.index, self.ds.bus_meta["name_Korean"]))
        self.dev_name = [f"{name_of.get(d.bus_id, d.bus_id)}({d.bus_id}) {d.kind}" for d in self.dev]
        self.sh_idx = [int(net.shunt.index[net.shunt.name == f"SH{d.bus_id}"][0]) for d in self.dev]

    # ------------------------------------------------------------------
    def reproduce(self, day: int, hour: int) -> dict:
        """Run the day up to ``hour`` with warm starts, as the baseline runner does."""
        prof = self.ds.day(day)
        warm = False
        for h in range(1, hour + 1):
            self.set_steps({})
            info = self.m.set_hour(prof, h)
            ok, _ = self.m.run(warm)
            warm = ok
        if not ok:
            raise RuntimeError(f"base load flow failed (day {day}, hour {hour})")
        self.info = info
        self.base_res = self.m.net.res_bus[["vm_pu", "va_degree"]].copy()
        return info

    def set_steps(self, steps: dict[int, int]) -> None:
        net = self.m.net
        for k, (d, i) in enumerate(zip(self.dev, self.sh_idx)):
            net.shunt.at[i, "q_mvar"] = -d.steps[steps.get(k, 0)]  # pandapower: q > 0 absorbs

    def evaluate(self, ops: tuple[tuple[int, int], ...]) -> Candidate:
        self.set_steps(dict(ops))
        self.m.net.res_bus.loc[:, ["vm_pu", "va_degree"]] = self.base_res.to_numpy()  # same warm start for all
        ok, _ = self.m.run(warm=True)
        dq = float(sum(abs(self.dev[k].steps[s] - self.dev[k].steps[0]) for k, s in ops))
        if not ok:
            return Candidate(ops, False, dq_mvar=dq)
        r = self.m.results(self.info)
        vm = r["vm"]
        tol = self.cfg.violation_tol_pu
        viol = (vm < self.vmin - tol) | (vm > self.vmax + tol)
        return Candidate(ops, True, vm, int(viol.sum()), float(vm.max()), float(vm.min()), dq,
                         r["losses_mw"], int(r["q_limited"].sum()))

    def options(self) -> list[list[tuple[int, int]]]:
        """Per device the step changes away from the base state (step 0)."""
        return [[(k, s) for s in range(1, len(d.steps))] for k, d in enumerate(self.dev)]

    def search(self, max_ops: int = 3) -> tuple[int, list[Candidate], int]:
        opts = self.options()
        n_eval = 0
        for n in range(1, max_ops + 1):
            sols = []
            for devs in itertools.combinations(range(len(self.dev)), n):
                for ops in itertools.product(*(opts[k] for k in devs)):
                    c = self.evaluate(ops)
                    n_eval += 1
                    if c.converged and c.n_viol == 0:
                        sols.append(c)
            if sols:
                sols.sort(key=lambda c: (c.dq_mvar, c.vmax))
                return n, sols, n_eval
        return 0, [], n_eval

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
    ap.add_argument("--out", default="results/shunt_relief")
    a = ap.parse_args(argv)

    cfg = BaselineConfig.from_toml(a.config)
    ts = pd.Timestamp(a.timestamp).to_pydatetime()
    day, hour = day_hour(ts, cfg.year)
    sr = ShuntRelief(cfg)
    sr.reproduce(day, hour)
    base = sr.evaluate(())
    t0 = time.perf_counter()
    n, sols, n_eval = sr.search(a.max_ops)
    secs = time.perf_counter() - t0
    singles = [sr.evaluate(o) for opt in sr.options() for o in [(x,) for x in opt]]
    write_report(sr, ts, base, n, sols, singles, n_eval, secs, Path(a.out))


def write_report(sr: ShuntRelief, ts, base: Candidate, n: int, sols: list[Candidate], singles: list[Candidate],
                 n_eval: int, secs: float, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    ds = sr.ds
    name_of = dict(zip(ds.bus_meta.index, ds.bus_meta["name_Korean"]))
    kv = ds.case["bus"][:, 9]
    tol = sr.cfg.violation_tol_pu
    viol = np.flatnonzero((base.vm > sr.vmax + tol) | (base.vm < sr.vmin - tol))
    watch = list(viol)

    rows = []
    for c in singles:
        row = {"operation": sr.describe(c.ops), "dq_mvar": c.dq_mvar, "converged": c.converged,
               "n_violating_buses": c.n_viol, "vmax_pu": c.vmax, "losses_mw": c.losses_mw}
        for i in watch:
            row[f"dV_{ds.bus_ids[i]}_pu"] = c.vm[i] - base.vm[i] if c.converged else np.nan
        rows.append(row)
    singles_df = pd.DataFrame(rows)
    singles_df.to_csv(out / "single_operations.csv", index=False, encoding="utf-8-sig")

    best = sols[0] if sols else None
    if best is not None:
        bus_df = pd.DataFrame({"bus_id": ds.bus_ids, "name": [name_of.get(b, "") for b in ds.bus_ids], "kv": kv,
                               "vm_base_pu": base.vm, "vm_after_pu": best.vm, "dv_pu": best.vm - base.vm})
        bus_df.to_csv(out / "bus_voltage_before_after.csv", index=False, encoding="utf-8-sig")

    summary = {
        "timestamp": str(ts), "criterion_pu": [float(sr.vmin.min()), float(sr.vmax.max())], "tol_pu": tol,
        "switched_shunts": [{"device": sr.dev_name[k], "steps_mvar": list(d.steps)} for k, d in enumerate(sr.dev)],
        "base": {"violating_buses": [{"bus_id": int(ds.bus_ids[i]), "name": name_of.get(ds.bus_ids[i], ""),
                                      "kv": float(kv[i]), "vm_pu": float(base.vm[i])} for i in viol],
                 "vmax_pu": base.vmax, "losses_mw": base.losses_mw, "n_q_limited": base.n_q_limited},
        "min_operated_devices": n, "n_load_flows": n_eval, "search_seconds": round(secs, 1),
        "solutions": [{"operation": sr.describe(c.ops), "dq_mvar": c.dq_mvar, "vmax_pu": c.vmax, "vmin_pu": c.vmin,
                       "losses_mw": c.losses_mw, "n_q_limited": c.n_q_limited} for c in sols],
    }
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=float))
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=float))


if __name__ == "__main__":
    main()
