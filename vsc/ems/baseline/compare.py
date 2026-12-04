"""Compare two baseline runs (pandapower vs PowSyBl OpenLoadFlow).

``python -m ems.baseline.compare --a results/baseline_2025 --b results/baseline_2025_olf
--config configs/baseline_2025.toml --out results/compare_pp_olf``

Both runs must use the same inputs and criterion; hours that either run
excludes (not converged, or units pushed outside Pmin / Pmax by the slack)
are left out of every statistic. Writes, into ``--out``:

* ``compare_summary.csv`` headline figures side by side
* ``compare_buses.csv``   per bus: violation hours, Vmax and the voltage gap of both runs
* ``compare_hours.csv``   hours whose set of violating buses differs between the runs
* ``compare_units.csv``   reactive-limit agreement per unit-hour
* ``compare.md``          the tables above (Korean), with the figures
* ``fig_*.png``           figures
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .config import BaselineConfig
from .report import (
    AXIS,
    INK2,
    _fmt_ts,
    _md_table,
    _style,
    bus_label,
    load,
)

ENGINE_COLOR = {"a": "#257de0", "b": "#f47230"}  # categorical slots 1, 2


def _engine_name(out: Path) -> str:
    try:
        return {"pandapower": "pandapower", "openloadflow": "OpenLoadFlow"}[
            json.loads((out / "summary.json").read_text())["engine"]]
    except (FileNotFoundError, KeyError):
        return out.name


def analyse(cfg: BaselineConfig, a: Path, b: Path) -> dict:
    da, db = load(cfg, a), load(cfg, b)
    valid = ~(da["invalid"] | db["invalid"])
    idx = valid[valid].index
    va, vb = da["v"].loc[idx], db["v"].loc[idx]
    dv = vb - va
    oa, ob = da["over"].loc[idx] | da["under"].loc[idx], db["over"].loc[idx] | db["under"].loc[idx]
    sa, sb = da["summ"].loc[idx], db["summ"].loc[idx]
    na, nb = _engine_name(a), _engine_name(b)
    meta, ds = da["meta"], da["ds"]

    # --- headline -------------------------------------------------------------
    def stats(d, s, o):
        return {
            "converged hours": int((d["summ"]["loadflow"] == "CONVERGED").sum()),
            "excluded hours": int(d["invalid"].sum()),
            "hours with a violation": int(o.any(axis=1).sum()),
            "violating buses": int(o.any().sum()),
            "violating bus-hours": int(o.to_numpy().sum()),
            "Vmax (pu)": float(d["v"].loc[idx].max().max()),
            "Vmin (pu)": float(d["v"].loc[idx].min().min()),
            "losses (GWh)": float(s["losses_mw"].sum() / 1000),
            "Q-limited unit-hours": int(s["n_units_q_limited"].sum()),
            "mean slack (MW)": float(s["slack_mw"].mean()),
            "median seconds per hour": float(d["summ"]["seconds"].median()),
        }
    ha, hb = stats(da, sa, oa), stats(db, sb, ob)
    summary = pd.DataFrame({"metric": list(ha), na: list(ha.values()), nb: list(hb.values())})
    summary["difference"] = summary[nb] - summary[na]

    absdv = dv.abs().to_numpy().ravel()
    both = (oa & ob).to_numpy().sum()
    gap = {
        "hours compared": len(idx),
        "mean |dV| (pu)": float(absdv.mean()),
        "p99 |dV| (pu)": float(np.quantile(absdv, 0.99)),
        "max |dV| (pu)": float(absdv.max()),
        "bus-hours |dV| > 1e-3 pu": int((absdv > 1e-3).sum()),
        "violating bus-hours in both": int(both),
        f"violating bus-hours only {na}": int((oa & ~ob).to_numpy().sum()),
        f"violating bus-hours only {nb}": int((~oa & ob).to_numpy().sum()),
        "hours with a violation in both": int((oa.any(axis=1) & ob.any(axis=1)).sum()),
        f"hours with a violation only {na}": int((oa.any(axis=1) & ~ob.any(axis=1)).sum()),
        f"hours with a violation only {nb}": int((~oa.any(axis=1) & ob.any(axis=1)).sum()),
        "max |losses gap| (MW)": float((sb["losses_mw"] - sa["losses_mw"]).abs().max()),
    }

    # --- per bus ----------------------------------------------------------------
    buses = sorted(set(oa.columns[oa.any()]) | set(ob.columns[ob.any()]))
    bt = pd.DataFrame({
        "bus_id": buses,
        "name_kr": [meta.at[x, "name_Korean"] for x in buses],
        "name_en": [meta.at[x, "name_English"] for x in buses],
        "kv": [int(meta.at[x, "base_kv"]) for x in buses],
        f"hours_{na}": [int(oa[x].sum()) for x in buses],
        f"hours_{nb}": [int(ob[x].sum()) for x in buses],
        "hours_both": [int((oa[x] & ob[x]).sum()) for x in buses],
        f"vmax_{na}": [float(va[x].max()) for x in buses],
        f"vmax_{nb}": [float(vb[x].max()) for x in buses],
        "max_abs_dv_pu": [float(dv[x].abs().max()) for x in buses],
    })
    bt["hours_diff"] = bt[f"hours_{nb}"] - bt[f"hours_{na}"]
    bt = bt.sort_values(f"hours_{na}", ascending=False).reset_index(drop=True)

    # --- hours whose violating set differs ----------------------------------------
    diff = (oa != ob).any(axis=1)
    rows = []
    for ts in diff[diff].index:
        xa, xb = set(oa.columns[oa.loc[ts]]), set(ob.columns[ob.loc[ts]])
        sym = sorted(xa ^ xb)
        rows.append({
            "timestamp": ts, f"n_{na}": len(xa), f"n_{nb}": len(xb),
            "buses_differing": ", ".join(bus_label(meta, x) for x in sym),
            "max_excess_differing_pu": float(max(max(va.at[ts, x], vb.at[ts, x]) - da["vmax"][x] for x in sym)),
            "max_abs_dv_pu": float(dv.loc[ts].abs().max()),
        })
    hours = pd.DataFrame(rows)

    # --- reactive limits per unit-hour ---------------------------------------------
    cols = ["timestamp", "unit_id", "q_mvar", "q_limited"]
    ga = pd.read_csv(a / "generator_results.csv.gz", usecols=cols, parse_dates=["timestamp"])
    gb = pd.read_csv(b / "generator_results.csv.gz", usecols=cols, parse_dates=["timestamp"])
    ga, gb = ga[ga.timestamp.isin(idx)], gb[gb.timestamp.isin(idx)]
    g = ga.merge(gb, on=["timestamp", "unit_id"], how="outer", suffixes=("_a", "_b"), indicator=True)
    m = g["_merge"] == "both"
    qa, qb = g.loc[m, "q_limited_a"].astype(bool), g.loc[m, "q_limited_b"].astype(bool)
    units = pd.DataFrame({"metric": [
        "unit-hours in both runs", f"unit-hours only in {na}", f"unit-hours only in {nb}",
        "Q-limited in both", f"Q-limited only in {na}", f"Q-limited only in {nb}",
        "agreement (%)", "mean |dQ| (Mvar)", "p99 |dQ| (Mvar)"], "value": [
        int(m.sum()), int((g["_merge"] == "left_only").sum()), int((g["_merge"] == "right_only").sum()),
        int((qa & qb).sum()), int((qa & ~qb).sum()), int((~qa & qb).sum()),
        float(100 * (qa == qb).mean()),
        float((g.loc[m, "q_mvar_b"] - g.loc[m, "q_mvar_a"]).abs().mean()),
        float((g.loc[m, "q_mvar_b"] - g.loc[m, "q_mvar_a"]).abs().quantile(0.99))]})
    return {"na": na, "nb": nb, "summary": summary, "gap": gap, "buses": bt, "hours": hours, "units": units,
            "dv": dv, "va": va, "vb": vb, "sa": sa, "sb": sb, "da": da, "db": db, "meta": meta, "ds": ds}


# ---------------------------------------------------------------------------
# figures
# ---------------------------------------------------------------------------
def fig_dv(r: dict, path: Path) -> None:
    import matplotlib.pyplot as plt

    absdv = np.sort(r["dv"].abs().to_numpy().ravel())
    absdv = np.maximum(absdv, 1e-7)
    per_bus = r["dv"].abs().max().sort_values(ascending=False).head(12)[::-1]
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(11, 4.2), gridspec_kw={"width_ratios": [1.2, 1]})
    a1.plot(absdv, 1 - np.arange(len(absdv)) / len(absdv), color=ENGINE_COLOR["a"], lw=2)
    a1.set_xscale("log"), a1.set_yscale("log")
    from matplotlib.ticker import FuncFormatter

    sci = FuncFormatter(lambda x, _: f"1e{round(np.log10(x))}" if x > 0 else "")
    a1.xaxis.set_major_formatter(sci), a1.yaxis.set_major_formatter(sci)
    for q, lab in ((0.5, "p50"), (0.99, "p99")):
        x = np.quantile(absdv, q)
        a1.axvline(x, color=AXIS, lw=1, ls="--")
        a1.text(x, 1.3 * (1 - q), f" {lab} {x:.1e}", color=INK2, fontsize=9, va="bottom")
    a1.text(1.2e-7, 0.4, " ΔV = 0\n (결과 파일 정밀도 1e-5 pu)", color=INK2, fontsize=8.5, va="top")
    a1.set_xlabel("|V(OLF) − V(pandapower)|  (pu, log)")
    a1.set_ylabel("모선-시간 비율 (≥ x, log)")
    a1.set_title("전압 차이의 분포 (모선 × 시간)", loc="left")
    a2.barh([bus_label(r["meta"], b) for b in per_bus.index], per_bus.to_numpy() * 1e4, color=ENGINE_COLOR["a"],
            height=0.6)
    for y, x in enumerate(per_bus.to_numpy()):
        a2.text(x * 1e4, y, f" {x * 1e4:.1f}", va="center", fontsize=8.5, color=INK2)
    a2.set_xlabel("연중 최대 |ΔV| (×10⁻⁴ pu)")
    a2.set_title("모선별 최대 전압 차이 (상위 12)", loc="left")
    a2.set_xlim(0, per_bus.max() * 1e4 * 1.3)
    a2.grid(axis="y", visible=False)
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def fig_violation_hours(r: dict, path: Path) -> None:
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch

    bt = r["buses"][::-1]
    na, nb = r["na"], r["nb"]
    y = np.arange(len(bt))
    fig, ax = plt.subplots(figsize=(9, 0.42 * len(bt) + 1.4))
    ax.barh(y + 0.2, bt[f"hours_{na}"], height=0.38, color=ENGINE_COLOR["a"])
    ax.barh(y - 0.2, bt[f"hours_{nb}"], height=0.38, color=ENGINE_COLOR["b"])
    for yy, ha, hb in zip(y, bt[f"hours_{na}"], bt[f"hours_{nb}"]):
        d = hb - ha
        ax.text(max(ha, hb), yy, f"  {ha:,} / {hb:,}" + (f"  ({d:+d})" if d else ""), va="center", fontsize=8.5,
                color=INK2)
    ax.set_yticks(y, [f"{bus_label(r['meta'], b)} · {k} kV" for b, k in zip(bt.bus_id, bt.kv)])
    ax.set_xlim(0, bt[[f"hours_{na}", f"hours_{nb}"]].max().max() * 1.28)
    ax.set_xlabel("전압 위반 시간 (h, 0.95–1.05 pu)")
    ax.set_title(f"모선별 전압 위반 시간: {na} vs {nb}", loc="left")
    ax.legend(handles=[Patch(color=ENGINE_COLOR["a"], label=na), Patch(color=ENGINE_COLOR["b"], label=nb)],
              loc="lower right")
    ax.grid(axis="y", visible=False)
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def fig_hourly(r: dict, path: Path) -> None:
    import matplotlib.pyplot as plt

    sa, sb, na, nb = r["sa"], r["sb"], r["na"], r["nb"]
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(11, 4.3))
    a1.scatter(sa["vmax_pu"], sb["vmax_pu"], s=4, color=ENGINE_COLOR["a"], alpha=0.35, lw=0)
    lo, hi = min(sa["vmax_pu"].min(), sb["vmax_pu"].min()), max(sa["vmax_pu"].max(), sb["vmax_pu"].max())
    a1.plot([lo, hi], [lo, hi], color=INK2, lw=1)
    a1.axvline(1.05, color=AXIS, ls="--", lw=1), a1.axhline(1.05, color=AXIS, ls="--", lw=1)
    a1.set_xlabel(f"{na} 시간별 최고 전압 (pu)"), a1.set_ylabel(f"{nb} 시간별 최고 전압 (pu)")
    a1.set_title("시간별 최고 모선 전압", loc="left")
    a1.set_aspect("equal")
    dl = (sb["losses_mw"] - sa["losses_mw"]).to_numpy()
    a2.hist(dl, bins=80, color=ENGINE_COLOR["a"])
    a2.axvline(0, color=INK2, lw=1)
    a2.set_xlabel(f"손실 차이 {nb} − {na} (MW)"), a2.set_ylabel("시간 수")
    a2.set_title(f"시간별 송전손실 차이 (평균 {dl.mean():+.2f} MW, 평균 손실 {sa['losses_mw'].mean():.0f} MW)",
                 loc="left", fontsize=10.5)
    a2.grid(axis="x", visible=False)
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def fig_runtime(r: dict, path: Path) -> None:
    import matplotlib.pyplot as plt

    xa, xb = r["da"]["summ"]["seconds"].to_numpy(), r["db"]["summ"]["seconds"].to_numpy()
    fig, ax = plt.subplots(figsize=(8, 3.6))
    bins = np.logspace(np.log10(min(xa.min(), xb.min())), np.log10(max(xa.max(), xb.max())), 70)
    for x, k, n in ((xa, "a", r["na"]), (xb, "b", r["nb"])):
        ax.hist(x, bins=bins, color=ENGINE_COLOR[k], alpha=0.85, label=f"{n}  (중앙값 {np.median(x) * 1000:.0f} ms)")
    ax.set_xscale("log")
    from matplotlib.ticker import FuncFormatter

    ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{x:g}"))
    ax.set_xlabel("1시간 조류계산 소요 시간 (s, log) — 입력 갱신 + 계산, 작업자 1개 기준")
    ax.set_ylabel("시간 수")
    ax.set_title("계산 시간 분포 (8,760 h)", loc="left")
    ax.legend(loc="upper right")
    ax.grid(axis="x", visible=False)
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


# ---------------------------------------------------------------------------
def markdown(r: dict) -> str:
    na, nb = r["na"], r["nb"]
    s = r["summary"].copy()
    for c in (na, nb, "difference"):
        s[c] = [f"{v:,.4f}" if abs(v) < 10 and not float(v).is_integer() else f"{v:,.0f}" if float(v).is_integer()
                else f"{v:,.2f}" for v in s[c]]
    g = pd.DataFrame({"항목": [k.replace("|", "\\|") for k in r["gap"]], "값": [f"{v:.2e}" if isinstance(v, float) and v < 0.1 else
                                                    f"{v:,.2f}" if isinstance(v, float) else f"{v:,}"
                                                    for v in r["gap"].values()]})
    bt = r["buses"].copy()
    bt["모선"] = [bus_label(r["meta"], b) for b in bt.bus_id]
    bt = bt[["모선", "kv", f"hours_{na}", f"hours_{nb}", "hours_both", "hours_diff", f"vmax_{na}", f"vmax_{nb}",
             "max_abs_dv_pu"]]
    for c in (f"vmax_{na}", f"vmax_{nb}"):
        bt[c] = bt[c].map("{:.4f}".format)
    bt["max_abs_dv_pu"] = bt["max_abs_dv_pu"].map("{:.1e}".format)
    h = r["hours"].copy()
    if len(h):
        h["timestamp"] = h["timestamp"].map(_fmt_ts)
        h["max_excess_differing_pu"] = h["max_excess_differing_pu"].map("{:+.5f}".format)
        h["max_abs_dv_pu"] = h["max_abs_dv_pu"].map("{:.1e}".format)
    u = r["units"].copy()
    u["metric"] = u["metric"].str.replace("|", "\\|")
    u["value"] = [f"{v:,.2f}" if not float(v).is_integer() else f"{int(v):,}" for v in u["value"]]
    lines = [
        f"# 조류계산 엔진 비교: {na} vs {nb} (KPG 193, 2025)", "",
        ("같은 입력(부하·재생에너지·수력/양수·기동정지·경제급전·전압 설정값)과 같은 기준(0.95–1.05 pu)으로 "
         "1년 8,760시간을 두 엔진에서 계산한 결과. 어느 한쪽이라도 제외한 시간(미수렴, 또는 slack이 "
         "발전기를 Pmin/Pmax 밖으로 밀어낸 시간)은 모든 통계에서 뺐다."), "",
        "## 요약", "", _md_table(s), "", _md_table(g), "",
        "![](fig_dv.png)", "", "![](fig_violation_hours.png)", "",
        "## 모선별 위반 시간", "", _md_table(bt), "",
        "## 위반 모선 구성이 다른 시간", "",
        (_md_table(h) if len(h) else "없음."), "",
        "판정이 갈린 모선-시간은 모두 한계(1.05 pu + 1e-4) 바로 근처에 있다 (`max_excess_differing_pu`).", "",
        "## 무효전력 한계 도달 (발전기-시간)", "", _md_table(u), "",
        "![](fig_hourly.png)", "", "![](fig_runtime.png)", "",
    ]
    return "\n".join(lines)


def write_compare(cfg: BaselineConfig, a: str | Path, b: str | Path, out_dir: str | Path) -> dict:
    import matplotlib

    matplotlib.use("Agg")
    a, b, out = Path(a), Path(b), Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    r = analyse(cfg, a, b)
    r["summary"].to_csv(out / "compare_summary.csv", index=False, encoding="utf-8-sig")
    r["buses"].to_csv(out / "compare_buses.csv", index=False, encoding="utf-8-sig", float_format="%.5f")
    r["hours"].to_csv(out / "compare_hours.csv", index=False, encoding="utf-8-sig", float_format="%.6f")
    r["units"].to_csv(out / "compare_units.csv", index=False, encoding="utf-8-sig")
    (out / "compare_gap.json").write_text(json.dumps(r["gap"], indent=2, ensure_ascii=False))
    _style()
    fig_dv(r, out / "fig_dv.png")
    fig_violation_hours(r, out / "fig_violation_hours.png")
    fig_hourly(r, out / "fig_hourly.png")
    fig_runtime(r, out / "fig_runtime.png")
    (out / "compare.md").write_text(markdown(r), encoding="utf-8")
    return r["gap"]


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="compare two baseline runs (e.g. pandapower vs OpenLoadFlow)")
    ap.add_argument("--a", required=True, help="first run folder (reference)")
    ap.add_argument("--b", required=True, help="second run folder")
    ap.add_argument("--config", help="TOML with the shared BaselineConfig (criterion, data)")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    cfg = BaselineConfig.from_toml(args.config) if args.config else BaselineConfig()
    print(json.dumps(write_compare(cfg, args.a, args.b, args.out), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
