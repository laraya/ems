"""Compare baseline runs of different load-flow engines (pandapower,
PowSyBl OpenLoadFlow, MATPOWER).

``python -m ems.baseline.compare --runs results/baseline_2025 results/baseline_2025_olf
results/baseline_2025_matpower --config configs/baseline_2025.toml --out results/compare``

The runs must use the same inputs and criterion; hours that any run excludes
(not converged, or units pushed outside Pmin / Pmax by the slack) are left out
of every statistic. Every pair of runs is compared. Writes, into ``--out``:

* ``compare_summary.csv`` headline figures per engine
* ``compare_pairs.csv``   per pair: voltage gap, violation and reactive-limit agreement, losses gap
* ``compare_buses.csv``   per bus: violation hours and Vmax per engine, largest voltage gap per pair
* ``compare_hours.csv``   hours whose set of violating buses is not the same in every run
* ``compare.md``          the tables above (Korean), with the figures
* ``fig_*.png``           figures
"""

from __future__ import annotations

import argparse
import json
from itertools import combinations
from pathlib import Path

import numpy as np
import pandas as pd

from .config import BaselineConfig
from .report import AXIS, INK2, _fmt_ts, _md_table, _style, bus_label, load

# categorical slots 1-3 for the engines, 7 / 4 / 5 / 6 / 8 / 1 for the pairs (up to 4 runs)
ENGINE_COLOR = {"pandapower": "#257de0", "OpenLoadFlow": "#f47230", "MATPOWER": "#00b894"}
PAIR_COLORS = ["#6a4ce2", "#f2a600", "#ee7fac", "#008a17", "#ec4647", "#257de0"]
ENGINE_NAME = {"pandapower": "pandapower", "openloadflow": "OpenLoadFlow", "matpower": "MATPOWER"}


def _engine_name(out: Path) -> str:
    try:
        return ENGINE_NAME[json.loads((out / "summary.json").read_text())["engine"]]
    except (FileNotFoundError, KeyError):
        return out.name


def _color(name: str, i: int) -> str:
    return ENGINE_COLOR.get(name, PAIR_COLORS[i % len(PAIR_COLORS)])


def unit_limits(ds, cfg: BaselineConfig) -> pd.DataFrame:
    """P and Q limits of every unit as modelled (conventional, hydro, PSH)."""
    c = ds.case
    lim = {f"G{g}": (c["gen"][i, 9], c["gen"][i, 8], c["gen"][i, 4], c["gen"][i, 3]) for i, g in enumerate(ds.gen_ids)}
    for pre, cap in (("H", ds.cap_hydro), ("P", ds.cap_psh)):
        for i in np.flatnonzero(cap > 0):
            q = cfg.hydro_q_ratio * cap[i]
            lim[f"{pre}{ds.bus_ids[i]}"] = (np.nan, np.nan, -q, q)
    return pd.DataFrame(lim, index=["pmin", "pmax", "qmin", "qmax"]).T


def consistency(g: pd.DataFrame, v: pd.DataFrame, lim: pd.DataFrame) -> dict:
    """Physical consistency of the unit results of one run.

    A unit at Qmax must not see a bus voltage above its set-point (it would
    then lower its output and regulate again), at Qmin not below it; inside its
    limits it holds the set-point. Q and P must stay inside the limits."""
    g = g.join(lim, on="unit_id")
    vb = v.stack()
    vb.index.names = ["timestamp", "bus_id"]
    g = g.merge(vb.rename("v").reset_index().astype({"bus_id": int}), on=["timestamp", "bus_id"], how="left")
    at_max, at_min = g.q_mvar >= g.qmax - 1e-3, g.q_mvar <= g.qmin + 1e-3
    wrong = (at_max & (g.v > g.v_set_pu + 1e-4)) | (at_min & (g.v < g.v_set_pu - 1e-4))
    q_out = (g.q_mvar > g.qmax + 1) | (g.q_mvar < g.qmin - 1)
    above, below = (g.p_mw - g.pmax).clip(lower=0), (g.pmin - g.p_mw).clip(lower=0)
    p_out = (above > 1e-3) | (below > 1e-3)
    return {
        "unit-hours at a Q limit on the wrong side of V set-point": int(wrong.sum()),
        "hours with such a unit": int(g.loc[wrong, "timestamp"].nunique()),
        "max |V - Vset| at a Q limit (wrong side, pu)": float((g.v - g.v_set_pu)[wrong].abs().max()) if wrong.any() else 0.0,
        "unit-hours with Q outside limits (> 1 Mvar)": int(q_out.sum()),
        "unit-hours with P outside Pmin / Pmax": int(p_out.sum()),
        "max P above Pmax (MW)": float(above.max()),
        "max P below Pmin (MW)": float(below.max()),
    }


def analyse(cfg: BaselineConfig, runs: list[Path]) -> dict:
    d = [load(cfg, p) for p in runs]
    names = [_engine_name(p) for p in runs]
    if len(set(names)) < len(names):
        names = [f"{n} ({p.name})" for n, p in zip(names, runs)]
    valid = ~np.logical_or.reduce([x["invalid"].to_numpy() for x in d])
    idx = d[0]["invalid"].index[valid]
    v = {n: x["v"].loc[idx] for n, x in zip(names, d)}
    o = {n: x["over"].loc[idx] | x["under"].loc[idx] for n, x in zip(names, d)}
    s = {n: x["summ"].loc[idx] for n, x in zip(names, d)}
    meta = d[0]["meta"]

    # --- per engine ---------------------------------------------------------------
    rows = {}
    for n, x in zip(names, d):
        rows[n] = {
            "converged hours": int((x["summ"]["loadflow"] == "CONVERGED").sum()),
            "excluded hours": int(x["invalid"].sum()),
            "hours with a violation": int(o[n].any(axis=1).sum()),
            "violating buses": int(o[n].any().sum()),
            "violating bus-hours": int(o[n].to_numpy().sum()),
            "Vmax (pu)": float(v[n].max().max()),
            "Vmin (pu)": float(v[n].min().min()),
            "losses (GWh)": float(s[n]["losses_mw"].sum() / 1000),
            "Q-limited unit-hours": int(s[n]["n_units_q_limited"].sum()),
            "mean slack (MW)": float(s[n]["slack_mw"].mean()),
            "median seconds per hour": float(x["summ"]["seconds"].median()),
        }

    # --- reactive-limit flags per unit-hour, and physical consistency ------------------
    lim = unit_limits(d[0]["ds"], cfg)
    gens = {}
    for n, p in zip(names, runs):
        g = pd.read_csv(p / "generator_results.csv.gz",
                        usecols=["timestamp", "unit_id", "bus_id", "p_mw", "q_mvar", "v_set_pu", "q_limited"],
                        parse_dates=["timestamp"])
        g = g[g.timestamp.isin(idx)]
        rows[n].update(consistency(g, v[n], lim))
        gens[n] = g.set_index(["timestamp", "unit_id"])[["q_mvar", "q_limited"]]
    summary = pd.DataFrame(rows).rename_axis("metric").reset_index()


    # --- per pair -----------------------------------------------------------------------
    pairs, dv = [], {}
    for a, b in combinations(names, 2):
        key = f"{b} − {a}"
        dv[key] = v[b] - v[a]
        ad = dv[key].abs().to_numpy().ravel()
        oa, ob = o[a].to_numpy(), o[b].to_numpy()
        ha, hb = oa.any(axis=1), ob.any(axis=1)
        j = gens[a].join(gens[b], how="outer", lsuffix="_a", rsuffix="_b")
        m = j.q_limited_a.notna() & j.q_limited_b.notna()
        qa, qb = j.loc[m, "q_limited_a"].astype(bool), j.loc[m, "q_limited_b"].astype(bool)
        pairs.append({
            "pair": key, "mean_abs_dv_pu": float(ad.mean()), "p99_abs_dv_pu": float(np.quantile(ad, 0.99)),
            "max_abs_dv_pu": float(ad.max()), "bus_hours_dv_gt_1e-3": int((ad > 1e-3).sum()),
            "violating_bus_hours_both": int((oa & ob).sum()), f"only_{a}": None, f"only_{b}": None,
            "violating_bus_hours_only_first": int((oa & ~ob).sum()),
            "violating_bus_hours_only_second": int((~oa & ob).sum()),
            "violation_hours_differing": int((ha != hb).sum()),
            "max_abs_losses_gap_mw": float((s[b]["losses_mw"] - s[a]["losses_mw"]).abs().max()),
            "mean_losses_gap_mw": float((s[b]["losses_mw"] - s[a]["losses_mw"]).mean()),
            "unit_hours_missing": int((~m).sum()),
            "q_limit_agreement_pct": float(100 * (qa == qb).mean()),
            "q_limited_only_first": int((qa & ~qb).sum()), "q_limited_only_second": int((~qa & qb).sum()),
            "mean_abs_dq_mvar": float((j.loc[m, "q_mvar_b"] - j.loc[m, "q_mvar_a"]).abs().mean()),
        })
        for k in (f"only_{a}", f"only_{b}"):
            pairs[-1].pop(k)
    pairs = pd.DataFrame(pairs)

    # --- per bus -------------------------------------------------------------------------
    buses = sorted(set().union(*[set(o[n].columns[o[n].any()]) for n in names]))
    bt = pd.DataFrame({
        "bus_id": buses,
        "name_kr": [meta.at[x, "name_Korean"] for x in buses],
        "name_en": [meta.at[x, "name_English"] for x in buses],
        "kv": [int(meta.at[x, "base_kv"]) for x in buses],
    })
    for n in names:
        bt[f"hours_{n}"] = [int(o[n][x].sum()) for x in buses]
    bt["hours_all"] = [int(np.logical_and.reduce([o[n][x].to_numpy() for n in names]).sum()) for x in buses]
    for n in names:
        bt[f"vmax_{n}"] = [float(v[n][x].max()) for x in buses]
    for k, g in dv.items():
        bt[f"max_abs_dv {k}"] = [float(g[x].abs().max()) for x in buses]
    bt = bt.sort_values(f"hours_{names[0]}", ascending=False).reset_index(drop=True)

    # --- hours whose violating set differs ----------------------------------------------
    stack = np.stack([o[n].to_numpy() for n in names])
    differ = (stack != stack[0]).any(axis=(0, 2))
    cols = o[names[0]].columns
    hrs = []
    for t in np.flatnonzero(differ):
        row = {"timestamp": idx[t]}
        for k, n in enumerate(names):
            row[f"n_{n}"] = int(stack[k, t].sum())
        diff_bus = cols[(stack[:, t] != stack[0, t]).any(axis=0) | (stack[:, t] != stack[:, t].all(axis=0)).any(axis=0)]
        row["buses_differing"] = ", ".join(bus_label(meta, x) for x in diff_bus)
        row["max_v_differing_pu"] = float(max(v[n].iloc[t][diff_bus].max() for n in names))
        row["max_abs_dv_pu"] = float(max(g.iloc[t].abs().max() for g in dv.values()))
        hrs.append(row)
    hours = pd.DataFrame(hrs)
    return {"names": names, "summary": summary, "pairs": pairs, "buses": bt, "hours": hours, "dv": dv,
            "v": v, "s": s, "d": dict(zip(names, d)), "meta": meta, "idx": idx}


# ---------------------------------------------------------------------------
# figures
# ---------------------------------------------------------------------------
def _sci(ax, axis="x"):
    from matplotlib.ticker import FuncFormatter

    f = FuncFormatter(lambda x, _: f"1e{round(np.log10(x))}" if x > 0 else "")
    (ax.xaxis if axis == "x" else ax.yaxis).set_major_formatter(f)


def fig_dv(r: dict, path: Path) -> None:
    import matplotlib.pyplot as plt

    fig, (a1, a2) = plt.subplots(1, 2, figsize=(11.5, 4.4), gridspec_kw={"width_ratios": [1.15, 1]})
    for i, (k, g) in enumerate(r["dv"].items()):
        x = np.sort(np.maximum(g.abs().to_numpy().ravel(), 1e-7))
        a1.plot(x, 1 - np.arange(len(x)) / len(x), color=PAIR_COLORS[i], lw=2,
                label=f"{k}  (p99 {np.quantile(x, 0.99):.0e}, 최대 {x.max():.1e})")
    a1.set_xscale("log"), a1.set_yscale("log")
    _sci(a1, "x"), _sci(a1, "y")
    a1.text(1.2e-7, 0.4, " ΔV = 0\n (결과 파일 정밀도 1e-5 pu)", color=INK2, fontsize=8.5, va="top")
    a1.set_xlabel("모선 전압 차 |ΔV|  (pu, log)")
    a1.set_ylabel("모선-시간 비율 (≥ x, log)")
    a1.set_title("엔진 쌍별 전압 차의 분포 (모선 × 시간)", loc="left")
    a1.legend(loc="lower left", fontsize=8)
    # daily maximum |dV| over the network, per pair
    for i, (k, g) in enumerate(r["dv"].items()):
        dm = g.abs().max(axis=1).resample("D").max().dropna()
        a2.step(dm.index, dm.to_numpy() * 1e4, where="post", lw=1.2, color=PAIR_COLORS[i], label=k)
    a2.set_ylim(0, None)
    a2.set_ylabel("일 최대 |ΔV| (×10⁻⁴ pu)")
    a2.set_title("날짜별 계통 최대 전압 차", loc="left")
    a2.legend(loc="upper right", fontsize=8)
    import matplotlib.dates as mdates

    a2.xaxis.set_major_locator(mdates.MonthLocator())
    a2.xaxis.set_major_formatter(mdates.DateFormatter("%-m월"))
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def fig_violation_hours(r: dict, path: Path) -> None:
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch

    names, bt = r["names"], r["buses"][::-1]
    n = len(names)
    hgt = 0.8 / n
    y = np.arange(len(bt))
    fig, ax = plt.subplots(figsize=(9.5, 0.5 * len(bt) + 1.4))
    for k, nm in enumerate(names):
        ax.barh(y + (n - 1) / 2 * hgt - k * hgt, bt[f"hours_{nm}"], height=hgt * 0.92, color=_color(nm, k))
    hc = [f"hours_{nm}" for nm in names]
    for yy, (_, row) in zip(y, bt.iterrows()):
        vals = [int(row[c]) for c in hc]
        ax.text(max(vals), yy, "  " + " / ".join(f"{x:,}" for x in vals), va="center", fontsize=8.5, color=INK2)
    ax.set_yticks(y, [f"{bus_label(r['meta'], b)} · {k} kV" for b, k in zip(bt.bus_id, bt.kv)])
    ax.set_xlim(0, bt[hc].max().max() * 1.35)
    ax.set_xlabel("전압 위반 시간 (h, 0.95–1.05 pu)")
    title = "모선별 전압 위반 시간: " + " / ".join(names)
    if len(title) > 80:  # long run names: one per line
        title = "모선별 전압 위반 시간 (막대 위→아래): " + "\n".join(names)
    ax.set_title(title, loc="left")
    ax.legend(handles=[Patch(color=_color(nm, k), label=nm) for k, nm in enumerate(names)], loc="lower right")
    ax.grid(axis="y", visible=False)
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def fig_hourly(r: dict, path: Path) -> None:
    import matplotlib.pyplot as plt

    names, s = r["names"], r["s"]
    ref = names[0]
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(11.5, 4.4))
    lo = min(s[n]["vmax_pu"].min() for n in names)
    hi = max(s[n]["vmax_pu"].max() for n in names)
    for k, n in enumerate(names[1:], 1):
        a1.scatter(s[ref]["vmax_pu"], s[n]["vmax_pu"], s=4, color=_color(n, k), alpha=0.35, lw=0, label=n)
    a1.plot([lo, hi], [lo, hi], color=INK2, lw=1)
    a1.axvline(1.05, color=AXIS, ls="--", lw=1), a1.axhline(1.05, color=AXIS, ls="--", lw=1)
    a1.set_xlabel(f"{ref} 시간별 최고 전압 (pu)"), a1.set_ylabel("다른 엔진의 시간별 최고 전압 (pu)")
    a1.set_title("시간별 최고 모선 전압", loc="left")
    a1.set_aspect("equal")
    a1.legend(loc="upper left", markerscale=4)
    gaps = {n: (s[n]["losses_mw"] - s[ref]["losses_mw"]).to_numpy() for n in names[1:]}
    allg = np.concatenate(list(gaps.values()))
    bins = np.linspace(np.quantile(allg, 0.0005), np.quantile(allg, 0.9995), 80)
    for k, n in enumerate(names[1:], 1):
        a2.hist(np.clip(gaps[n], bins[0], bins[-1]), bins=bins, histtype="step", lw=1.8, color=_color(n, k),
                label=f"{n} − {ref}  (평균 {gaps[n].mean():+.2f} MW)")
    a2.axvline(0, color=INK2, lw=1)
    a2.set_xlabel(f"시간별 송전손실 차이 (MW, 기준 {ref}, 평균 손실 {s[ref]['losses_mw'].mean():.0f} MW)")
    a2.set_ylabel("시간 수")
    a2.set_title("시간별 송전손실 차이", loc="left")
    a2.set_ylim(0, a2.get_ylim()[1] * 1.25)
    a2.legend(loc="upper left", fontsize=8)
    a2.grid(axis="x", visible=False)
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def fig_runtime(r: dict, path: Path) -> None:
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    names = r["names"]
    xs = {n: r["d"][n]["summ"]["seconds"].to_numpy() for n in names}
    lo = min(x[x > 0].min() for x in xs.values())
    hi = max(x.max() for x in xs.values())
    bins = np.logspace(np.log10(lo), np.log10(hi), 80)
    fig, ax = plt.subplots(figsize=(8.5, 3.8))
    for k, n in enumerate(names):
        ax.hist(xs[n], bins=bins, histtype="stepfilled", alpha=0.55, color=_color(n, k),
                label=f"{n}  (중앙값 {np.median(xs[n]) * 1000:.0f} ms)")
        ax.hist(xs[n], bins=bins, histtype="step", lw=1.2, color=_color(n, k))
    ax.set_xscale("log")
    ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{x:g}"))
    ax.set_xlabel("1시간 조류계산 소요 시간 (s, log) — 입력 갱신 + 계산 + 결과 추출, 작업자 1개 기준")
    ax.set_ylabel("시간 수")
    ax.set_title("계산 시간 분포 (8,760 h)", loc="left")
    ax.legend(loc="upper right")
    ax.grid(axis="x", visible=False)
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


# ---------------------------------------------------------------------------
def _fmt(v) -> str:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return ""
    if isinstance(v, (int, np.integer)) or float(v).is_integer():
        return f"{int(v):,}"
    if abs(v) < 0.01:
        return f"{v:.1e}"
    return f"{v:,.4f}" if abs(v) < 10 else f"{v:,.2f}"


def markdown(r: dict) -> str:
    names = r["names"]
    s = r["summary"].copy()
    for c in names:
        s[c] = s[c].map(_fmt)
    p = r["pairs"].set_index("pair").T.reset_index().rename(columns={"index": "항목"})
    for c in p.columns[1:]:
        p[c] = p[c].map(_fmt)
    bt = r["buses"].copy()
    bt.insert(0, "모선", [bus_label(r["meta"], b) for b in bt.bus_id])
    bt = bt.drop(columns=["bus_id", "name_kr", "name_en"])
    for c in bt.columns[2:]:
        if c.startswith("vmax"):
            bt[c] = bt[c].map("{:.4f}".format)
        elif c.startswith("max_abs"):
            bt[c] = bt[c].map("{:.1e}".format)
    h = r["hours"].copy()
    if len(h):
        h["timestamp"] = h["timestamp"].map(_fmt_ts)
        h["max_v_differing_pu"] = h["max_v_differing_pu"].map("{:.5f}".format)
        h["max_abs_dv_pu"] = h["max_abs_dv_pu"].map("{:.1e}".format)
    lines = [
        f"# 조류계산 엔진 비교: {' / '.join(names)} (KPG 193, 2025)", "",
        ("같은 입력(부하·재생에너지·수력/양수·기동정지·경제급전·전압 설정값)과 같은 기준(0.95–1.05 pu)으로 "
         "1년 8,760시간을 각 엔진에서 계산한 결과. 어느 한 엔진이라도 제외한 시간(미수렴, 또는 slack이 "
         f"발전기를 Pmin/Pmax 밖으로 밀어낸 시간)은 모든 통계에서 뺐다 (비교 {len(r['idx']):,} h)."), "",
        "## 엔진별 요약", "", _md_table(s), "",
        "## 엔진 쌍별 비교", "", _md_table(p), "",
        "`only_first` / `only_second`는 쌍 이름(두 번째 − 첫 번째)의 첫 번째 / 두 번째 엔진에서만 해당하는 경우다.", "",
        "![](fig_dv.png)", "", "![](fig_violation_hours.png)", "",
        "## 모선별 위반 시간", "", _md_table(bt), "",
        "## 위반 모선 구성이 엔진마다 다른 시간", "",
        (_md_table(h) if len(h) else "없음."), "",
        "![](fig_hourly.png)", "", "![](fig_runtime.png)", "",
    ]
    return "\n".join(lines)


def write_compare(cfg: BaselineConfig, runs: list[str | Path], out_dir: str | Path) -> dict:
    import matplotlib

    matplotlib.use("Agg")
    runs, out = [Path(p) for p in runs], Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    r = analyse(cfg, runs)
    r["summary"].to_csv(out / "compare_summary.csv", index=False, encoding="utf-8-sig")
    r["pairs"].to_csv(out / "compare_pairs.csv", index=False, encoding="utf-8-sig")
    r["buses"].to_csv(out / "compare_buses.csv", index=False, encoding="utf-8-sig", float_format="%.5f")
    r["hours"].to_csv(out / "compare_hours.csv", index=False, encoding="utf-8-sig", float_format="%.6f")
    for old in ("compare_units.csv", "compare_gap.json"):  # outputs of the earlier two-run version
        (out / old).unlink(missing_ok=True)
    _style()
    fig_dv(r, out / "fig_dv.png")
    fig_violation_hours(r, out / "fig_violation_hours.png")
    fig_hourly(r, out / "fig_hourly.png")
    fig_runtime(r, out / "fig_runtime.png")
    (out / "compare.md").write_text(markdown(r), encoding="utf-8")
    return {"hours_compared": len(r["idx"]), "pairs": r["pairs"].to_dict(orient="records")}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="compare baseline runs of different load-flow engines")
    ap.add_argument("--runs", nargs="+", help="run folders; the first is the reference")
    ap.add_argument("--a", help="(two runs) first run folder")
    ap.add_argument("--b", help="(two runs) second run folder")
    ap.add_argument("--config", help="TOML with the shared BaselineConfig (criterion, data)")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    runs = args.runs or [x for x in (args.a, args.b) if x]
    if len(runs) < 2:
        ap.error("give at least two runs (--runs A B [C ...])")
    cfg = BaselineConfig.from_toml(args.config) if args.config else BaselineConfig()
    print(json.dumps(write_compare(cfg, runs, args.out), indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
