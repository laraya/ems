"""Voltage-violation tables and figures for a baseline run.

Reads ``bus_voltage.csv.gz`` / ``hourly_summary.csv`` written by
``ems.baseline.runner`` and writes, into ``<out>/report/``:

* ``violation_buses.csv``     one row per bus that leaves the criterion at least once
* ``violation_intervals.csv`` contiguous violation intervals per bus
* ``violation_periods.csv``   contiguous intervals with at least one violating bus
* ``violation_monthly.csv``   violating hours per bus and month
* ``violation_month_hour.csv`` hours with a violation per month and hour of day
* ``report.md``               the tables above (Korean), with the figures
* ``excluded_hours.csv``      hours left out (sum of Pmin above the net load)
* ``fig_*.png``               figures
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from ems.vsc.dataset import KPGDataset

from .config import BaselineConfig
from .network import criterion_limits

# chart tokens (dataviz reference palette, light mode)
INK, INK2, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"
KV_COLOR = {154: "#257de0", 345: "#f47230", 765: "#00b894"}  # categorical slots 1-3
CRITICAL = "#dc3c3d"
BLUE_RAMP = ["#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"]
ZERO = "#f2f2f2"
KFONT = "WenQuanYi Zen Hei"


# ---------------------------------------------------------------------------
# analysis
# ---------------------------------------------------------------------------
def load(cfg: BaselineConfig, out: Path) -> dict:
    ds = KPGDataset(cfg.year_root, cfg.year)
    v = pd.read_csv(out / "bus_voltage.csv.gz", parse_dates=["timestamp"]).set_index("timestamp")
    v.columns = v.columns.astype(int)
    summ = pd.read_csv(out / "hourly_summary.csv", parse_dates=["timestamp"]).set_index("timestamp")
    vmin, vmax = criterion_limits(ds, cfg)
    vmin = pd.Series(vmin, index=ds.bus_ids)
    vmax = pd.Series(vmax, index=ds.bus_ids)
    tol = cfg.violation_tol_pu
    over_all = v.gt(vmax + tol, axis=1)
    under_all = v.lt(vmin - tol, axis=1)
    # Hours whose operating point is not physical: the committed units' minimum
    # output exceeds the net load (no curtailment in the data), so the slack
    # pushes units below Pmin. They are excluded from the statistics and listed
    # separately.
    invalid = (summ["dispatch"] != "ok") & (summ["n_units_p_outside_limits"] > 0)
    invalid |= summ["loadflow"] != "CONVERGED"
    invalid = invalid.reindex(v.index, fill_value=True)
    over = over_all & ~invalid.to_numpy()[:, None]
    under = under_all & ~invalid.to_numpy()[:, None]
    meta = ds.bus_meta.reindex(ds.bus_ids)
    gen_buses = set(ds.case["gen"][:, 0].astype(int))
    hyd_buses = set(ds.bus_ids[(ds.cap_hydro > 0) | (ds.cap_psh > 0)])
    return {"ds": ds, "v": v, "summ": summ, "vmin": vmin, "vmax": vmax, "over": over, "under": under,
            "over_all": over_all, "under_all": under_all, "invalid": invalid,
            "meta": meta, "gen_buses": gen_buses, "hyd_buses": hyd_buses, "cfg": cfg}


def _runs(mask: pd.Series) -> list[tuple[pd.Timestamp, pd.Timestamp, int]]:
    """Contiguous True runs of an hourly boolean series: (start, last hour, length)."""
    m = mask.to_numpy(bool)
    if not m.any():
        return []
    edges = np.diff(np.r_[0, m.astype(int), 0])
    starts, ends = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)
    idx = mask.index
    return [(idx[a], idx[b - 1], int(b - a)) for a, b in zip(starts, ends)]


def _ranges(vals: list[int]) -> str:
    """[1, 2, 3, 5, 7, 8] -> '1–3, 5, 7–8'."""
    out, vals = [], sorted(vals)
    i = 0
    while i < len(vals):
        j = i
        while j + 1 < len(vals) and vals[j + 1] == vals[j] + 1:
            j += 1
        out.append(f"{vals[i]}" if i == j else f"{vals[i]}–{vals[j]}")
        i = j + 1
    return ", ".join(out)


def bus_label(meta: pd.DataFrame, b: int) -> str:
    return f"{meta.at[b, 'name_Korean']}({b})"


def tables(d: dict) -> dict[str, pd.DataFrame]:
    v, over, under, meta = d["v"], d["over"], d["under"], d["meta"]
    vmin, vmax = d["vmin"], d["vmax"]
    viol = over | under
    conv_hours = int((~d["invalid"]).sum())
    buses = [b for b in v.columns if viol[b].any()]

    # ---- per-bus intervals ---------------------------------------------------
    rows = []
    for b in buses:
        for kind, mask in (("over", over[b]), ("under", under[b])):
            for a, z, n in _runs(mask):
                seg = v.loc[a:z, b]
                peak_t = seg.idxmax() if kind == "over" else seg.idxmin()
                rows.append({"bus_id": b, "name_kr": meta.at[b, "name_Korean"], "name_en": meta.at[b, "name_English"],
                             "kv": int(meta.at[b, "base_kv"]), "type": kind, "start": a, "end": z,
                             "duration_h": n, "peak_v_pu": float(seg.loc[peak_t]), "peak_time": peak_t})
    intervals = pd.DataFrame(rows, columns=["bus_id", "name_kr", "name_en", "kv", "type", "start", "end",
                                            "duration_h", "peak_v_pu", "peak_time"])
    intervals = intervals.sort_values(["bus_id", "start"]).reset_index(drop=True)

    # ---- per-bus summary -------------------------------------------------------
    brow = []
    for b in buses:
        vb = v[b]
        exc = np.maximum(vb - vmax[b], vmin[b] - vb)
        hrs = viol[b]
        iv = intervals[intervals.bus_id == b]
        months = sorted(set(vb.index[hrs].month))
        brow.append({
            "bus_id": b, "name_kr": meta.at[b, "name_Korean"], "name_en": meta.at[b, "name_English"],
            "kv": int(meta.at[b, "base_kv"]), "area": int(meta.at[b, "area"]),
            "conventional_unit": b in d["gen_buses"], "hydro_psh": b in d["hyd_buses"],
            "over_hours": int(over[b].sum()), "under_hours": int(under[b].sum()),
            "violation_hours": int(hrs.sum()), "share_of_hours_pct": 100 * hrs.sum() / conv_hours,
            "n_intervals": len(iv), "longest_interval_h": int(iv.duration_h.max()),
            "vmax_pu": float(vb.max()), "vmin_pu": float(vb.min()),
            "max_excess_pu": float(exc.max()), "mean_excess_pu": float(exc[hrs].mean()),
            "first": vb.index[hrs][0], "last": vb.index[hrs][-1],
            "peak_time": vb.idxmax() if over[b].sum() >= under[b].sum() else vb.idxmin(),
            "months": _ranges(months),
            "daytime_share_pct": 100 * float(((vb.index[hrs].hour >= 8) & (vb.index[hrs].hour <= 17)).mean()),
        })
    bus_tab = pd.DataFrame(brow).sort_values("violation_hours", ascending=False).reset_index(drop=True)

    # ---- system-level periods (any bus) -------------------------------------
    anyv = viol.any(axis=1)
    prow = []
    for a, z, n in _runs(anyv):
        blk = viol.loc[a:z]
        involved = [b for b in blk.columns if blk[b].any()]
        dev = (v.loc[a:z, involved] - vmax[involved]).where(over.loc[a:z, involved])
        und = (vmin[involved] - v.loc[a:z, involved]).where(under.loc[a:z, involved])
        worst = pd.concat([dev, und]).max()
        wb = int(worst.idxmax())
        prow.append({"start": a, "end": z, "duration_h": n, "n_buses": len(involved),
                     "max_simultaneous": int(blk.sum(axis=1).max()),
                     "buses": ", ".join(bus_label(meta, b) for b in sorted(involved, key=lambda x: -blk[x].sum())),
                     "worst_bus": bus_label(meta, wb),
                     "worst_v_pu": float(v.loc[a:z, wb].max() if over.loc[a:z, wb].any() else v.loc[a:z, wb].min())})
    periods = pd.DataFrame(prow, columns=["start", "end", "duration_h", "n_buses", "max_simultaneous", "buses",
                                          "worst_bus", "worst_v_pu"])

    # ---- monthly / hour-of-day -------------------------------------------------
    monthly = viol[buses].groupby(viol.index.month).sum().T
    monthly.columns = [f"m{m:02d}" for m in monthly.columns]
    monthly = monthly.reindex(columns=[f"m{m:02d}" for m in range(1, 13)], fill_value=0)
    monthly.loc["any_bus"] = anyv.groupby(anyv.index.month).sum().reindex(range(1, 13), fill_value=0).to_numpy()
    monthly["total"] = monthly.sum(axis=1)
    monthly.index.name = "bus_id"
    def month_hour(mask: pd.Series) -> pd.DataFrame:
        mh = mask.groupby([mask.index.month, mask.index.hour]).sum().unstack(fill_value=0)
        mh = mh.reindex(index=range(1, 13), columns=range(24), fill_value=0)
        mh.index.name, mh.columns.name = "month", "hour_of_day"
        return mh

    kv = meta["base_kv"].astype(int)
    mh_kv = {int(k): month_hour(viol[[b for b in buses if kv[b] == k]].any(axis=1))
             for k in sorted({int(kv[b]) for b in buses})}
    inv = d["invalid"]
    inv_tab = pd.DataFrame({
        "timestamp": inv.index[inv],
        "dispatch": d["summ"].loc[inv[inv].index, "dispatch"].to_numpy(),
        "slack_mw": d["summ"].loc[inv[inv].index, "slack_mw"].to_numpy(),
        "n_units_below_pmin": d["summ"].loc[inv[inv].index, "n_units_p_outside_limits"].to_numpy(),
        "n_bus_outside_limits": (d["over_all"] | d["under_all"]).loc[inv].sum(axis=1).to_numpy(),
        "vmax_pu": v.loc[inv].max(axis=1).to_numpy(),
    })
    return {"buses": bus_tab, "intervals": intervals, "periods": periods, "monthly": monthly,
            "month_hour": month_hour(anyv), "month_hour_kv": mh_kv, "conv_hours": conv_hours, "any": anyv,
            "invalid": inv_tab}


# ---------------------------------------------------------------------------
# figures
# ---------------------------------------------------------------------------
def _style():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({
        "font.family": [KFONT, "DejaVu Sans"], "axes.unicode_minus": False,
        "font.size": 9, "axes.titlesize": 10.5, "axes.titleweight": "bold", "axes.titlelocation": "left",
        "text.color": INK, "axes.labelcolor": INK2, "xtick.color": INK2, "ytick.color": INK2,
        "axes.edgecolor": AXIS, "axes.linewidth": 0.8, "grid.color": GRID, "grid.linewidth": 0.8,
        "grid.linestyle": "-", "axes.spines.top": False, "axes.spines.right": False,
        "figure.facecolor": "white", "axes.facecolor": "white", "savefig.facecolor": "white",
        "legend.frameon": False, "legend.fontsize": 8.5,
    })
    return plt


def _seq_cmap(vmax: int):
    from matplotlib.colors import BoundaryNorm, LinearSegmentedColormap, ListedColormap

    ramp = LinearSegmentedColormap.from_list("blue", BLUE_RAMP)
    colors = [ZERO] + [ramp(i / max(vmax - 1, 1)) for i in range(vmax)]
    return ListedColormap(colors), BoundaryNorm(np.arange(-0.5, vmax + 1.5), len(colors))


def fig_bus_hours(t: dict, d: dict, path: Path) -> None:
    plt = _style()
    bt = t["buses"]
    n = len(bt)
    fig, ax = plt.subplots(figsize=(7.2, 0.32 * n + 1.3))
    y = np.arange(n)[::-1]
    colors = [KV_COLOR[k] for k in bt.kv]
    ax.barh(y, bt.violation_hours, height=0.62, color=colors, edgecolor="white", linewidth=1)
    for yi, h in zip(y, bt.violation_hours):
        ax.text(h + bt.violation_hours.max() * 0.01, yi, f"{h:,}", va="center", fontsize=8, color=INK)
    ax.set_yticks(y, [f"{r.name_kr}({r.bus_id}) {r.kv}kV" for r in bt.itertuples()])
    ax.tick_params(axis="y", length=0)
    ax.set_xlabel(f"0.95–1.05 pu 밖에 있던 시간 (h, 통계 대상 {t['conv_hours']:,} h 중)")
    ax.grid(axis="x")
    ax.set_axisbelow(True)
    ax.set_xlim(0, bt.violation_hours.max() * 1.12)
    from matplotlib.patches import Patch

    kvs = sorted(set(bt.kv))
    ax.legend(handles=[Patch(color=KV_COLOR[k], label=f"{k} kV") for k in kvs], loc="lower right")
    ax.set_title("모선별 전압한계 위반 시간 — KPG 193 2025 baseline (pandapower)")
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def fig_bus_day_heatmap(t: dict, d: dict, path: Path) -> None:
    plt = _style()
    viol = d["over"] | d["under"]
    bt = t["buses"]
    order = list(bt.bus_id)
    daily = viol[order].groupby(viol.index.normalize()).sum().T  # bus x day
    cmap, norm = _seq_cmap(24)
    fig, ax = plt.subplots(figsize=(10, 0.3 * len(order) + 1.6))
    im = ax.imshow(daily.to_numpy(), aspect="auto", cmap=cmap, norm=norm, interpolation="nearest")
    ax.set_yticks(range(len(order)), [f"{bus_label(d['meta'], b)} {int(d['meta'].at[b, 'base_kv'])}kV"
                                      for b in order])
    days = daily.columns
    starts = [i for i, x in enumerate(days) if x.day == 1]
    ax.set_xticks(starts, [f"{days[i].month}월" for i in starts])
    ax.tick_params(length=0)
    for s in ax.spines.values():
        s.set_visible(False)
    cb = fig.colorbar(im, ax=ax, fraction=0.025, pad=0.01, ticks=[0, 6, 12, 18, 24])
    cb.set_label("하루 중 위반 시간 (h)")
    cb.outline.set_visible(False)
    ax.set_title("모선 × 날짜별 위반 시간 (0.95–1.05 pu 기준)")
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def fig_month_hour(t: dict, d: dict, path: Path) -> None:
    plt = _style()
    panels = t["month_hour_kv"]
    n = len(panels)
    vmax = int(max(max(m.to_numpy().max() for m in panels.values()), 1))
    cmap, norm = _seq_cmap(vmax)
    fig, axes = plt.subplots(n, 1, figsize=(8.8, 3.0 * n + 0.5), squeeze=False)
    bt = t["buses"]
    for ax, (kv, mh) in zip(axes[:, 0], panels.items()):
        im = ax.imshow(mh.to_numpy(), aspect="auto", cmap=cmap, norm=norm, interpolation="nearest")
        ax.set_yticks(range(12), [f"{m}월" for m in range(1, 13)])
        ax.set_xticks(range(24), [f"{h}" for h in range(24)])
        ax.tick_params(length=0)
        for s in ax.spines.values():
            s.set_visible(False)
        names = ", ".join(bt[bt.kv == kv].name_kr.head(4)) + (" 등" if (bt.kv == kv).sum() > 4 else "")
        ax.set_title(f"{kv} kV 모선 ({(bt.kv == kv).sum()}개: {names}) — 위반 {int(mh.to_numpy().sum()):,} h",
                     fontsize=9.5)
    axes[-1, 0].set_xlabel("시각 (시)")
    tick_step = max(1, vmax // 5)
    cb = fig.colorbar(im, ax=axes[:, 0].tolist(), fraction=0.025, pad=0.01, ticks=range(0, vmax + 1, tick_step))
    cb.set_label("해당 월에 위반이 있던 날 수")
    cb.outline.set_visible(False)
    fig.suptitle("월 × 시각별 위반 발생 (전압 등급별, 위반 모선이 1개 이상인 시간)", x=0.01, ha="left",
                 fontsize=10.5, fontweight="bold")
    fig.savefig(path, dpi=200, bbox_inches="tight")
    plt.close(fig)


def fig_voltage_profiles(t: dict, d: dict, path: Path, top: int = 6) -> None:
    import matplotlib.dates as mdates

    plt = _style()
    bt = t["buses"].head(top)
    v = d["v"].loc[~d["invalid"]]
    n = len(bt)
    ncol = 2
    nrow = int(np.ceil(n / ncol))
    fig, axes = plt.subplots(nrow, ncol, figsize=(10, 2.0 * nrow + 0.7), sharex=True, sharey=True, squeeze=False)
    axes = axes.ravel()
    day = v.index.normalize()
    lo = min(v[b].groupby(day).min().min() for b in bt.bus_id)
    hi = max(v[b].max() for b in bt.bus_id)
    for ax, r in zip(axes, bt.itertuples()):
        vb = v[r.bus_id]
        dmax, dmin = vb.groupby(day).max(), vb.groupby(day).min()
        c = KV_COLOR[r.kv]
        ax.fill_between(dmax.index, dmin, dmax, color=c, alpha=0.12, linewidth=0)
        ax.plot(dmax.index, dmax, color=c, linewidth=1.1)
        for lim in (d["vmax"][r.bus_id], d["vmin"][r.bus_id]):
            if lo - 0.01 < lim < hi + 0.01:
                ax.axhline(lim, color=CRITICAL, linewidth=1)
        ax.set_title(f"{r.name_kr}({r.bus_id}) {r.kv} kV · 위반 {r.violation_hours:,} h · 최고 {r.vmax_pu:.4f} pu",
                     fontsize=9.5)
        ax.grid(axis="y")
        ax.set_axisbelow(True)
        ax.xaxis.set_major_locator(mdates.MonthLocator())
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%-m월"))
        ax.set_xlim(v.index[0].normalize(), v.index[-1].normalize())
    for ax in axes[n:]:
        ax.set_visible(False)
    axes[0].set_ylim(np.floor((lo - 0.002) * 200) / 200, np.ceil((hi + 0.002) * 200) / 200)
    fig.supylabel("모선 전압 (pu)", fontsize=9, color=INK2)
    fig.suptitle("위반 시간 상위 모선의 일별 전압 (선 = 일 최고, 음영 = 일 최저~최고, 빨간 선 = 상한 1.05 pu)", x=0.01,
                 ha="left", fontsize=10.5, fontweight="bold")
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def _draw_network(ax, d: dict, bt: pd.DataFrame, hmax: float, labels: list[int], fs: float = 7.5) -> None:
    ds, meta = d["ds"], d["meta"]
    lat, lon = meta["Latitude"], meta["Longitude"]
    for f, tb in ds.case["branch"][:, :2].astype(int):
        ax.plot([lon[f], lon[tb]], [lat[f], lat[tb]], color="#d9d9d9", linewidth=0.5, zorder=1)
    ax.scatter(lon, lat, s=6, color="#b0b0b0", zorder=2, linewidths=0)
    for r in bt.itertuples():
        ax.scatter(lon[r.bus_id], lat[r.bus_id], s=30 + 400 * r.violation_hours / hmax, color=KV_COLOR[r.kv],
                   alpha=0.85, edgecolors="white", linewidths=1.5, zorder=3)
    for r in bt[bt.bus_id.isin(labels)].itertuples():
        ax.annotate(f"{r.name_kr} {r.violation_hours:,}h", (lon[r.bus_id], lat[r.bus_id]), xytext=(7, 5),
                    textcoords="offset points", fontsize=fs, color=INK, zorder=4)
    ax.set_aspect(1 / np.cos(np.deg2rad(36.0)))
    ax.set_xticks([])
    ax.set_yticks([])
    for s in ax.spines.values():
        s.set_visible(False)


def fig_map(t: dict, d: dict, path: Path) -> None:
    from matplotlib.lines import Line2D
    from matplotlib.patches import Rectangle

    plt = _style()
    meta = d["meta"]
    bt = t["buses"]
    hmax = bt.violation_hours.max()
    # zoom on the area (KPG "area") holding most violating buses, if it holds several
    area = bt.area.mode().iloc[0]
    zoom = bt[bt.area == area]
    use_zoom = len(zoom) >= 4
    fig, axes = plt.subplots(1, 2 if use_zoom else 1, figsize=(12 if use_zoom else 6.6, 7.4), squeeze=False,
                             gridspec_kw={"width_ratios": [1, 1.15]} if use_zoom else None)
    ax = axes[0, 0]
    outside = bt[~bt.bus_id.isin(zoom.bus_id)] if use_zoom else bt
    _draw_network(ax, d, bt, hmax, list(outside.bus_id))
    ax.set_title("전압한계 위반 모선 위치 (원 크기 = 위반 시간)")
    if use_zoom:
        la, lo = meta.loc[zoom.bus_id, "Latitude"], meta.loc[zoom.bus_id, "Longitude"]
        x0, x1, y0, y1 = lo.min() - 0.25, lo.max() + 0.45, la.min() - 0.2, la.max() + 0.2
        ax.add_patch(Rectangle((x0, y0), x1 - x0, y1 - y0, fill=False, edgecolor=INK2, linewidth=0.8, zorder=5))
        az = axes[0, 1]
        _draw_network(az, d, bt, hmax, list(zoom.bus_id), fs=8.5)
        az.set_xlim(x0, x1)
        az.set_ylim(y0, y1)
        for s in az.spines.values():
            s.set_visible(True)
            s.set_color(AXIS)
        az.set_title("확대: 전남 서남부")
    kvs = sorted(set(bt.kv))
    handles = [Line2D([], [], marker="o", linestyle="", markersize=7, color=KV_COLOR[k], label=f"{k} kV")
               for k in kvs]
    handles.append(Line2D([], [], marker="o", linestyle="", markersize=3, color="#b0b0b0", label="위반 없음"))
    ax.legend(handles=handles, loc="lower right")
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


# ---------------------------------------------------------------------------
# markdown
# ---------------------------------------------------------------------------
def _fmt_ts(x) -> str:
    return pd.Timestamp(x).strftime("%m-%d %H시")


def _md_table(df: pd.DataFrame) -> str:
    cols = list(df.columns)
    out = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for row in df.itertuples(index=False):
        out.append("| " + " | ".join(str(x) for x in row) + " |")
    return "\n".join(out)


def markdown(t: dict, d: dict, summary: dict) -> str:
    bt, pr, mo, inv = t["buses"], t["periods"], t["monthly"], t["invalid"]
    meta = d["meta"]
    viol = d["over"] | d["under"]
    v_ok = d["v"].loc[~d["invalid"]]
    n_inv = len(inv)
    lines = ["# KPG 193 2025 baseline — 전압한계 위반 (pandapower)", "",
             "기준: 모든 전압(154/345/765 kV) 0.95–1.05 pu, 허용오차 "
             f"{d['cfg'].violation_tol_pu:g} pu. 통계 대상 {t['conv_hours']:,} h "
             f"(전체 {len(d['v']):,} h 중 발전기 최소출력 합 > 순부하인 {n_inv} h 제외, 맨 아래 표).", "",
             "## 요약", "",
             _md_table(pd.DataFrame([
                 ("위반 모선이 있는 시간", f"{int(t['any'].sum()):,} h ({100 * t['any'].sum() / t['conv_hours']:.1f} %)"),
                 ("과전압 / 저전압 시간", f"{int(d['over'].any(axis=1).sum()):,} h / "
                                      f"{int(d['under'].any(axis=1).sum()):,} h"),
                 ("위반 모선 수", f"{len(bt)}개 (154 kV {int((bt.kv == 154).sum())} · 345 kV "
                                 f"{int((bt.kv == 345).sum())} · 765 kV {int((bt.kv == 765).sum())})"),
                 ("모선·시간 합", f"{int(viol.to_numpy().sum()):,}"),
                 ("최저 / 최고 모선전압", f"{np.nanmin(v_ok.to_numpy()):.4f} / {np.nanmax(v_ok.to_numpy()):.4f} pu"),
                 ("위반 구간 (위반 모선 1개 이상, 연속)",
                  f"{len(pr):,}개, 최장 {int(pr.duration_h.max()) if len(pr) else 0} h"),
             ], columns=["항목", "값"])), "",
             "## 모선별 위반", "", "![모선별 위반 시간](fig_bus_hours.png)", ""]
    tab = pd.DataFrame({
        "모선": [f"{r.name_kr}({r.bus_id})" for r in bt.itertuples()],
        "kV": bt.kv,
        "발전기": ["화력 등" if g else ("수력" if h else "–") for g, h in zip(bt.conventional_unit, bt.hydro_psh)],
        "위반 h": bt.violation_hours.map("{:,}".format),
        "비율 %": bt.share_of_hours_pct.map("{:.1f}".format),
        "주간(8–17시) %": bt.daytime_share_pct.map("{:.0f}".format),
        "구간 수": bt.n_intervals, "최장 구간 h": bt.longest_interval_h,
        "최고 pu": bt.vmax_pu.map("{:.4f}".format),
        "평균 초과 pu": bt.mean_excess_pu.map("{:.4f}".format),
        "최초": bt["first"].map(_fmt_ts), "최종": bt["last"].map(_fmt_ts), "발생 월": bt.months,
    })
    lines += ["저전압(0.95 pu 미만)은 없어 위반 시간은 모두 과전압이다." if not d["under"].to_numpy().any() else "", "",
              _md_table(tab), "", "![위반 모선 위치](fig_map.png)", "",
              "## 발생 구간", "", "![모선 × 날짜](fig_bus_day_heatmap.png)", "",
              "![월 × 시각](fig_month_hour.png)", ""]
    if len(pr):
        dur = pd.cut(pr.duration_h, [0, 1, 3, 6, 12, 24, 10_000], labels=["1 h", "2–3 h", "4–6 h", "7–12 h",
                                                                           "13–24 h", "24 h 초과"])
        cnt = dur.value_counts().reindex(dur.cat.categories, fill_value=0)
        lines += ["위반 구간 길이 분포 (위반 모선 1개 이상인 연속 시간):", "",
                  _md_table(pd.DataFrame({"길이": cnt.index.astype(str), "구간 수": cnt.to_numpy()})), "",
                  "### 모선별 긴 위반 구간 20개", ""]
        top = pr.sort_values(["duration_h", "worst_v_pu"], ascending=[False, False]).head(20)
        iv = t["intervals"].sort_values(["duration_h", "peak_v_pu"], ascending=[False, False]).head(20)
        lines += [_md_table(pd.DataFrame({
            "모선": [f"{r.name_kr}({r.bus_id})" for r in iv.itertuples()], "kV": iv.kv,
            "시작": iv.start.map(lambda x: pd.Timestamp(x).strftime("%Y-%m-%d %H:00")),
            "끝": iv.end.map(lambda x: pd.Timestamp(x).strftime("%Y-%m-%d %H:00")),
            "길이 h": iv.duration_h, "최고 pu": iv.peak_v_pu.map("{:.4f}".format),
            "최고 시각": iv.peak_time.map(lambda x: pd.Timestamp(x).strftime("%m-%d %H시")),
        })), "", "### 위반 모선이 1개 이상인 연속 구간 — 긴 순서 20개", "",
                  "여러 모선의 위반을 합친 구간이라 밤(평택)과 낮(전남 154 kV)의 위반이 이어지면 길게 잡힌다.", "",
                  _md_table(pd.DataFrame({
            "시작": top.start.map(lambda x: pd.Timestamp(x).strftime("%Y-%m-%d %H:00")),
            "끝": top.end.map(lambda x: pd.Timestamp(x).strftime("%Y-%m-%d %H:00")),
            "길이 h": top.duration_h, "동시 최대 모선": top.max_simultaneous,
            "관련 모선": top.buses, "최악 모선": top.worst_bus, "최악 전압 pu": top.worst_v_pu.map("{:.4f}".format),
        })), ""]
    lines += ["## 월별 위반 시간", ""]
    mt = mo.reindex(list(bt.bus_id) + ["any_bus"])
    mt.index = [("위반 모선 있는 시간" if b == "any_bus" else bus_label(meta, int(b))) for b in mt.index]
    mt.columns = [c.replace("m0", "").replace("m", "") + ("월" if c != "total" else "") for c in mt.columns]
    mt = mt.rename(columns={"total": "합계"})
    lines += [_md_table(mt.reset_index().rename(columns={"index": "모선"})), "",
              "## 일별 전압", "", "![일별 전압](fig_voltage_profiles.png)", ""]
    if n_inv:
        lines += ["## 통계에서 제외한 시간 (발전기 최소출력 합 > 순부하)", "",
                  "데이터에 출력제한이 없어 기동 발전기 최소출력 합이 순부하를 넘는 시간이다. 조류계산은 수렴하지만 "
                  "슬랙이 발전기를 최소출력 아래로 밀어 물리적으로 성립하지 않으므로 위반 통계에서 뺐다.", "",
                  _md_table(pd.DataFrame({
                      "시각": inv.timestamp.map(lambda x: pd.Timestamp(x).strftime("%Y-%m-%d %H:00")),
                      "슬랙 MW": inv.slack_mw.map("{:,.0f}".format),
                      "Pmin 미만 발전기": inv.n_units_below_pmin,
                      "위반 모선 수": inv.n_bus_outside_limits,
                      "최고 pu": inv.vmax_pu.map("{:.4f}".format)})), ""]
    lines += ["전체 목록: `violation_buses.csv`, `violation_intervals.csv`(모선별 연속 구간), "
              "`violation_periods.csv`(위반 모선 1개 이상인 연속 구간), `violation_monthly.csv`, "
              "`violation_month_hour.csv`, `excluded_hours.csv`.", ""]
    return "\n".join(lines)


def write_report(cfg: BaselineConfig, out_dir: str | Path) -> dict:
    out = Path(out_dir)
    rep = out / "report"
    rep.mkdir(parents=True, exist_ok=True)
    d = load(cfg, out)
    t = tables(d)
    summary = json.loads((out / "summary.json").read_text())
    t["buses"].to_csv(rep / "violation_buses.csv", index=False, float_format="%.5f", encoding="utf-8-sig")
    t["intervals"].to_csv(rep / "violation_intervals.csv", index=False, float_format="%.5f", encoding="utf-8-sig")
    t["periods"].to_csv(rep / "violation_periods.csv", index=False, float_format="%.5f", encoding="utf-8-sig")
    t["monthly"].to_csv(rep / "violation_monthly.csv", encoding="utf-8-sig")
    t["month_hour"].to_csv(rep / "violation_month_hour.csv", encoding="utf-8-sig")
    t["invalid"].to_csv(rep / "excluded_hours.csv", index=False, float_format="%.5f", encoding="utf-8-sig")
    if len(t["buses"]):
        fig_bus_hours(t, d, rep / "fig_bus_hours.png")
        fig_bus_day_heatmap(t, d, rep / "fig_bus_day_heatmap.png")
        fig_month_hour(t, d, rep / "fig_month_hour.png")
        fig_voltage_profiles(t, d, rep / "fig_voltage_profiles.png")
        fig_map(t, d, rep / "fig_map.png")
    (rep / "report.md").write_text(markdown(t, d, summary), encoding="utf-8")
    return {"buses": len(t["buses"]), "intervals": len(t["intervals"]), "periods": len(t["periods"])}


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="voltage-violation report of a baseline run")
    ap.add_argument("--config")
    ap.add_argument("--out", default="results/baseline_2025")
    a = ap.parse_args()
    c = BaselineConfig.from_toml(a.config) if a.config else BaselineConfig()
    print(write_report(c, a.out))
