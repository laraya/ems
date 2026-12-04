"""Replay, round by round, MATPOWER's reactive-limit enforcement for one hour.

MATPOWER's ``runpf`` with ``pf.enforce_q_lims = 1`` (the "as is" engine of
``configs/native/native_2025_matpower.toml``) works in rounds:

1. solve with every online unit voltage-controlled (PV);
2. find **all** online units with Q > Qmax + ``opf.violation`` or
   Q < Qmin - ``opf.violation`` (5e-6 MVA, ``mp.dme_gen.violated_q_lims``),
   fix each at its limit and make its bus PQ (``mp.task_pf.enforce_q_lims``);
   a converted slack bus hands the slack to the first PV bus;
3. solve again; repeat until no unit violates its limits.

A bus once made PQ never becomes PV again. This module repeats these steps
with one plain Newton-Raphson power flow per round (``kpg_round.m``,
``runpf`` without Q-limit enforcement), so that the voltages and reactive
outputs of every intermediate round can be inspected. The last round is
checked against ``runpf`` itself (``kpg_native_pf.m``), and the same hour is
also solved with the package's corrected MATPOWER engine
(``kpg_baseline_pf.m``: PQ -> PV back-switching, distributed slack).

    python -m ems.baseline.q_rounds --timestamp "2025-06-09 19:00" \
        --out results/q_rounds_20250609_19
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from ems.vsc.dataset import KPGDataset

from .config import BaselineConfig, criterion_limits
from .mpw import (
    BUS_TYPE,
    G_BUS,
    G_QG,
    G_QMAX,
    G_QMIN,
    G_STATUS,
    G_VG,
    REF,
    MatpowerModel,
)
from .shunt_relief import day_hour

PQ, PV = 1, 2
VIOLATION_MVA = 5e-6  # mpoption opf.violation, default


def reproduce(m: MatpowerModel, prof, hour: int) -> np.ndarray | None:
    """Run hours 1 .. hour-1 with warm starts as the baseline runner does and set up ``hour``.

    Returns the start voltages of ``hour`` (solution of the previous hour, None = flat)."""
    warm = False
    for h in range(1, hour):
        m.set_hour(prof, h)
        ok, _ = m.run(warm)
        warm = ok
    return m.V.copy() if warm and m.V is not None else None


def replay(m: MatpowerModel, V0: np.ndarray | None, mode: int = 1, max_rounds: int = 300) -> list[dict]:
    """The rounds of ``pf.enforce_q_lims = mode`` for the hour set in ``m`` (after ``set_hour``).

    mode 1: every violating unit is fixed at its limit after a round; mode 2:
    only the unit with the largest violation (``mp.dme_gen.violated_q_lims``)."""
    mpc = {k: (v.copy() if hasattr(v, "copy") else v) for k, v in m.mpc.items()}
    gen, bus = mpc["gen"], mpc["bus"]
    on = gen[:, G_STATUS] > 0
    gb = gen[:, G_BUS].astype(int) - 1
    bus[:, BUS_TYPE] = PQ
    bus[gb[on], BUS_TYPE] = PV
    bus[gb[m.ref_gen - 1], BUS_TYPE] = REF
    V = np.ones(len(bus), complex) if V0 is None else V0.copy()
    opt = {"tol": m.opt["tol"], "max_it": m.opt["max_it"]}
    rounds = []
    for k in range(1, max_rounds + 1):
        mpc["bus"], mpc["gen"] = bus, gen
        r = m.oc.feval("kpg_round", mpc, V.reshape(-1, 1), opt)
        if not bool(r["success"]):
            rounds.append({"round": k, "success": False})
            break
        V = np.asarray(r["V"]).ravel()
        q = np.asarray(r["Qg"]).ravel()
        gen[on, G_QG] = q[on]  # MATPOWER keeps the solved Q of every unit (fixed Q at PQ buses)
        up = np.flatnonzero(on & (q > gen[:, G_QMAX] + VIOLATION_MVA))
        lo = np.flatnonzero(on & (q < gen[:, G_QMIN] - VIOLATION_MVA))
        if mode == 2 and len(up) + len(lo):  # largest violation only, first one on a tie (Octave max)
            j = int(np.argmax(np.r_[q[up] - gen[up, G_QMAX], gen[lo, G_QMIN] - q[lo]]))
            up, lo = (up[[j]], lo[:0]) if j < len(up) else (up[:0], lo[[j - len(up)]])
        rounds.append({"round": k, "success": True, "V": V.copy(), "Qg": q.copy(),
                       "Pg": np.asarray(r["Pg"]).ravel().copy(), "bus_type": bus[:, BUS_TYPE].copy(),
                       "upper": up, "lower": lo})
        if not len(up) and not len(lo):
            break
        gen[up, G_QG] = gen[up, G_QMAX]
        gen[lo, G_QG] = gen[lo, G_QMIN]
        bus[gb[np.r_[up, lo]], BUS_TYPE] = PQ
        if not (bus[:, BUS_TYPE] == REF).any():  # slack converted: first PV bus becomes the slack
            pv = np.flatnonzero(bus[:, BUS_TYPE] == PV)
            if not len(pv):
                break
            bus[pv[0], BUS_TYPE] = REF
    return rounds


def analyse(ts, native_cfg: BaselineConfig, corrected_cfg: BaselineConfig, watch: list[int] | None) -> dict:
    day, hour = day_hour(ts, native_cfg.year)
    ds = KPGDataset(native_cfg.year_root, native_cfg.year)
    prof = ds.day(day)
    vmin, vmax = criterion_limits(ds, native_cfg)
    tol = native_cfg.violation_tol_pu

    t0 = time.perf_counter()
    nat = MatpowerModel(ds, native_cfg)
    V0 = reproduce(nat, prof, hour)
    nat.set_hour(prof, hour)
    rounds = replay(nat, V0, int(native_cfg.enforce_q_lims))
    ok, init = nat.run(V0 is not None)
    if not ok or not rounds[-1]["success"]:
        raise RuntimeError("native load flow failed")
    v_nat = np.abs(nat.V)
    dv = float(np.abs(np.abs(rounds[-1]["V"]) - v_nat).max())

    cor = MatpowerModel(ds, corrected_cfg)
    reproduce(cor, prof, hour)
    info = cor.set_hour(prof, hour)
    if not cor.run(True)[0]:
        raise RuntimeError("corrected load flow failed")
    res = cor.results(info)
    v_cor = res["vm"]
    secs = time.perf_counter() - t0

    over = lambda v: (v > vmax + tol) | (v < vmin - tol)
    if watch is None:  # buses violating with runpf only
        watch = [int(ds.bus_ids[i]) for i in np.flatnonzero(over(v_nat) & ~over(v_cor))]
    return {"ts": ts, "day": day, "hour": hour, "mode": int(native_cfg.enforce_q_lims), "ds": ds, "nat": nat, "rounds": rounds, "init": init,
            "v_nat": v_nat, "v_cor": v_cor, "res_cor": res, "dv_check": dv, "watch": watch,
            "vmin": vmin, "vmax": vmax, "tol": tol, "secs": secs}


# ---------------------------------------------------------------------------
# tables
# ---------------------------------------------------------------------------
def tables(a: dict) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict]:
    ds, nat, rounds = a["ds"], a["nat"], a["rounds"]
    gen = nat.mpc["gen"]
    on = gen[:, G_STATUS] > 0
    gb = gen[:, G_BUS].astype(int)
    name_of = dict(zip(ds.bus_meta.index, ds.bus_meta["name_Korean"]))
    kv = ds.case["bus"][:, 9]
    vmax, tol = a["vmax"], a["tol"]
    idx = {int(b): i for i, b in enumerate(ds.bus_ids)}

    conv_round, conv_side = {}, {}
    for r in rounds:
        for side in ("upper", "lower"):
            for k in r.get(side, []):
                conv_round[int(k)], conv_side[int(k)] = r["round"], side

    g_cor = a["res_cor"]["gens"]
    q_cor = dict(zip(g_cor.index, g_cor.q_mvar_res))
    lim_cor = a["res_cor"]["q_limited"].to_dict()
    units = []
    for k in np.flatnonzero(on):
        b = int(gb[k])
        units.append({
            "unit": nat.names[k], "bus_id": b, "bus_name": name_of.get(b, ""), "v_set_pu": gen[k, G_VG],
            "q_min_mvar": gen[k, G_QMIN], "q_max_mvar": gen[k, G_QMAX],
            "q_round1_mvar": rounds[0]["Qg"][k], "converted_round": conv_round.get(int(k)),
            "converted_side": conv_side.get(int(k)), "q_runpf_mvar": rounds[-1]["Qg"][k],
            "q_corrected_mvar": q_cor.get(k), "q_limited_corrected": bool(lim_cor.get(k, False)),
            "v_bus_runpf_pu": a["v_nat"][b - 1], "v_bus_corrected_pu": a["v_cor"][b - 1]})
    units = pd.DataFrame(units)

    rows = []
    for r in rounds:
        if not r["success"]:
            continue
        v = np.abs(r["V"])
        row = {"round": r["round"], "n_pv_buses": int((r["bus_type"] != PQ).sum()),
               "n_converted_after": len(r["upper"]) + len(r["lower"]),
               "converted_after": " ".join([f"{nat.names[k]}+" for k in r["upper"]]
                                           + [f"{nat.names[k]}-" for k in r["lower"]]),
               "v_max_pu": v.max(), "n_buses_over": int((v > vmax + tol).sum())}
        for b in a["watch"]:
            at = on & (gb == b)
            row[f"v_{b}"] = v[idx[b]]
            row[f"q_{b}"] = r["Qg"][at].sum()
            row[f"type_{b}"] = {PQ: "PQ", PV: "PV", REF: "REF"}[int(r["bus_type"][idx[b]])]
        rows.append(row)
    v = a["v_cor"]
    row = {"round": "corrected", "v_max_pu": v.max(), "n_buses_over": int((v > vmax + tol).sum())}
    for b in a["watch"]:
        row[f"v_{b}"] = v[idx[b]]
        row[f"q_{b}"] = sum(q_cor[k] for k in np.flatnonzero(on & (gb == b)))
    rows.append(row)
    rnd = pd.DataFrame(rows)
    for c in ("n_pv_buses", "n_converted_after", "n_buses_over"):
        rnd[c] = rnd[c].astype("Int64")

    buses = pd.DataFrame({"bus_id": ds.bus_ids, "name": [name_of.get(int(b), "") for b in ds.bus_ids], "kv": kv,
                          "v_round1_pu": np.abs(rounds[0]["V"]), "v_runpf_pu": a["v_nat"],
                          "v_corrected_pu": a["v_cor"]})
    buses["over_runpf"] = buses.v_runpf_pu > vmax + tol
    buses["over_corrected"] = buses.v_corrected_pu > vmax + tol

    # bound at Qmax with the bus voltage above the set-point (or at Qmin and below): a real unit would back off
    up, lo = units.converted_side == "upper", units.converted_side == "lower"
    wrong = (up & (units.v_bus_runpf_pu > units.v_set_pu + 1e-4)) | (lo & (units.v_bus_runpf_pu < units.v_set_pu - 1e-4))
    summary = {
        "timestamp": f"{a['ts']:%Y-%m-%d %H:%M}", "day": a["day"], "hour": a["hour"],
        "enforce_q_lims": a["mode"], "n_rounds": len(rounds), "start": a["init"],
        "n_converted": {str(r["round"]): len(r["upper"]) + len(r["lower"]) for r in rounds if r["success"]},
        "replay_vs_runpf_max_dv_pu": a["dv_check"],
        "n_q_limited_runpf": int(units.converted_round.notna().sum()),
        "n_q_limited_corrected": int(units.q_limited_corrected.sum()),
        "runpf_limited_voltage_wrong_side": list(units.unit[wrong]),
        "buses_over_runpf": [int(b) for b in buses.bus_id[buses.over_runpf]],
        "buses_over_corrected": [int(b) for b in buses.bus_id[buses.over_corrected]],
        "watch": a["watch"], "seconds": round(a["secs"], 1),
    }
    return rnd, units, buses, summary


# ---------------------------------------------------------------------------
# figure
# ---------------------------------------------------------------------------
WATCH_COLOR = ["#257de0", "#f47230", "#00b894", "#f2a600", "#6a4ce2"]


def figure(a: dict, rnd: pd.DataFrame, units: pd.DataFrame, out: Path, q_bus: int | None = None) -> None:
    from .report import INK2, _style

    plt = _style()
    ds, watch = a["ds"], a["watch"]
    name_of = dict(zip(ds.bus_meta.index, ds.bus_meta["name_Korean"]))
    n = len(rnd) - 1
    many = n > 6  # e.g. pf.enforce_q_lims = 2, one unit per round: round numbers only
    labels = [f"{r}" if many else f"{r}차" for r in rnd["round"][:n]]
    if not many:
        labels[0] = "1차\n(모두 PV)"
        labels[-1] = f"{n}차\n= runpf 결과"
    labels.append("보정\n엔진" if many else "보정 엔진\n(되돌림)")
    x = np.arange(len(labels))
    xlabel = f"라운드 (1차: 모두 PV, {n}차: runpf 결과)" if many else None
    vlim = float(a["vmax"][ds.bus_index[watch[0]]]) if watch else 1.05

    fig, (a1, a2) = plt.subplots(1, 2, figsize=(11.2, 4.4), gridspec_kw={"width_ratios": [1.15, 1]})
    for j, b in enumerate(watch[:5]):
        c = WATCH_COLOR[j]
        y = rnd[f"v_{b}"].to_numpy(float)
        a1.plot(x[:n], y[:n], "-o", color=c, lw=1.8, ms=5, label=f"{name_of.get(b, b)}({b})")
        a1.plot(x[n - 1:], y[n - 1:], ":", color=c, lw=1.4)
        a1.plot(x[n], y[n], "o", color=c, ms=5)
    a1.axhline(vlim, color=INK2, lw=1, ls="--")
    a1.text(-0.25, vlim, f"기준 {vlim:g}", va="bottom", ha="left", color=INK2, fontsize=8.5)
    a1.set_xticks(x, labels)
    a1.set_xlabel(xlabel)
    a1.set_xlim(-0.3, x[-1] + 0.4)
    a1.set_ylabel("전압 (pu)")
    a1.grid(axis="y")
    a1.legend(loc="lower right", fontsize=8.5)
    a1.set_title("(a) 라운드별 모선 전압")

    # (b) the bus whose units exceed their limits most in round 1
    on_w = units[units.bus_id.isin(watch)]
    exc = (on_w.q_round1_mvar - on_w.q_max_mvar).clip(lower=0).groupby(on_w.bus_id).sum()  # over Qmax
    key = q_bus if q_bus is not None else (int(exc.idxmax()) if len(exc) else None)
    if key is not None:
        us = units[units.bus_id == key]
        qmax = us.q_max_mvar.sum()
        q = rnd[f"q_{key}"].to_numpy(float)
        cols = ["#9a9a9a"] * n + ["#257de0"]
        cols[0] = "#f47230"
        bars = a2.bar(x, q, color=cols, width=0.62)
        for i, (bx, qq) in enumerate(zip(bars, q)):
            if many and i not in (0, 1, n - 1, n):
                continue
            a2.text(bx.get_x() + bx.get_width() / 2, qq, f"{qq:,.0f}", ha="center", va="bottom", fontsize=8.5)
        a2.axhline(qmax, color=INK2, lw=1, ls="--", label=f"무효전력 한계 합계 {qmax:,.1f} Mvar")
        a2.legend(loc="upper right", fontsize=8.5)
        a2.set_xticks(x, labels)
        a2.set_xlabel(xlabel)
        a2.set_ylim(min(q.min(), 0) * 1.12, max(q.max(), qmax) * 1.12)
        a2.set_ylabel("Mvar")
        a2.grid(axis="y")
        a2.set_axisbelow(True)
        a2.set_title(f"(b) {name_of.get(key, key)}({key}) 발전기 {len(us)}대의 무효전력 합계")
    fig.suptitle(f"MATPOWER runpf 무효전력 한계 처리 라운드 (pf.enforce_q_lims = {a['mode']}) — {a['ts']:%Y-%m-%d %H:%M}", x=0.01, ha="left",
                 fontsize=10.5, fontweight="bold")
    fig.subplots_adjust(left=0.065, right=0.99, top=0.86, bottom=0.17, wspace=0.22)
    fig.savefig(out / "fig_rounds.png", dpi=150)
    plt.close(fig)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--timestamp", required=True, help='hour, e.g. "2025-06-09 19:00" (hour-beginning)')
    ap.add_argument("--native-config", default="configs/native/native_2025_matpower.toml")
    ap.add_argument("--corrected-config", default="configs/baseline_2025_matpower.toml")
    ap.add_argument("--watch", default=None, help="buses to follow, e.g. 133,134,137 "
                                                  "(default: buses violating with runpf only)")
    ap.add_argument("--q-bus", type=int, default=None, help="bus of panel (b) (default: watched bus whose units "
                                                             "exceed Qmax most in round 1)")
    ap.add_argument("--out", default="results/q_rounds")
    a = ap.parse_args(argv)

    ts = pd.Timestamp(a.timestamp).to_pydatetime()
    watch = [int(b) for b in a.watch.split(",")] if a.watch else None
    res = analyse(ts, BaselineConfig.from_toml(a.native_config), BaselineConfig.from_toml(a.corrected_config), watch)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    rnd, units, buses, summary = tables(res)
    rnd.to_csv(out / "rounds.csv", index=False, float_format="%.6f")
    units.to_csv(out / "units.csv", index=False, float_format="%.6f")
    buses.to_csv(out / "buses.csv", index=False, float_format="%.6f")
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    figure(res, rnd, units, out, a.q_bus)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
