"""Open-source port of the OpenReac reactive OPF (Pyomo + Ipopt).

This reimplements the ACOPF of powsybl-optimizer's ``acopf.mod`` (MPL-2.0,
RTE) so that no AMPL licence is needed. It reads the working variant of a
PowSyBl network, solves the reactive OPF with Ipopt through Pyomo and writes
the results back to the network the way OpenReac's outputs are applied:
generator voltage / reactive targets and shunt section counts.

Formulation (same symbols as the OpenReac documentation)::

    min  sum_{i in slack buses} 100 (w_s+ s+_i + w_s- s-_i)
       + w_P  sum_g [ a P_g + (1-a) ((P_g - P_g^t) / max(1,|P_g^t|))^2 ]
       + w_Vr sum_i (V_i - ((1-r) Vmin_i + r Vmax_i))^2 + w_V0 sum_i (V_i - V_i^0)^2
       + w_Q  sum_g (Q_g / max(1,|Qmin_g|,|Qmax_g|))^2
    s.t. AC active / reactive power balance at every bus
         Vmin_i <= V_i <= Vmax_i, Qmin_g <= Q_g <= Qmax_g
         shunt susceptance of variable shunts within [min section, max section]
         P_g = a (P^t + alpha (Pmax - P^t)) + (1-a) Pb_g,  -1 <= alpha <= 1
         (P_g fixed to P^t when P^t <= Pnull or P^t >= Pmax - Pnull)
         theta_ref = 0

Transformer ratios can be variables (OpenReac ``BRANCHCC_REGL_VAR``): the
continuous ratio of a ratio tap changer, bounded by its lowest / highest step
and penalised by ``penalty_transfo_ratio * (rho - rho_0)^2``; the result is
rounded to the closest tap position, as PowSyBl does with OpenReac outputs.

Branches whose impedance is below ``znull`` are zero-impedance branches: with
a fixed ratio of 1 their buses are merged, otherwise (tap transformers) they
are ideal transformers ``V_2 = rho V_1``, ``theta_2 = theta_1`` carrying
free, lossless P/Q flows.

Not ported (absent from KPG 193): phase shifters, SVC, VSC/LCC converters,
batteries, branches with one side open, parallel-bundle ratio ties.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import pyomo.environ as pyo

BASE_MVA = 100.0


@dataclass
class ReacOptions:
    penalty_invest_rea_pos: float = 10.0
    penalty_invest_rea_neg: float = 10.0
    penalty_active_power: float = 1.0
    coeff_alpha: float = 0.0  # OpenReac default is 1 (see config.py)
    penalty_units_reactive: float = 0.1
    penalty_voltage_target_ratio: float = 0.0
    ratio_voltage_target: float = 0.5
    penalty_voltage_target_data: float = 0.0
    penalty_transfo_ratio: float = 0.0
    reactive_slack_buses: str = "NO_GENERATION"  # ALL_BUSES / NO_GENERATION / NONE
    pnull: float = 0.01  # MW
    znull: float = 1e-4  # pu, zero-impedance merge threshold
    ipopt_executable: str | None = None
    ipopt_options: dict = field(default_factory=lambda: {
        "tol": 1e-6, "acceptable_tol": 1e-4, "max_iter": 1000, "linear_solver": "mumps",
        "print_level": 0, "max_cpu_time": 120.0,
    })


@dataclass
class ReacResult:
    ok: bool
    status: str
    objective: float = np.nan
    slack_pos_mvar: float = 0.0  # reactive "investment" needed (capacitive)
    slack_neg_mvar: float = 0.0  # (inductive)
    vm: pd.Series | None = None  # per IIDM bus id, pu
    gen_q: pd.Series | None = None  # per generator id, Mvar (injection)
    gen_p: pd.Series | None = None
    shunt_b: pd.Series | None = None  # per variable shunt id, S
    tap_rho: pd.Series | None = None  # per variable transformer id, tap-changer rho


def find_ipopt(explicit: str | None = None) -> str:
    for cand in (explicit, os.environ.get("IPOPT_EXECUTABLE"), shutil.which("ipopt")):
        if cand and os.path.exists(cand):
            return cand
    raise FileNotFoundError("Ipopt executable not found: set IPOPT_EXECUTABLE or ipopt_executable "
                            "(tools/install_ipopt.sh installs one from conda-forge)")


class _UnionFind:
    def __init__(self, items):
        self.p = {i: i for i in items}

    def find(self, i):
        while self.p[i] != i:
            self.p[i] = self.p[self.p[i]]
            i = self.p[i]
        return i

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def _network_data(n, opts: ReacOptions, variable_transformers=()):
    buses = n.get_buses()
    buses = buses[buses.connected_component == 0]  # main connected component, as OpenReac
    vl = n.get_voltage_levels()
    vn = vl.loc[buses.voltage_level_id, "nominal_v"].to_numpy()
    bus = pd.DataFrame({
        "vn": vn,
        "vmin": vl.loc[buses.voltage_level_id, "low_voltage_limit"].to_numpy() / vn,
        "vmax": vl.loc[buses.voltage_level_id, "high_voltage_limit"].to_numpy() / vn,
        "v0": buses.v_mag.to_numpy() / vn,
        "a0": np.deg2rad(buses.v_angle.to_numpy()),
    }, index=buses.index)

    rows = []
    var_t = set(variable_transformers)
    lines = n.get_lines()
    for lid, l in lines.iterrows():
        if l.bus1_id not in bus.index or l.bus2_id not in bus.index:
            continue
        vn1, vn2 = bus.at[l.bus1_id, "vn"], bus.at[l.bus2_id, "vn"]
        zb = vn2 ** 2 / BASE_MVA
        rows.append((lid, l.bus1_id, l.bus2_id, l.r / zb, l.x / zb, l.g1 * zb, l.b1 * zb, l.g2 * zb,
                     l.b2 * zb, vn2 / vn1, False, np.nan, np.nan, np.nan, np.nan))
    t2 = n.get_2_windings_transformers(all_attributes=True)
    rtc = n.get_ratio_tap_changers() if var_t else None
    steps = n.get_ratio_tap_changer_steps() if var_t else None
    for tid, t in t2.iterrows():
        if t.bus1_id not in bus.index or t.bus2_id not in bus.index:
            continue
        vn1, vn2 = bus.at[t.bus1_id, "vn"], bus.at[t.bus2_id, "vn"]
        zb = vn2 ** 2 / BASE_MVA
        rated = t.rated_u2 / t.rated_u1 * vn1 / vn2  # per-unit ratio without tap changer
        rho = t.rho * vn1 / vn2  # per-unit ratio at side 1, including the current tap
        if tid in var_t:
            st = steps.loc[tid, "rho"]
            tap0 = st.loc[int(rtc.at[tid, "tap"])]
            row = (True, rated, float(st.min()), float(st.max()), float(tap0))
        else:
            row = (False, np.nan, np.nan, np.nan, np.nan)
        rows.append((tid, t.bus1_id, t.bus2_id, t.r / zb, t.x / zb, 0.0, 0.0, t.g * zb, t.b * zb, rho, *row))
    br = pd.DataFrame(rows, columns=["id", "f", "t", "r", "x", "g1", "b1", "g2", "b2", "rho",
                                     "var", "rated", "tmin", "tmax", "t0"]).set_index("id")

    # zero-impedance branches: merge (ratio 1) or ideal transformer
    uf = _UnionFind(bus.index)
    tiny = np.hypot(br.r, br.x) < opts.znull
    small = tiny & np.isclose(br.rho, 1.0) & ~br["var"]
    br["ideal"] = tiny & ~small
    for f, t in zip(br.f[small], br.t[small]):
        uf.union(f, t)
    br = br[~small].copy()
    br["f"] = br.f.map(uf.find)
    br["t"] = br.t.map(uf.find)
    rep = {b: uf.find(b) for b in bus.index}
    # merged bus: tightest voltage limits
    grp = bus.assign(rep=[rep[b] for b in bus.index]).groupby("rep")
    nodes = pd.DataFrame({"vmin": grp.vmin.max(), "vmax": grp.vmax.min(),
                          "v0": grp.v0.first(), "a0": grp.a0.first()})
    # bus id of each node's representative is kept for the output
    return bus, br, nodes, rep


def solve(n, opts: ReacOptions, variable_shunts: list[str] | None = None,
          variable_transformers: list[str] | None = None) -> ReacResult:
    """Solve the reactive OPF on the working variant of ``n`` (not modified)."""
    bus, br, nodes, rep = _network_data(n, opts, variable_transformers or ())
    gens = n.get_generators(all_attributes=True)
    gens = gens[gens.connected & gens.bus_id.isin(bus.index)].copy()
    gens["node"] = gens.bus_id.map(rep)
    loads = n.get_loads()
    loads = loads[loads.connected & loads.bus_id.isin(bus.index)]
    shunts = n.get_shunt_compensators(all_attributes=True)
    shunts = shunts[shunts.connected & shunts.bus_id.isin(bus.index)].copy()
    shunts["node"] = shunts.bus_id.map(rep)
    var_ids = [s for s in (variable_shunts or []) if s in shunts.index]
    sec = n.get_non_linear_shunt_compensator_sections()
    vn_of = bus.vn

    node_ids = list(nodes.index)
    m = pyo.ConcreteModel()
    m.N = pyo.Set(initialize=node_ids, ordered=True)
    m.V = pyo.Var(m.N, bounds=lambda _, i: (nodes.at[i, "vmin"], nodes.at[i, "vmax"]),
                  initialize=lambda _, i: float(np.clip(nodes.at[i, "v0"] if nodes.at[i, "v0"] > 0 else 1.0,
                                                        nodes.at[i, "vmin"], nodes.at[i, "vmax"])))
    m.th = pyo.Var(m.N, bounds=(-np.pi, np.pi),
                   initialize=lambda _, i: float(nodes.at[i, "a0"]) if np.isfinite(nodes.at[i, "a0"]) else 0.0)
    # phase reference: node of the largest connected generator
    ref = gens.node[gens.max_p.idxmax()] if len(gens) else node_ids[0]
    ref_a0 = m.th[ref].value
    for i in node_ids:
        m.th[i].value -= ref_a0
    m.th[ref].fix(0.0)

    # ---- generators -----------------------------------------------------------
    G = list(gens.index)
    m.G = pyo.Set(initialize=G, ordered=True)
    pt = gens.target_p.to_dict()
    pmin, pmax = gens.min_p.to_dict(), gens.max_p.to_dict()
    qmin, qmax = gens.min_q.to_dict(), gens.max_q.to_dict()
    fixq = {g for g in G if not gens.at[g, "voltage_regulator_on"]}
    m.alpha = pyo.Var(bounds=(-1, 1), initialize=0.0)
    m.Pb = pyo.Var(m.G, bounds=lambda _, g: (min(pt[g], pmin[g]), max(pt[g], pmax[g])),
                   initialize=lambda _, g: pt[g])
    a = opts.coeff_alpha

    def p_expr(g):
        if opts.pnull < pt[g] < pmax[g] - opts.pnull:
            return a * (pt[g] + m.alpha * (pmax[g] - pt[g])) + (1 - a) * m.Pb[g]
        return pt[g]

    m.P = pyo.Expression(m.G, rule=lambda _, g: p_expr(g))
    m.Q = pyo.Var(m.G, bounds=lambda _, g: (qmin[g], qmax[g]),
                  initialize=lambda _, g: float(np.clip(-gens.at[g, "q"] if np.isfinite(gens.at[g, "q"]) else 0.0,
                                                        qmin[g], qmax[g])))
    for g in fixq:
        m.Q[g].fix(float(gens.at[g, "target_q"]))

    # ---- shunts ------------------------------------------------------------------
    fixed_b = {}  # node -> pu susceptance (Q = 100 * b * V^2 Mvar)
    for sid, s in shunts.iterrows():
        if sid in var_ids:
            continue
        fixed_b[s.node] = fixed_b.get(s.node, 0.0) + s.b * vn_of[s.bus_id] ** 2 / BASE_MVA
    m.S = pyo.Set(initialize=var_ids, ordered=True)

    def sh_bounds(_, s):
        bs = list(sec.loc[s, "b"]) if s in sec.index.get_level_values(0) else [shunts.at[s, "b"]]
        bs = [0.0] + bs
        z = vn_of[shunts.at[s, "bus_id"]] ** 2 / BASE_MVA
        return (min(bs) * z, max(bs) * z)

    m.Bsh = pyo.Var(m.S, bounds=sh_bounds,
                    initialize=lambda _, s: shunts.at[s, "b"] * vn_of[shunts.at[s, "bus_id"]] ** 2 / BASE_MVA)

    # ---- reactive slacks --------------------------------------------------------
    regulated = set(gens.node[~gens.index.isin(fixq)])
    mode = opts.reactive_slack_buses
    slack_nodes = (node_ids if mode == "ALL_BUSES"
                   else [i for i in node_ids if i not in regulated] if mode == "NO_GENERATION" else [])
    m.SL = pyo.Set(initialize=slack_nodes, ordered=True)
    m.s1 = pyo.Var(m.SL, bounds=(0, None), initialize=0.0)
    m.s2 = pyo.Var(m.SL, bounds=(0, None), initialize=0.0)

    # ---- transformer ratios ----------------------------------------------------------
    T = list(br.index[br["var"]])
    m.T = pyo.Set(initialize=T, ordered=True)
    m.R = pyo.Var(m.T, bounds=lambda _, k: (br.at[k, "tmin"], br.at[k, "tmax"]),
                  initialize=lambda _, k: br.at[k, "t0"])

    def ratio(k):
        return m.R[k] * br.at[k, "rated"] if k in m.T else br.at[k, "rho"]

    # ---- ideal transformers (zero impedance, ratio != 1 or variable) -----------------
    ID = list(br.index[br["ideal"]])
    m.I = pyo.Set(initialize=ID, ordered=True)
    m.Pi = pyo.Var(m.I, initialize=0.0)  # pu, from side 1 to side 2
    m.Qi = pyo.Var(m.I, initialize=0.0)
    m.cIV = pyo.Constraint(m.I, rule=lambda _, k: m.V[br.at[k, "t"]] == ratio(k) * m.V[br.at[k, "f"]])
    m.cIA = pyo.Constraint(m.I, rule=lambda _, k: m.th[br.at[k, "t"]] == m.th[br.at[k, "f"]])

    # ---- branch flows (pu) --------------------------------------------------------
    pinj = {i: [] for i in node_ids}
    qinj = {i: [] for i in node_ids}
    for k in ID:
        pinj[br.at[k, "f"]].append(m.Pi[k])
        qinj[br.at[k, "f"]].append(m.Qi[k])
        pinj[br.at[k, "t"]].append(-m.Pi[k])
        qinj[br.at[k, "t"]].append(-m.Qi[k])
    for k, b in br[~br["ideal"]].iterrows():
        f, t = b.f, b.t
        if f == t:
            continue
        y = 1.0 / complex(b.r, b.x)
        gs, bs = y.real, y.imag
        rho = ratio(k)
        Vf, Vt, d = m.V[f], m.V[t], m.th[f] - m.th[t]
        cos, sin = pyo.cos(d), pyo.sin(d)
        pinj[f].append(Vf ** 2 * rho ** 2 * (gs + b.g1) - Vf * Vt * rho * (gs * cos + bs * sin))
        qinj[f].append(-Vf ** 2 * rho ** 2 * (bs + b.b1) - Vf * Vt * rho * (gs * sin - bs * cos))
        pinj[t].append(Vt ** 2 * (gs + b.g2) - Vf * Vt * rho * (gs * cos - bs * sin))
        qinj[t].append(-Vt ** 2 * (bs + b.b2) + Vf * Vt * rho * (gs * sin + bs * cos))

    load_p = loads.assign(node=loads.bus_id.map(rep)).groupby("node").p0.sum().to_dict()
    load_q = loads.assign(node=loads.bus_id.map(rep)).groupby("node").q0.sum().to_dict()
    gens_at = gens.groupby("node").groups
    var_at = shunts.loc[var_ids].groupby("node").groups if var_ids else {}
    slack_set = set(slack_nodes)

    def p_bal(_, i):
        gen = sum(m.P[g] for g in gens_at.get(i, []))
        return gen - load_p.get(i, 0.0) == BASE_MVA * sum(pinj[i])

    def q_bal(_, i):
        gen = sum(m.Q[g] for g in gens_at.get(i, []))
        sh = BASE_MVA * m.V[i] ** 2 * (fixed_b.get(i, 0.0) + sum(m.Bsh[s] for s in var_at.get(i, [])))
        sl = BASE_MVA * m.V[i] ** 2 * (m.s1[i] - m.s2[i]) if i in slack_set else 0.0
        return gen + sh + sl - load_q.get(i, 0.0) == BASE_MVA * sum(qinj[i])

    m.cP = pyo.Constraint(m.N, rule=p_bal)
    m.cQ = pyo.Constraint(m.N, rule=q_bal)

    # ---- objective -----------------------------------------------------------------
    obj = sum(BASE_MVA * (opts.penalty_invest_rea_pos * m.s1[i] + opts.penalty_invest_rea_neg * m.s2[i])
              for i in slack_nodes)
    obj += opts.penalty_active_power * sum(
        a * m.P[g] + (1 - a) * ((m.P[g] - pt[g]) / max(1.0, abs(pt[g]))) ** 2 for g in G)
    obj += opts.penalty_units_reactive * sum(
        (m.Q[g] / max(1.0, abs(qmin[g]), abs(qmax[g]))) ** 2 for g in G)
    if opts.penalty_voltage_target_ratio > 0:
        r = opts.ratio_voltage_target
        obj += opts.penalty_voltage_target_ratio * sum(
            (m.V[i] - ((1 - r) * nodes.at[i, "vmin"] + r * nodes.at[i, "vmax"])) ** 2 for i in node_ids)
    if opts.penalty_transfo_ratio > 0 and T:
        obj += opts.penalty_transfo_ratio * sum((m.R[k] - br.at[k, "t0"]) ** 2 for k in T)
    if opts.penalty_voltage_target_data > 0:
        obj += opts.penalty_voltage_target_data * sum((m.V[i] - nodes.at[i, "v0"]) ** 2 for i in node_ids)
    m.obj = pyo.Objective(expr=obj, sense=pyo.minimize)

    solver = pyo.SolverFactory("ipopt", executable=find_ipopt(opts.ipopt_executable))
    for k, v in opts.ipopt_options.items():
        solver.options[k] = v
    try:
        res = solver.solve(m, load_solutions=False)
    except Exception as exc:  # solver crash / missing executable
        return ReacResult(False, f"error: {exc}")
    tc = res.solver.termination_condition
    ok = tc in (pyo.TerminationCondition.optimal, pyo.TerminationCondition.locallyOptimal) or (
        str(res.solver.message or "").lower().startswith("solved to acceptable"))
    if not ok:
        return ReacResult(False, str(tc))
    m.solutions.load_from(res)
    vm = pd.Series({b: pyo.value(m.V[rep[b]]) for b in bus.index})
    return ReacResult(
        True, str(tc), float(pyo.value(m.obj)),
        float(sum(BASE_MVA * pyo.value(m.s1[i]) for i in slack_nodes)),
        float(sum(BASE_MVA * pyo.value(m.s2[i]) for i in slack_nodes)),
        vm,
        pd.Series({g: pyo.value(m.Q[g]) for g in G}),
        pd.Series({g: pyo.value(m.P[g]) for g in G}),
        pd.Series({s: pyo.value(m.Bsh[s]) * BASE_MVA / vn_of[shunts.at[s, "bus_id"]] ** 2 for s in var_ids}),
        pd.Series({k: pyo.value(m.R[k]) for k in T}, dtype=float),
    )


def apply(n, r: ReacResult) -> None:
    """Write OpenReac-style results into the working variant of ``n``.

    * voltage-regulating generators: target_v = optimal bus voltage (kV),
      target_q = optimal Q
    * all generators: target_p = optimal P. OpenReac leaves target_p alone;
      setting it makes the verification load flow reproduce the optimum
      instead of re-allocating losses with its distributed slack.
    * variable shunts: section_count = section whose susceptance is closest
      to the optimum (OpenReac / PowSyBl rounding)
    * variable transformers: tap = position whose rho is closest to the optimum
    """
    gens = n.get_generators(all_attributes=True).loc[r.gen_q.index]
    vl = n.get_voltage_levels()
    buses = n.get_buses()
    kv = vl.loc[buses.loc[gens.bus_id, "voltage_level_id"], "nominal_v"].to_numpy()
    vreg = gens.voltage_regulator_on.to_numpy()
    ids = list(gens.index[vreg])
    if ids:
        n.update_generators(id=ids, target_v=(r.vm[gens.bus_id].to_numpy() * kv)[vreg],
                            target_q=r.gen_q[ids].to_numpy())
    n.update_generators(id=list(r.gen_p.index), target_p=r.gen_p.to_numpy())
    if r.shunt_b is not None and len(r.shunt_b):
        sec = n.get_non_linear_shunt_compensator_sections()
        counts = []
        for sid, b in r.shunt_b.items():
            bs = np.r_[0.0, sec.loc[sid, "b"].to_numpy()]
            counts.append(int(np.argmin(np.abs(bs - b))))
        n.update_shunt_compensators(id=list(r.shunt_b.index), section_count=counts)
    if r.tap_rho is not None and len(r.tap_rho):
        steps = n.get_ratio_tap_changer_steps()
        taps = []
        for tid, rho in r.tap_rho.items():
            st = steps.loc[tid, "rho"]  # indexed by tap position
            taps.append(int(st.index[np.argmin(np.abs(st.to_numpy() - rho))]))
        n.update_ratio_tap_changers(id=list(r.tap_rho.index), tap=taps)
