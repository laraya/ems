"""Annual baseline load flow of KPG 193 with pandapower (no voltage control).

Per hour: net load, hydro / pumped-storage output, unit commitment and a
network-free economic dispatch are loaded into the pandapower model; the case
voltage set-points are kept, switched shunts stay off. A Newton-Raphson load
flow with reactive limits (PV -> PQ) and a distributed slack then gives the
bus voltages, which are checked against the voltage criterion (default
0.95-1.05 pu at all nominal voltages).

Days are computed in parallel and checkpointed under ``parts/``.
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

from ems.vsc.dataset import HOURS, KPGDataset

from .config import BaselineConfig

log = logging.getLogger(__name__)


def _ts(year: int, day: int, hour: int) -> datetime:
    return datetime(year, 1, 1) + timedelta(days=day - 1, hours=hour - 1)


_M = None  # BaselineModel or OLFModel of this worker


def _init(cfg: BaselineConfig) -> None:
    global _M
    import warnings

    warnings.filterwarnings("ignore", category=FutureWarning)
    logging.getLogger("pandapower").setLevel(logging.ERROR)
    ds = KPGDataset(cfg.year_root, cfg.year)
    if cfg.engine == "openloadflow":
        from .olf import OLFModel

        _M = OLFModel(ds, cfg)
    elif cfg.engine == "matpower":
        from .mpw import MatpowerModel

        _M = MatpowerModel(ds, cfg)
    else:
        from .network import BaselineModel

        _M = BaselineModel(ds, cfg)


def _day(day: int, out: Path) -> tuple[int, dict]:
    try:
        return _run_day(day, out)
    except Exception as exc:
        # the GNU Octave session of the MATPOWER engine dies now and then in
        # long runs (oct2py "Session died"); the same day then runs fine in a
        # fresh session, so restart it and retry the day once
        if _M.cfg.engine != "matpower" or "Session died" not in str(exc):
            raise
        log.warning("day %d: Octave session died, restarting and retrying the day", day)
        _init(_M.cfg)
        return _run_day(day, out)


def _run_day(day: int, out: Path) -> tuple[int, dict]:
    m = _M
    ds, cfg = m.ds, m.cfg
    prof = ds.day(day)
    tol = cfg.violation_tol_pu
    gen_rows, bus_rows, summ = [], [], []
    warm = False
    for h in range(1, HOURS + 1):
        ts = _ts(ds.year, day, h)
        t0 = time.perf_counter()
        info = m.set_hour(prof, h)
        ok, init = m.run(warm)
        warm = ok
        row = {"timestamp": ts, "day": day, "hour": h, "loadflow": "CONVERGED" if ok else "FAILED",
               "init": init, "dispatch": info["dispatch"], "demand_mw": info["demand_mw"],
               "n_units_online": int(info["online"].sum())}
        if ok:
            r = m.results(info)
            vm = r["vm"]
            g = r["gens"]
            for idx, gr in g.iterrows():
                gen_rows.append((ts, day, h, gr["name"], int(gr.bus), gr.p_mw_res, gr.q_mvar_res, gr.vm_pu,
                                 bool(r["q_limited"][idx])))
            under, over = vm < m.vmin - tol, vm > m.vmax + tol
            row.update({
                "losses_mw": r["losses_mw"], "slack_mw": r["slack_mw"],
                "vmin_pu": float(vm.min()), "vmax_pu": float(vm.max()),
                "n_bus_under": int(under.sum()), "n_bus_over": int(over.sum()),
                "n_bus_outside_limits": int((under | over).sum()),
                "n_units_q_limited": int(r["q_limited"].sum()),
                "n_units_p_outside_limits": r["n_units_p_outside_limits"],
            })
        else:
            vm = np.full(ds.n_bus, np.nan)
        bus_rows.append(vm)
        row["seconds"] = time.perf_counter() - t0
        summ.append(row)
    gen_df = pd.DataFrame(gen_rows, columns=["timestamp", "day", "hour", "unit_id", "bus_id", "p_mw", "q_mvar",
                                             "v_set_pu", "q_limited"])
    bus_df = pd.DataFrame(np.array(bus_rows), columns=ds.bus_ids)
    bus_df.insert(0, "timestamp", [_ts(ds.year, day, h) for h in range(1, HOURS + 1)])
    with open(out / f"day_{day:03d}.pkl", "wb") as fh:
        pickle.dump({"gen": gen_df, "bus": bus_df, "summary": pd.DataFrame(summ)}, fh)
    return day, {"failed": sum(s["loadflow"] != "CONVERGED" for s in summ),
                 "violating_hours": sum(s.get("n_bus_outside_limits", 0) > 0 for s in summ)}


def run_year(cfg: BaselineConfig, out_dir: str | Path, days: list[int] | None = None) -> dict:
    out = Path(out_dir)
    parts = out / "parts"
    parts.mkdir(parents=True, exist_ok=True)
    ds = KPGDataset(cfg.year_root, cfg.year)
    days = list(days or range(1, ds.n_days + 1))
    todo = [d for d in days if not (parts / f"day_{d:03d}.pkl").exists()]
    log.info("baseline load flow for %d days (%d already done)", len(todo), len(days) - len(todo))
    t0 = time.time()
    if cfg.workers <= 1:
        _init(cfg)
        for i, d in enumerate(todo, 1):
            _, info = _day(d, parts)
            log.info("day %d %s (%d/%d, %.0fs)", d, info, i, len(todo), time.time() - t0)
    elif todo:
        ctx = mp.get_context("spawn")
        with ProcessPoolExecutor(cfg.workers, mp_context=ctx, initializer=_init, initargs=(cfg,)) as ex:
            futs = [ex.submit(_day, d, parts) for d in todo]
            for i, f in enumerate(as_completed(futs), 1):
                d, info = f.result()
                log.info("day %d %s (%d/%d, %.0fs)", d, info, i, len(todo), time.time() - t0)

    loaded = []
    for d in days:
        with open(parts / f"day_{d:03d}.pkl", "rb") as fh:
            loaded.append(pickle.load(fh))
    gen = pd.concat([p["gen"] for p in loaded], ignore_index=True)
    bus = pd.concat([p["bus"] for p in loaded], ignore_index=True)
    summ = pd.concat([p["summary"] for p in loaded], ignore_index=True)
    gen.to_csv(out / "generator_results.csv.gz", index=False, float_format="%.5f")
    bus.to_csv(out / "bus_voltage.csv.gz", index=False, float_format="%.5f")
    summ.to_csv(out / "hourly_summary.csv", index=False, float_format="%.5f")

    conv = summ["loadflow"] == "CONVERGED"
    report = {
        "year": cfg.year, "mode": "baseline", "engine": cfg.engine, "hours": int(len(summ)),
        "voltage_limits_pu": {str(k): [v.vmin, v.vmax] for k, v in cfg.voltage_limits.items()},
        "violation_tol_pu": cfg.violation_tol_pu,
        "native": cfg.native, "hvdc_q_mode": cfg.hvdc_q_mode, "distributed_slack": cfg.distributed_slack,
        "enforce_q_lims": cfg.enforce_q_lims,
        "loadflow": summ["loadflow"].value_counts().to_dict(),
        "dispatch": summ["dispatch"].value_counts().to_dict(),
        "vmin_pu": float(summ.loc[conv, "vmin_pu"].min()), "vmax_pu": float(summ.loc[conv, "vmax_pu"].max()),
        "hours_with_bus_outside_limits": int((summ["n_bus_outside_limits"] > 0).sum()),
        "hours_with_bus_over": int((summ["n_bus_over"] > 0).sum()),
        "hours_with_bus_under": int((summ["n_bus_under"] > 0).sum()),
        "bus_hours_outside_limits": int(summ["n_bus_outside_limits"].sum()),
        "annual_losses_gwh": float(summ.loc[conv, "losses_mw"].sum() / 1000),
        "hours_with_q_limited_units": int((summ["n_units_q_limited"] > 0).sum()),
        "hours_with_units_p_outside_limits": int((summ["n_units_p_outside_limits"] > 0).sum()),
        "runtime_seconds": round(time.time() - t0, 1),
    }
    (out / "summary.json").write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    return report
