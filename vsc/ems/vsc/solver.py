"""Optimisation stages and power-flow verification.

Stage 1 - AC OPF (cost minimisation) with the given unit commitment. The
          switched shunts are continuous reactive sources, so the result shows
          how much compensation each site would ideally provide.
Stage 2 - Optimal reactive power dispatch (ORPD). Active power of every unit
          is fixed at the stage-1 value except the reference-bus units, the
          switched shunts are fixed at their discrete steps, and the objective
          is network losses. Its bus voltages give the generator set-points.

Both OPF stages first impose the operating band (target +/- deadband per
nominal voltage) as hard bus-voltage limits and fall back to the case limits,
then to unlimited branch flows, then to 0.90-1.10 pu if no solution exists.
The relaxation actually used is recorded for every hour.
Verify  - Newton power flow with generators regulating to the set-points and
          reactive limits enforced (PV -> PQ conversion).
"""

from __future__ import annotations

import io
import warnings
from contextlib import redirect_stdout
from dataclasses import dataclass, field

import numpy as np
from pypower.api import ppoption, runopf, runpf
from pypower.idx_bus import BS, BUS_TYPE, PD, PQ, PV, QD, REF, VA, VM, VMAX, VMIN
from pypower.idx_gen import GEN_BUS, GEN_STATUS, PG, PMAX, PMIN, QG, QMAX, QMIN, VG

from .config import VSCConfig
from .network import CONV, P_EPS, SHUNT, HourNetwork, drop_line_limits

warnings.filterwarnings("ignore", category=SyntaxWarning)
warnings.filterwarnings("ignore", category=RuntimeWarning, module="pypower")


@dataclass
class StageResult:
    success: bool
    relaxation: str  # which relaxation of the problem was solved
    result: dict | None = None
    info: dict = field(default_factory=dict)


def _opt(cfg: VSCConfig):
    return ppoption(VERBOSE=0, OUT_ALL=0, PDIPM_MAX_IT=cfg.opf_max_it)


def _runopf(ppc: dict, cfg: VSCConfig) -> dict | None:
    try:
        with redirect_stdout(io.StringIO()):
            r = runopf(ppc, _opt(cfg))
    except Exception:  # numerical failure inside PIPS
        return None
    return r if r.get("success") else None


def with_band(ppc: dict, cfg: VSCConfig, kv: np.ndarray) -> dict:
    """Tighten bus voltage limits to the operating band target +/- deadband."""
    lo = np.array([cfg.voltage_bands[int(k)].target - cfg.voltage_bands[int(k)].deadband for k in kv])
    hi = np.array([cfg.voltage_bands[int(k)].target + cfg.voltage_bands[int(k)].deadband for k in kv])
    out = dict(ppc)
    out["bus"] = ppc["bus"].copy()
    out["bus"][:, VMIN] = np.maximum(out["bus"][:, VMIN], lo)
    out["bus"][:, VMAX] = np.minimum(out["bus"][:, VMAX], hi)
    return out


def _relaxations(ppc: dict, cfg: VSCConfig, kv: np.ndarray):
    """Yield progressively relaxed versions of the problem."""
    yield "band", with_band(ppc, cfg, kv)
    yield "case_limits", ppc
    nolim = drop_line_limits(ppc)
    yield "no_line_limits", nolim
    wide = dict(nolim)
    wide["bus"] = nolim["bus"].copy()
    wide["bus"][:, VMIN] = np.minimum(wide["bus"][:, VMIN], 0.90)
    wide["bus"][:, VMAX] = np.maximum(wide["bus"][:, VMAX], 1.10)
    yield "wide_voltage", wide


def solve_with_relaxation(ppc: dict, cfg: VSCConfig, kv: np.ndarray) -> StageResult:
    for name, p in _relaxations(ppc, cfg, kv):
        r = _runopf(p, cfg)
        if r is not None:
            return StageResult(True, name, r)
    return StageResult(False, "failed")


# ---------------------------------------------------------------------------
def stage1(net: HourNetwork, cfg: VSCConfig, kv: np.ndarray) -> StageResult:
    res = solve_with_relaxation(net.ppc, cfg, kv)
    if not res.success:
        # last resort: allow committed units to go below their minimum output
        p = drop_line_limits(net.ppc)
        p["gen"] = p["gen"].copy()
        conv = net.kind == CONV
        p["gen"][conv, PMIN] = 0.0
        for name, q in list(_relaxations(p, cfg, kv))[2:]:
            r = _runopf(q, cfg)
            if r is not None:
                return StageResult(True, f"pmin_zero+{name}", r)
    return res


def shunt_targets(net: HourNetwork, res: StageResult, n_dev: int) -> np.ndarray:
    """Continuous stage-1 compensation per switched device, as Mvar at 1 pu."""
    out = np.full(n_dev, np.nan)
    if not res.success:
        return out
    r = res.result
    rows = np.flatnonzero(net.kind == SHUNT)
    bus_pos = {int(b): i for i, b in enumerate(r["bus"][:, 0])}
    for g in rows:
        vm = r["bus"][bus_pos[int(r["gen"][g, GEN_BUS])], VM]
        out[net.ref[g]] = r["gen"][g, QG] / max(vm, 0.5) ** 2
    return out


def apply_switched_shunts(net: HourNetwork, mvar: np.ndarray, bus_index: dict, devices) -> dict:
    """Return the hourly case without shunt variables and with Bs fixed."""
    keep = net.kind != SHUNT
    ppc = dict(net.ppc)
    ppc["gen"] = net.ppc["gen"][keep].copy()
    ppc["gencost"] = net.ppc["gencost"][keep].copy()
    ppc["bus"] = net.ppc["bus"].copy()
    for dev, q in zip(devices, mvar):
        ppc["bus"][bus_index[dev.bus_id], BS] += q
    return ppc


def stage2(
    net: HourNetwork,
    ppc_fixed: dict,
    pg: np.ndarray | None,
    vm0: np.ndarray | None,
    cfg: VSCConfig,
    kv: np.ndarray,
) -> StageResult:
    """Reactive power dispatch with fixed active power and fixed shunts.

    ``pg`` is the stage-1 active power for the non-shunt gen rows and ``vm0``
    the stage-1 bus voltages (both ``None`` when stage 1 failed).
    """
    ppc = dict(ppc_fixed)
    gen = ppc["gen"].copy()
    kind = net.kind[net.kind != SHUNT]
    if pg is None:
        pg = gen[:, PG]
    if vm0 is not None:
        ppc["bus"] = ppc["bus"].copy()
        ppc["bus"][:, VM] = vm0
    gen_bus = gen[:, GEN_BUS].astype(int)
    ref_bus_id = int(ppc["bus"][net.ref_bus, 0])
    slack = (kind == CONV) & (gen_bus == ref_bus_id) & (gen[:, GEN_STATUS] > 0)
    fixed = (kind == CONV) & ~slack
    gen[fixed, PMIN] = pg[fixed] - P_EPS
    gen[fixed, PMAX] = pg[fixed] + P_EPS
    gen[:, PG] = pg
    ppc["gen"] = gen
    cost = np.zeros_like(ppc["gencost"])
    cost[:, 0], cost[:, 3] = 2, 2  # linear polynomial c1*P + c0
    cost[slack, 4] = 1.0  # 1 per MW at the slack -> minimises network losses
    ppc["gencost"] = cost[:, :6]
    res = solve_with_relaxation(ppc, cfg, kv)
    if res.success:
        r = res.result
        res.info["losses_mw"] = float(r["gen"][r["gen"][:, GEN_STATUS] > 0, PG].sum() - r["bus"][:, PD].sum())
        res.info["slack_rows"] = slack
    return res


# ---------------------------------------------------------------------------
@dataclass
class PFResult:
    converged: bool
    vm: np.ndarray
    va: np.ndarray
    qg: np.ndarray  # reactive output per gen row of the input case
    q_limited: np.ndarray  # bool per gen row: hit a reactive limit
    losses_mw: float


def verify_pf(ppc: dict, vset_bus: np.ndarray, max_iter: int = 15) -> PFResult:
    """Power flow with PV regulation to ``vset_bus`` and reactive limits.

    Generators that hit a reactive limit are converted to fixed-Q injections
    (their bus becomes PQ unless another unit still regulates it). The
    reference bus is never converted.
    """
    base = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in ppc.items() if k in ("version", "baseMVA", "bus", "gen", "branch")}
    bus, gen = base["bus"], base["gen"]
    ng = gen.shape[0]
    pos = {int(b): i for i, b in enumerate(bus[:, 0])}
    gbus = np.array([pos[int(b)] for b in gen[:, GEN_BUS]])
    on = gen[:, GEN_STATUS] > 0
    gen[:, VG] = vset_bus[gbus]
    bus[:, VM] = vset_bus
    limited = np.zeros(ng, dtype=bool)
    fixed_q = np.zeros(ng)
    ref = np.flatnonzero(bus[:, BUS_TYPE] == REF)[0]
    opt = ppoption(VERBOSE=0, OUT_ALL=0, ENFORCE_Q_LIMS=0, PF_MAX_IT=30)
    r = None
    for _ in range(max_iter):
        b = bus.copy()
        g = gen.copy()
        # limited units become negative loads with fixed P and Q
        for i in np.flatnonzero(limited):
            b[gbus[i], PD] -= g[i, PG]
            b[gbus[i], QD] -= fixed_q[i]
            g[i, GEN_STATUS] = 0
        active = on & ~limited
        b[:, BUS_TYPE] = PQ
        b[np.unique(gbus[active]), BUS_TYPE] = PV
        b[ref, BUS_TYPE] = REF
        with redirect_stdout(io.StringIO()):
            r, ok = runpf({**base, "bus": b, "gen": g}, opt)
        if not ok:
            return PFResult(False, bus[:, VM], bus[:, VA], np.zeros(ng), limited, np.nan)
        qg = r["gen"][:, QG]
        # MATPOWER splits bus Q between units; compare against limits per unit
        viol = active & (gbus != ref) & ((qg > gen[:, QMAX] + 1e-3) | (qg < gen[:, QMIN] - 1e-3))
        if not viol.any():
            break
        for i in np.flatnonzero(viol):
            fixed_q[i] = np.clip(qg[i], gen[i, QMIN], gen[i, QMAX])
        limited |= viol
    qg = np.where(limited, fixed_q, r["gen"][:, QG])
    gon = r["gen"][:, GEN_STATUS] > 0
    losses = float(r["gen"][gon, PG].sum() + gen[limited, PG].sum() - bus[:, PD].sum())
    return PFResult(True, r["bus"][:, VM], r["bus"][:, VA], qg, limited, losses)
