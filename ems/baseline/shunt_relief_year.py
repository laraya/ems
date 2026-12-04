"""Shunt-only relief of every violating baseline hour of the year.

For each hour with a voltage violation in a baseline run, the fewest switched
shunts whose step change clears every violation are searched with
``ShuntRelief.solve_hour`` (no OPF, dispatch and load unchanged, every
candidate checked with the baseline load flow). Days are run hour by hour
with warm starts as the baseline runner does; after the search of an hour the
base state is restored, so the next hour starts from the baseline solution.
Hours that cannot be cleared keep the baseline state; the best partial
operation is recorded for reference only. Hours are independent: daily
switching limits and continuity between hours are not considered.

    python -m ems.baseline.shunt_relief_year --config configs/baseline_2025_matpower.toml \
        --baseline results_archive/baseline_2025_matpower --out results/shunt_relief_year --workers 4

``--validate N`` re-checks N unresolved hours with the exhaustive pair search
(all 2-device combinations, ``ShuntRelief.search(2)``).
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from ems.vsc.dataset import KPGDataset

from .config import BaselineConfig
from .shunt_relief import Candidate, ShuntRelief

_SR: ShuntRelief | None = None


def _init(cfg: BaselineConfig) -> None:
    global _SR
    _SR = ShuntRelief(cfg)


def _ts(year: int, day: int, hour: int) -> datetime:
    return datetime(year, 1, 1) + timedelta(days=day - 1, hours=hour - 1)  # noqa: DTZ001


def _remaining(sr: ShuntRelief, c: Candidate) -> str:
    tol = sr.cfg.violation_tol_pu
    idx = np.flatnonzero((c.vm > sr.vmax + tol) | (c.vm < sr.vmin - tol))
    return " ".join(str(int(sr.ds.bus_ids[i])) for i in idx)


def _day(day: int, hours: list[int]) -> tuple[list[dict], dict]:
    sr = _SR
    prof = sr.ds.day(day)
    rows, volts = [], {}
    warm = False
    for h in range(1, max(hours) + 1):
        info = sr.m.set_hour(prof, h)
        sr.set_q({})
        ok, _ = sr.m.run(warm)
        warm = ok
        if h not in hours:
            continue
        ts = _ts(sr.ds.year, day, h)
        if not ok:
            rows.append({"timestamp": ts, "day": day, "hour": h, "status": "base_failed"})
            continue
        t0 = time.perf_counter()
        sr.capture_base(info)
        r = sr.solve_hour()
        base, sols, best = r["base"], r["solutions"], r["best"]
        row = {"timestamp": ts, "day": day, "hour": h,
               "n_viol_base": base.n_viol, "buses_base": _remaining(sr, base), "sum_excess_base": base.sum_excess,
               "vmax_base": base.vmax, "losses_base_mw": base.losses_mw, "n_q_limited_base": base.n_q_limited}
        applied = base
        if base.n_viol == 0:
            row["status"] = "no_violation"
        elif sols:
            s = sols[0]
            applied = s
            row.update({"status": "resolved", "n_ops": len(s.ops), "operation": sr.describe(s.ops),
                        "devices": " ".join(str(sr.dev[k].bus_id) for k, _ in s.ops), "dq_mvar": s.dq_mvar,
                        "n_alternatives": len(sols)})
        else:
            row.update({"status": "unresolved", "n_ops": 0})
            if best is not None:
                row.update({"best_partial_operation": sr.describe(best.ops),
                            "best_partial_n_viol": best.n_viol, "best_partial_buses": _remaining(sr, best),
                            "best_partial_sum_excess": best.sum_excess, "best_partial_vmax": best.vmax})
        row.update({"n_viol_after": applied.n_viol, "vmax_after": applied.vmax, "sum_excess_after": applied.sum_excess,
                    "losses_after_mw": applied.losses_mw, "n_q_limited_after": applied.n_q_limited,
                    "n_helpful_single": r["n_helpful"], "n_load_flows": r["n_load_flows"],
                    "seconds": time.perf_counter() - t0})
        rows.append(row)
        volts[ts] = (base.vm, applied.vm)
        sr.restore_base()
    return rows, volts


def _validate(day: int, hour: int) -> dict:
    sr = _SR
    sr.reproduce(day, hour)
    n, _, n_eval, best = sr.search(2)
    return {"timestamp": _ts(sr.ds.year, day, hour), "pair_search_min_ops": n, "pair_search_load_flows": n_eval,
            "pair_search_best": sr.describe(best.ops) if best is not None else "",
            "pair_search_best_n_viol": best.n_viol if best is not None else np.nan,
            "pair_search_best_sum_excess": best.sum_excess if best is not None else np.nan}


def target_hours(baseline: Path) -> pd.DataFrame:
    """Violating hours of a baseline run, without the hours the statistics exclude."""
    s = pd.read_csv(baseline / "hourly_summary.csv", parse_dates=["timestamp"])
    bad = ((s.dispatch != "ok") & (s.n_units_p_outside_limits > 0)) | (s.loadflow != "CONVERGED")
    return s[(s.n_bus_outside_limits > 0) & ~bad][["timestamp", "day", "hour"]]


def _pool(cfg: BaselineConfig):
    return ProcessPoolExecutor(cfg.workers, mp_context=mp.get_context("spawn"), initializer=_init, initargs=(cfg,))


def run(cfg: BaselineConfig, baseline: Path, out: Path, validate: int = 0, only_days: list[int] | None = None) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    tgt = target_hours(baseline)
    if only_days:
        tgt = tgt[tgt.day.isin(only_days)]
    days = tgt.groupby("day").hour.apply(list).to_dict()
    t0 = time.perf_counter()
    rows, volts = [], {}
    with _pool(cfg) as ex:
        futs = {ex.submit(_day, d, hs): d for d, hs in days.items()}
        for i, f in enumerate(as_completed(futs), 1):
            r, v = f.result()
            rows += r
            volts.update(v)
            if i % 20 == 0 or i == len(futs):
                print(f"{i}/{len(futs)} days, {time.perf_counter() - t0:.0f} s", flush=True)
    hours = pd.DataFrame(rows).sort_values("timestamp").reset_index(drop=True)
    hours.to_csv(out / "hours.csv", index=False, encoding="utf-8-sig")
    kd = KPGDataset(cfg.year_root, cfg.year)
    ts = sorted(volts)
    for k, name in ((0, "bus_voltage_base.csv.gz"), (1, "bus_voltage_after.csv.gz")):
        df = pd.DataFrame(np.array([volts[t][k] for t in ts]).round(5), columns=kd.bus_ids)
        df.insert(0, "timestamp", ts)
        df.to_csv(out / name, index=False)

    val = pd.DataFrame()
    if validate:
        un = hours[hours.status == "unresolved"].sort_values("sum_excess_base")
        if len(un):
            pick = un.iloc[np.unique(np.linspace(0, len(un) - 1, min(validate, len(un))).round().astype(int))]
            with _pool(cfg) as ex:
                val = pd.DataFrame([f.result() for f in
                                    [ex.submit(_validate, int(r.day), int(r.hour)) for r in pick.itertuples()]])
            val = val.merge(hours[["timestamp", "n_viol_base", "best_partial_operation", "best_partial_n_viol",
                                   "best_partial_sum_excess"]], on="timestamp")
            val.to_csv(out / "validation_pair_search.csv", index=False, encoding="utf-8-sig")
    summary = summarise(cfg, kd, hours, out, time.perf_counter() - t0, val)
    return summary


PYEONGTAEK = 51


def _cause(r) -> str:
    """Why an hour stays violated: the buses left after the best operation."""
    if r.status == "resolved":
        return "resolved"
    if r.status != "unresolved":
        return r.status
    left = {int(b) for b in str(r.get("best_partial_buses") if pd.notna(r.get("best_partial_buses"))
                                else r.buses_base).split()}
    return "unresolved_pyeongtaek" if PYEONGTAEK in left else "unresolved_other"


def summarise(cfg: BaselineConfig, kd, hours: pd.DataFrame, out: Path, secs: float, val: pd.DataFrame) -> dict:
    meta = kd.bus_meta
    hours["cause"] = hours.apply(_cause, axis=1)
    hours.to_csv(out / "hours.csv", index=False, encoding="utf-8-sig")
    st = hours.status.value_counts().to_dict()
    res = hours[hours.status == "resolved"]
    un = hours[hours.status == "unresolved"]

    # per bus: violation hours before / after (unresolved hours keep the baseline)
    def count(col):
        c = {}
        for s in hours[col].fillna(""):
            for b in str(s).split():
                c[int(b)] = c.get(int(b), 0) + 1
        return c

    before, after = count("buses_base"), count("buses_base")
    for r in res.itertuples():
        for b in str(r.buses_base).split():
            after[int(b)] -= 1
    partial = count("best_partial_buses")
    buses = pd.DataFrame({"bus_id": sorted(before)})
    buses["name"] = [meta.at[b, "name_Korean"] for b in buses.bus_id]
    buses["kv"] = [int(meta.at[b, "base_kv"]) for b in buses.bus_id]
    buses["violation_hours_base"] = [before[b] for b in buses.bus_id]
    buses["violation_hours_after"] = [after.get(b, 0) for b in buses.bus_id]
    buses["resolved_hours"] = buses.violation_hours_base - buses.violation_hours_after
    buses["remaining_with_best_partial"] = [partial.get(b, 0) for b in buses.bus_id]
    buses = buses.sort_values("violation_hours_base", ascending=False)
    buses.to_csv(out / "buses.csv", index=False, encoding="utf-8-sig")

    dev = res.devices.str.split().explode().value_counts().rename_axis("bus_id").reset_index(name="hours_used")
    dev["bus_id"] = dev.bus_id.astype(float).astype(int)
    dev["device"] = [f"{meta.at[b, 'name_Korean']}({b})" for b in dev.bus_id]
    ops = res.operation.value_counts().rename_axis("operation").reset_index(name="hours")
    ops.to_csv(out / "operations.csv", index=False, encoding="utf-8-sig")
    pops = un.best_partial_operation.fillna("(개선 없음)").value_counts().rename_axis("operation").reset_index(
        name="hours")
    pops.to_csv(out / "partial_operations.csv", index=False, encoding="utf-8-sig")

    m = hours.assign(month=pd.to_datetime(hours.timestamp).dt.month).groupby(["month", "cause"]).size().unstack(
        fill_value=0)
    m.to_csv(out / "monthly.csv", encoding="utf-8-sig")

    summary = {
        "engine": cfg.engine, "year": cfg.year, "hours_searched": len(hours), "status": st,
        "cause": hours.cause.value_counts().to_dict(),
        "resolved_by_n_ops": res.n_ops.value_counts().sort_index().to_dict(),
        "violation_hours_base": int((hours.n_viol_base > 0).sum()),
        "violation_hours_after": int((hours.n_viol_after > 0).sum()),
        "violating_bus_hours_base": int(hours.n_viol_base.sum()),
        "violating_bus_hours_after": int(hours.n_viol_after.sum()),
        "vmax_base": float(hours.vmax_base.max()), "vmax_after": float(hours.vmax_after.max()),
        "unresolved_with_partial_improvement": int(un.best_partial_operation.notna().sum()),
        "unresolved_bus_hours_with_best_partial": int(un.best_partial_n_viol.fillna(un.n_viol_base).sum()),
        "device_hours_used": dict(zip(dev.device, dev.hours_used.astype(int))),
        "load_flows": int(hours.n_load_flows.sum()), "seconds": round(secs, 1),
        "validation_pair_search": {"hours": len(val),
                                   "found_solution": int((val.pair_search_min_ops > 0).sum()) if len(val) else 0}
        if len(val) else None,
    }
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=int))
    figures(hours, buses, dev, m, out)
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=int))
    return summary


# ---------------------------------------------------------------------------
CAUSES = {  # categorical slots 1, 2, 4
    "resolved": ("#257de0", "조상설비만으로 해소"),
    "unresolved_pyeongtaek": ("#f47230", "해소 안 됨 — 평택(51) 남음"),
    "unresolved_other": ("#f2a600", "해소 안 됨 — 그 밖 (신안 등)"),
}


def _stack(ax, index, table: pd.DataFrame, total_labels: bool = True) -> None:
    from .report import INK2

    bottom = np.zeros(len(index))
    for key, (col, lab) in CAUSES.items():
        v = table.get(key, pd.Series(0, index=table.index)).reindex(index, fill_value=0).to_numpy()
        n = int(v.sum())
        if not n:
            continue
        ax.bar(index, v, bottom=bottom, width=0.72, color=col, label=f"{lab} ({n:,} h)", zorder=2,
               edgecolor="white", linewidth=1)
        bottom += v
    ax.set_ylim(0, bottom.max() * 1.12)
    if total_labels:
        for x, t in zip(index, bottom):
            if t:
                ax.text(x, t, f"{int(t)}", ha="center", va="bottom", fontsize=8, color=INK2)


def figures(hours: pd.DataFrame, buses: pd.DataFrame, dev: pd.DataFrame, monthly: pd.DataFrame, out: Path) -> None:
    from .report import INK2, _style

    plt = _style()

    # 1. month
    fig, ax = plt.subplots(figsize=(9, 3.9))
    _stack(ax, np.arange(1, 13), monthly)
    ax.set_xticks(range(1, 13), [f"{k}월" for k in range(1, 13)])
    ax.set_ylabel("위반이 있는 시간 (h)")
    ax.grid(axis="y")
    ax.legend(loc="upper right", frameon=False, fontsize=8.5)
    ax.set_title("월별 위반 시간 — 조상설비만으로 해소되는지")
    fig.tight_layout()
    fig.savefig(out / "fig_monthly.png", dpi=150)
    plt.close(fig)

    # 2. hour of day
    hod = hours.assign(h=pd.to_datetime(hours.timestamp).dt.hour).groupby(["h", "cause"]).size().unstack(fill_value=0)
    fig, ax = plt.subplots(figsize=(9, 3.9))
    _stack(ax, np.arange(24), hod)
    ax.set_xticks(range(24), [f"{k}" for k in range(24)])
    ax.set_xlabel("시각 (시)")
    ax.set_ylabel("위반이 있는 시간 (h)")
    ax.grid(axis="y")
    ax.legend(loc="upper right", frameon=False, fontsize=8.5)
    ax.set_title("시각별 위반 시간 — 낮(전남 서남부)은 해소, 밤·새벽(평택)은 해소 안 됨")
    fig.tight_layout()
    fig.savefig(out / "fig_hour_of_day.png", dpi=150)
    plt.close(fig)

    # 3. bus: violation hours before / after
    b = buses.iloc[::-1]
    fig, ax = plt.subplots(figsize=(8.6, 0.36 * len(b) + 1.4))
    y = np.arange(len(b))
    ax.barh(y + 0.19, b.violation_hours_base, height=0.36, color="#a8a8a8", label="baseline", zorder=2)
    ax.barh(y - 0.19, b.violation_hours_after, height=0.36, color="#f47230",
            label="조상설비 조작 후 (해소 안 된 시간은 baseline 유지)", zorder=2)
    for yy, v0, v1 in zip(y, b.violation_hours_base, b.violation_hours_after):
        ax.text(v0, yy + 0.19, f" {v0:,}", va="center", fontsize=8, color=INK2)
        ax.text(v1, yy - 0.19, f" {v1:,}", va="center", fontsize=8, color=INK2)
    ax.set_yticks(y, [f"{n}({i}) {k}kV" for n, i, k in zip(b.name, b.bus_id, b.kv)])
    ax.set_xlabel("위반 시간 (h)")
    ax.grid(axis="x")
    ax.legend(loc="lower right", frameon=False, fontsize=8.5)
    ax.set_title("모선별 위반 시간 — baseline vs 조상설비 조작 후")
    fig.tight_layout()
    fig.savefig(out / "fig_buses.png", dpi=150)
    plt.close(fig)

    # 4. devices used in the solutions (only when more than one)
    if len(dev) > 1:
        d = dev.iloc[::-1]
        fig, ax = plt.subplots(figsize=(7, 0.4 * len(d) + 1.3))
        ax.barh(np.arange(len(d)), d.hours_used, color="#257de0", height=0.6, zorder=2)
        for yy, v in enumerate(d.hours_used):
            ax.text(v, yy, f" {v:,} h", va="center", fontsize=8.5, color=INK2)
        ax.set_yticks(np.arange(len(d)), d.device)
        ax.set_xlabel("해소한 시간에 투입한 시간 수 (h)")
        ax.grid(axis="x")
        ax.set_title("해소에 쓰인 조상설비")
        fig.tight_layout()
        fig.savefig(out / "fig_devices.png", dpi=150)
        plt.close(fig)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default="configs/baseline_2025_matpower.toml")
    ap.add_argument("--baseline", default="results_archive/baseline_2025_matpower",
                    help="baseline run whose violating hours are searched")
    ap.add_argument("--out", default="results/shunt_relief_year")
    ap.add_argument("--workers", type=int, default=None)
    ap.add_argument("--days", default="", help="only these days, e.g. 124,356 (test runs)")
    ap.add_argument("--summarise-only", action="store_true",
                    help="rebuild tables and figures from hours.csv (and validation_pair_search.csv) in --out")
    ap.add_argument("--validate", type=int, default=0, help="unresolved hours re-checked by the exhaustive pair search")
    a = ap.parse_args(argv)
    cfg = BaselineConfig.from_toml(a.config)
    if a.workers:
        cfg.workers = a.workers
    if a.summarise_only:
        out = Path(a.out)
        hours = pd.read_csv(out / "hours.csv", parse_dates=["timestamp"],
                            dtype={"buses_base": str, "best_partial_buses": str, "devices": str})
        vp = out / "validation_pair_search.csv"
        val = pd.read_csv(vp) if vp.exists() else pd.DataFrame()
        prev = json.loads((out / "summary.json").read_text()) if (out / "summary.json").exists() else {}
        summarise(cfg, KPGDataset(cfg.year_root, cfg.year), hours, out, prev.get("seconds", np.nan), val)
        return
    days = [int(x) for x in a.days.split(",") if x]
    run(cfg, Path(a.baseline), Path(a.out), a.validate, days or None)


if __name__ == "__main__":
    main()
