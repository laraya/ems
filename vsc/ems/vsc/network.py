"""Build the hourly PYPOWER case used by the voltage-schedule optimisation."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from pypower.idx_brch import RATE_A
from pypower.idx_bus import BS, BUS_TYPE, PD, PQ, PV, QD, REF, VMAX, VMIN, VM
from pypower.idx_gen import (
    GEN_BUS,
    GEN_STATUS,
    MBASE,
    PG,
    PMAX,
    PMIN,
    QG,
    QMAX,
    QMIN,
    VG,
)

from .config import VSCConfig
from .dataset import DayProfile, KPGDataset

# kinds of rows in the hourly ``gen`` matrix
CONV, HYDRO, PSH, SHUNT = "conv", "hydro", "psh", "shunt"
P_EPS = 1e-3  # MW tolerance used instead of exactly fixed active power


@dataclass
class HourNetwork:
    """An hourly case plus bookkeeping that maps ``gen`` rows to devices."""

    day: int
    hour: int  # 1..24
    ppc: dict
    kind: np.ndarray  # per gen row: CONV / HYDRO / PSH / SHUNT
    ref: np.ndarray  # conv: mpc.gen row, hydro/psh: bus index, shunt: device index
    ref_bus: int  # index of the reference bus

    @property
    def n_conv(self) -> int:
        return int((self.kind == CONV).sum())


def _gen_row(ncol: int, bus: int, p: float, qmin: float, qmax: float, pmin: float, pmax: float):
    row = np.zeros(ncol)
    row[GEN_BUS], row[PG], row[QMAX], row[QMIN] = bus, p, qmax, qmin
    row[VG], row[MBASE], row[GEN_STATUS] = 1.0, 100.0, 1
    row[PMAX], row[PMIN] = pmax, pmin
    return row


def build_hour(
    ds: KPGDataset,
    prof: DayProfile,
    hour: int,
    cfg: VSCConfig,
    with_shunt_vars: bool = True,
) -> HourNetwork:
    case = ds.case
    h = hour - 1
    bus = case["bus"].copy()
    gen = case["gen"][:, :21].copy()
    branch = case["branch"].copy()
    gencost = case["gencost"].copy()
    ncol = gen.shape[1]

    # ---- net load: demand minus fixed solar / wind ---------------------
    p_ren = prof.pv[h] * ds.cap_solar + prof.wind[h] * ds.cap_wind
    bus[:, PD] = prof.demand_p[h] - p_ren
    bus[:, QD] = prof.demand_q[h] - cfg.renewable_q_ratio * p_ren
    bus[:, BS] = 0.0
    for dev in ds.fixed_shunts:
        bus[ds.bus_index[dev.bus_id], BS] += dev.steps[0]

    # ---- HVDC links as fixed terminal injections -----------------------
    for dc in case.get("dcline", np.zeros((0, 7))):
        if dc[2] <= 0:
            continue
        f, t = ds.bus_index[int(dc[0])], ds.bus_index[int(dc[1])]
        pf, pt = dc[3], dc[4]
        bus[f, PD] += pf  # from-end injection is -Pf
        bus[t, PD] -= pt  # to-end injection is +Pt
        if cfg.hvdc_q_mode == "case":
            bus[f, QD] -= abs(pf) / 2
            bus[t, QD] -= abs(pt) / 2
        elif cfg.hvdc_q_mode != "zero":
            raise ValueError(f"unknown hvdc_q_mode {cfg.hvdc_q_mode!r}")

    # ---- voltage limits per nominal voltage ----------------------------
    kv = ds.nominal_kv()
    for level, band in cfg.voltage_bands.items():
        sel = kv == level
        if band.vmin is not None:
            bus[sel, VMIN] = band.vmin
        if band.vmax is not None:
            bus[sel, VMAX] = band.vmax

    # ---- conventional units: commitment ------------------------------
    on = prof.commitment[h]
    gen[:, GEN_STATUS] = on.astype(float)
    gen[:, PG] = np.where(on, np.clip(gen[:, PG], gen[:, PMIN], gen[:, PMAX]), 0.0)
    kind = [CONV] * len(gen)
    ref = list(range(len(gen)))

    extra, extra_cost = [], []
    zero_cost = np.zeros(gencost.shape[1])
    zero_cost[0], zero_cost[3] = 2, 3

    # ---- hydro / pumped storage: fixed P, reactive capability -----------
    for k, ratio, cap in ((HYDRO, prof.hydro[h], ds.cap_hydro), (PSH, prof.psh[h], ds.cap_psh)):
        p = ratio * cap
        for i in np.flatnonzero((np.abs(p) > 1e-6) & (cap > 0)):
            qcap = cfg.hydro_q_ratio * cap[i]
            extra.append(_gen_row(ncol, ds.bus_ids[i], p[i], -qcap, qcap, p[i] - P_EPS, p[i] + P_EPS))
            extra_cost.append(zero_cost)
            kind.append(k)
            ref.append(i)

    # ---- switched shunts as continuous reactive sources (stage 1) ------
    if with_shunt_vars:
        for j, dev in enumerate(ds.switched_shunts):
            extra.append(_gen_row(ncol, dev.bus_id, 0.0, dev.qmin, dev.qmax, -P_EPS, P_EPS))
            extra_cost.append(zero_cost)
            kind.append(SHUNT)
            ref.append(j)

    if extra:
        gen = np.vstack([gen, np.array(extra)])
        gencost = np.vstack([gencost, np.array(extra_cost)])

    # ---- bus types & reference bus -------------------------------------
    kind_a = np.array(kind)
    online = gen[:, GEN_STATUS] > 0
    gen_bus_idx = np.array([ds.bus_index[int(b)] for b in gen[:, GEN_BUS]])
    ref_bus = int(np.flatnonzero(case["bus"][:, BUS_TYPE] == REF)[0])
    conv_on = online & (kind_a == CONV)
    if not np.any(conv_on & (gen_bus_idx == ref_bus)):
        cand = np.flatnonzero(conv_on)
        ref_bus = int(gen_bus_idx[cand[np.argmax(gen[cand, PMAX])]])
    regulating = online & (kind_a != SHUNT)
    bus[:, BUS_TYPE] = PQ
    bus[np.unique(gen_bus_idx[regulating]), BUS_TYPE] = PV
    bus[ref_bus, BUS_TYPE] = REF
    bus[:, VM] = np.clip(bus[:, VM], bus[:, VMIN], bus[:, VMAX])

    ppc = {
        "version": "2",
        "baseMVA": float(case["baseMVA"]),
        "bus": bus,
        "gen": gen,
        "branch": branch,
        "gencost": gencost,
    }
    return HourNetwork(prof.day, hour, ppc, kind_a, np.array(ref), ref_bus)


def drop_line_limits(ppc: dict) -> dict:
    """Effectively remove branch flow limits.

    A very large rating is used instead of 0 (= unlimited) because PYPOWER's
    PIPS solver crashes under numpy 2 when there are no flow constraints but
    angle-difference constraints exist.
    """
    out = dict(ppc)
    out["branch"] = ppc["branch"].copy()
    out["branch"][:, RATE_A] = 1.0e5
    return out
