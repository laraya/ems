"""pandapower model of KPG 193 for the hourly baseline load flow.

The network reproduces the MATPOWER case in per unit:

* one pandapower bus per KPG bus (index = KPG bus id, ``vn_kv`` = baseKV)
* branches between buses of the same nominal voltage -> ``line`` (1 km, the
  per-unit r / x / b converted to ohm and nF on that voltage)
* branches between buses of different nominal voltage (346 in 2025; KPG 193
  lumps each substation into one bus and leaves its transformers out, i.e.
  they are ideal) -> ``impedance`` with the per-unit r / x on the system base
  and the line charging b/2 as from / to shunt susceptance. This is the
  MATPOWER branch model with tap ratio 1 and no transformer impedance.
* one load per bus = demand - solar - wind (``L<bus>``); the HVDC links as
  fixed terminal loads (``DC<k>F`` / ``DC<k>T``) or, with ``hvdc_q_mode =
  "pv"``, as voltage-regulating terminal generators
* conventional units ``G<gen_id>`` (case Vg, Qmin / Qmax, Pmin / Pmax), hydro
  ``H<bus>`` and pumped storage ``P<bus>`` (fixed P, Q = +/- hydro_q_ratio x
  capacity)
* fixed shunts in service (``step_0_mvar``), switched shunts in their base
  state (step 0 = off) - no voltage control
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandapower as pp
import pandas as pd

from ems.openreac.dispatch import economic_dispatch
from ems.vsc.dataset import DayProfile, KPGDataset

from .config import BaselineConfig, criterion_limits

# MATPOWER column indices
BUS_I, BUS_TYPE, PD, QD, VM, BASE_KV = 0, 1, 2, 3, 7, 9
F_BUS, T_BUS, BR_R, BR_X, BR_B, RATE_A, BR_STATUS = 0, 1, 2, 3, 4, 5, 10
G_BUS, G_PG, G_QMAX, G_QMIN, G_VG, G_STATUS, G_PMAX, G_PMIN = 0, 1, 3, 4, 5, 7, 8, 9
REF = 3
F_HZ = 60.0


@dataclass
class BaselineModel:
    ds: KPGDataset
    cfg: BaselineConfig
    net: pp.pandapowerNet = field(init=False)

    def __post_init__(self) -> None:
        self._build()

    # ------------------------------------------------------------------
    def _build(self) -> None:
        ds, cfg = self.ds, self.cfg
        case = ds.case
        base = float(case["baseMVA"])
        bus, gen, branch = case["bus"], case["gen"], case["branch"]
        kv = bus[:, BASE_KV]
        self.kv = kv
        self.vmin, self.vmax = criterion_limits(ds, cfg)
        net = pp.create_empty_network(name=f"kpg193_{ds.year}", f_hz=F_HZ, sn_mva=base)

        names = ds.bus_meta.reindex(ds.bus_ids)["name_English"].fillna("").astype(str).tolist()
        pp.create_buses(net, ds.n_bus, vn_kv=kv, name=names, index=ds.bus_ids,
                        min_vm_pu=self.vmin, max_vm_pu=self.vmax)

        # ---- branches ------------------------------------------------------
        br = branch[branch[:, BR_STATUS] > 0]
        f, t = br[:, F_BUS].astype(int), br[:, T_BUS].astype(int)
        kv_of = dict(zip(ds.bus_ids, kv))
        kf = np.array([kv_of[b] for b in f])
        kt = np.array([kv_of[b] for b in t])
        same = kf == kt
        zb = kf[same] ** 2 / base
        b_siemens = br[same, BR_B] / zb
        rate = br[same, RATE_A]
        pp.create_lines_from_parameters(
            net, f[same], t[same], length_km=1.0,
            r_ohm_per_km=br[same, BR_R] * zb, x_ohm_per_km=br[same, BR_X] * zb,
            c_nf_per_km=b_siemens / (2 * np.pi * F_HZ) * 1e9,
            max_i_ka=np.where(rate > 0, rate / (np.sqrt(3) * kf[same]), 99.0),
            name=[f"BR{k + 1}" for k in np.flatnonzero(branch[:, BR_STATUS] > 0)[same]])
        for k in np.flatnonzero(~same):
            r, x, b = br[k, BR_R], br[k, BR_X], br[k, BR_B]
            pp.create_impedance(net, int(f[k]), int(t[k]), rft_pu=r, xft_pu=x, rtf_pu=r, xtf_pu=x,
                                sn_mva=base, gf_pu=0.0, bf_pu=b / 2, gt_pu=0.0, bt_pu=b / 2,
                                name=f"BR{np.flatnonzero(branch[:, BR_STATUS] > 0)[k] + 1}")

        # ---- loads ---------------------------------------------------------
        self.load_idx = pp.create_loads(net, ds.bus_ids, p_mw=bus[:, PD], q_mvar=bus[:, QD],
                                        name=[f"L{b}" for b in ds.bus_ids])

        # ---- conventional units ----------------------------------------------
        gb = gen[:, G_BUS].astype(int)
        self.conv_bus = gb
        self.conv_vg = gen[:, G_VG].copy()
        self.pmin, self.pmax = gen[:, G_PMIN].copy(), gen[:, G_PMAX].copy()
        gc = case["gencost"]
        self.cost_a, self.cost_b = gc[:, 4], gc[:, 5]
        self.conv_idx = pp.create_gens(
            net, gb, p_mw=gen[:, G_PG], vm_pu=gen[:, G_VG], min_q_mvar=gen[:, G_QMIN],
            max_q_mvar=gen[:, G_QMAX], min_p_mw=self.pmin, max_p_mw=self.pmax,
            name=[f"G{g}" for g in ds.gen_ids], type=list(ds.gen_types),
            in_service=gen[:, G_STATUS] > 0, slack_weight=0.0)
        # bus voltage set-point used by any other regulating device at that bus
        bus_vset = {int(b): float(v) for b, v in zip(gb, gen[:, G_VG])}
        self.ref_bus = int(bus[bus[:, BUS_TYPE] == REF, BUS_I][0])

        # ---- hydro / pumped storage -------------------------------------------
        self.hyd_idx, self.hyd_pos, self.hyd_cap = [], [], []
        for prefix, cap in (("H", ds.cap_hydro), ("P", ds.cap_psh)):
            for i in np.flatnonzero(cap > 0):
                b = int(ds.bus_ids[i])
                q = cfg.hydro_q_ratio * cap[i]
                idx = pp.create_gen(net, b, p_mw=0.0, vm_pu=bus_vset.get(b, 1.0), min_q_mvar=-q, max_q_mvar=q,
                                    name=f"{prefix}{b}", type="hydro" if prefix == "H" else "psh",
                                    in_service=False, slack_weight=0.0)
                self.hyd_idx.append(idx)
                self.hyd_pos.append((prefix, i))
                self.hyd_cap.append(cap[i])

        # ---- HVDC ---------------------------------------------------------------
        self.hvdc_gen_idx = []
        for k, dc in enumerate(case.get("dcline", np.zeros((0, 17)))):
            if dc[2] <= 0:
                continue
            fb, tb, pf, pt = int(dc[0]), int(dc[1]), float(dc[3]), float(dc[4])
            if cfg.hvdc_q_mode == "pv":
                for name, b, p, v in ((f"DC{k + 1}F", fb, -pf, dc[7]), (f"DC{k + 1}T", tb, pt, dc[8])):
                    q = abs(p) / 2
                    self.hvdc_gen_idx.append(pp.create_gen(
                        net, b, p_mw=p, vm_pu=bus_vset.get(b, float(v)), min_q_mvar=-q, max_q_mvar=q,
                        name=name, type="hvdc", slack_weight=0.0))
            else:
                qf = abs(pf) / 2 if cfg.hvdc_q_mode == "case" else 0.0
                qt = abs(pt) / 2 if cfg.hvdc_q_mode == "case" else 0.0
                pp.create_load(net, fb, p_mw=pf, q_mvar=-qf, name=f"DC{k + 1}F", type="hvdc")
                pp.create_load(net, tb, p_mw=-pt, q_mvar=-qt, name=f"DC{k + 1}T", type="hvdc")

        # ---- shunts: fixed in service, switched in base state (off) -------------
        for dev in ds.shunts:
            pp.create_shunt(net, dev.bus_id, q_mvar=-dev.steps[0], p_mw=0.0, vn_kv=kv_of[dev.bus_id],
                            name=f"SH{dev.bus_id}", type="fixed" if dev.fixed else "switched")
        # Mirror PQ injections: a unit whose bus reaches its reactive limit is
        # switched out and replaced by its mirror static generator (P and Q fixed).
        self.mirror_idx = pp.create_sgens(net, net.gen.bus.to_numpy(), p_mw=0.0, q_mvar=0.0, in_service=False,
                                          name=["PQ_" + n for n in net.gen.name])
        self.mirror_of = dict(zip(net.gen.index, self.mirror_idx))
        self.hvdc_gen_idx = list(self.hvdc_gen_idx)
        self.net = net

    # ------------------------------------------------------------------
    def set_hour(self, prof: DayProfile, hour: int) -> dict:
        """Load the hourly inputs: net load, hydro / PSH, commitment and economic dispatch."""
        ds, net, h = self.ds, self.net, hour - 1
        p_load = prof.demand_p[h] - prof.pv[h] * ds.cap_solar - prof.wind[h] * ds.cap_wind
        net.load.loc[self.load_idx, "p_mw"] = p_load
        net.load.loc[self.load_idx, "q_mvar"] = prof.demand_q[h]

        p_hyd = np.array([(prof.hydro if k == "H" else prof.psh)[h, i] * c
                          for (k, i), c in zip(self.hyd_pos, self.hyd_cap)])
        net.gen.loc[self.hyd_idx, "p_mw"] = p_hyd
        net.gen.loc[self.hyd_idx, "in_service"] = np.abs(p_hyd) > 1e-6
        if self.hvdc_gen_idx:
            net.gen.loc[self.hvdc_gen_idx, "in_service"] = True

        on = prof.commitment[h]
        demand = (p_load.sum() - p_hyd.sum()) * (1 + self.cfg.loss_factor)
        ed = economic_dispatch(self.cost_a, self.cost_b, self.pmin, self.pmax, on, demand)
        net.gen.loc[self.conv_idx, "p_mw"] = ed.p
        net.gen.loc[self.conv_idx, "in_service"] = on
        net.gen.loc[self.conv_idx, "vm_pu"] = self.conv_vg

        # reference unit: a committed unit at the case reference bus, else the
        # committed unit with the largest Pmax
        net.gen["slack"] = False
        cand = np.flatnonzero(on & (self.conv_bus == self.ref_bus))
        if not len(cand):
            on_idx = np.flatnonzero(on)
            cand = on_idx[[np.argmax(self.pmax[on_idx])]]
        self.slack_gen = self.slack_gen0 = int(self.conv_idx[cand[0]])
        net.gen.loc[self.slack_gen, "slack"] = True
        net.gen["slack_weight"] = 0.0
        if self.cfg.distributed_slack:
            net.gen.loc[self.conv_idx, "slack_weight"] = np.where(on, self.pmax, 0.0)
        # units committed / producing this hour, and their starting state
        self.online = net.gen.index[net.gen.in_service.to_numpy(bool)]
        self.start = net.gen.loc[self.online, ["p_mw", "slack_weight"]].copy()
        return {"dispatch": ed.status, "demand_mw": float(demand), "p_set": ed.p, "online": on}

    # ------------------------------------------------------------------
    def _runpp(self, init: str) -> None:
        pp.runpp(self.net, algorithm="nr", init=init, calculate_voltage_angles=True,
                 enforce_q_lims=False, distributed_slack=self.cfg.distributed_slack,
                 max_iteration=self.cfg.max_iteration, tolerance_mva=self.cfg.tolerance_mva,
                 numba=True, check_connectivity=True)

    def _reset_modes(self) -> None:
        net = self.net
        net.sgen.loc[self.mirror_idx, "in_service"] = False
        net.gen.loc[self.online, "in_service"] = True
        net.gen.loc[self.online, ["p_mw", "slack_weight"]] = self.start.to_numpy()
        net.gen["slack"] = False
        net.gen.at[self.slack_gen0, "slack"] = True
        self.slack_gen = self.slack_gen0
        # reactive-limit state per regulated bus: 0 = PV, +1 = at Qmax, -1 = at Qmin
        self.qmode: dict[int, int] = {}
        self.back_switches: dict[int, int] = {}

    def _p_limit_step(self) -> bool:
        """Keep the distributed slack within Pmin / Pmax.

        pandapower shares the slack by fixed weights and ignores active-power
        limits; OpenLoadFlow (ems.openreac baseline) does not. Units pushed
        past a limit are fixed at it (weight 0). When every unit would be
        fixed (e.g. sum Pmin > load), the solution is kept and reported through
        ``n_units_p_outside_limits``."""
        net = self.net
        idx = [g for g in self.conv_idx if net.gen.at[g, "in_service"]]
        if not idx:
            return False
        p = net.res_gen.loc[idx, "p_mw"].to_numpy(float)
        w = net.gen.loc[idx, "slack_weight"].to_numpy(float)
        pos = np.searchsorted(self.conv_idx, idx)
        pmin, pmax = self.pmin[pos], self.pmax[pos]
        hi = (p > pmax + 1e-3) & (w > 0)
        lo = (p < pmin - 1e-3) & (w > 0)
        fix = hi | lo
        if not fix.any() or not (w > 0)[~fix].any():
            return False
        p_set = net.gen.loc[idx, "p_mw"].to_numpy(float)
        p_set[hi], p_set[lo] = pmax[hi], pmin[lo]
        w[fix] = 0.0
        net.gen.loc[idx, "p_mw"] = p_set
        net.gen.loc[idx, "slack_weight"] = w
        return True

    def _q_limit_step(self, max_back_switches: int = 3) -> bool:
        """One round of PV <-> PQ switching on the regulated buses.

        A bus whose units together exceed their reactive limits becomes PQ with
        every unit at that limit (PV -> PQ). A PQ bus returns to PV when its
        voltage is on the side where the units would move back inside their
        limits: at Qmax with V > set-point, at Qmin with V < set-point
        (PQ -> PV, as OpenLoadFlow does; pandapower's ``enforce_q_lims`` only
        switches PV -> PQ). A bus that has switched back ``max_back_switches``
        times stays PQ.

        With a distributed slack the angle-reference bus is limited like any
        other (as in OpenLoadFlow): when it becomes PQ the reference moves to
        the remaining PV unit with the largest Pmax. With a single slack the
        reference bus keeps its voltage."""
        net = self.net
        gen = net.gen.loc[self.online]
        slack_bus = int(net.gen.at[self.slack_gen, "bus"])
        vm = net.res_bus.vm_pu
        changed = False
        for b, grp in gen.groupby("bus"):
            b = int(b)
            if b == slack_bus and not self.cfg.distributed_slack:
                continue
            mode = self.qmode.get(b, 0)
            vset = float(grp.vm_pu.iloc[0])
            if mode == 0:
                q = float(net.res_gen.loc[grp.index, "q_mvar"].sum())
                qmax, qmin = float(grp.max_q_mvar.sum()), float(grp.min_q_mvar.sum())
                new = 1 if q > qmax + 1e-4 else (-1 if q < qmin - 1e-4 else 0)
                if new and b == int(net.gen.at[self.slack_gen, "bus"]) and not self._move_reference(b):
                    continue  # no other PV unit left to hold the angle reference
                if new:
                    self._to_pq(grp.index, new)
                    self.qmode[b] = new
                    changed = True
            else:
                v = float(vm.at[b])
                back = (mode == 1 and v > vset + 1e-6) or (mode == -1 and v < vset - 1e-6)
                if back and self.back_switches.get(b, 0) < max_back_switches:
                    self._to_pv(grp.index)
                    self.qmode[b] = 0
                    self.back_switches[b] = self.back_switches.get(b, 0) + 1
                    changed = True
        return changed

    def _move_reference(self, bus: int) -> bool:
        """Give the angle reference to the PV conventional unit with the largest
        Pmax outside ``bus``; False if there is none."""
        net = self.net
        cand = [g for g in self.conv_idx if net.gen.at[g, "in_service"] and int(net.gen.at[g, "bus"]) != bus]
        if not cand:
            return False
        new = cand[int(np.argmax(self.pmax[np.searchsorted(self.conv_idx, cand)]))]
        net.gen["slack"] = False
        net.gen.at[new, "slack"] = True
        self.slack_gen = int(new)
        return True

    def _to_pq(self, gens, side: int) -> None:
        net = self.net
        for g in gens:
            m = self.mirror_of[g]
            p = float(net.res_gen.at[g, "p_mw"])
            if g in self.conv_idx:
                k = int(np.searchsorted(self.conv_idx, g))
                p = float(np.clip(p, self.pmin[k], self.pmax[k]))
            net.sgen.loc[m, ["p_mw", "q_mvar", "in_service"]] = [
                p, float(net.gen.at[g, "max_q_mvar" if side > 0 else "min_q_mvar"]), True]
            net.gen.at[g, "in_service"] = False

    def _to_pv(self, gens) -> None:
        net = self.net
        for g in gens:
            m = self.mirror_of[g]
            net.gen.at[g, "p_mw"] = float(net.sgen.at[m, "p_mw"])
            net.gen.at[g, "in_service"] = True
            net.sgen.at[m, "in_service"] = False

    def run(self, warm: bool, max_outer: int = 60) -> tuple[bool, str]:
        """AC Newton-Raphson load flow with outer loops for active-power limits
        of the distributed slack and reactive limits (PV <-> PQ). Tries a warm
        start first, then DC and flat starts."""
        inits = (["results"] if warm else []) + ["dc", "flat"]
        if self.cfg.native:  # pandapower's own reactive limits and slack, no outer loops
            for init in inits:
                self._reset_modes()
                try:
                    pp.runpp(self.net, algorithm="nr", init=init, calculate_voltage_angles=True,
                             enforce_q_lims=self.cfg.enforce_q_lims, distributed_slack=self.cfg.distributed_slack,
                             max_iteration=self.cfg.max_iteration, tolerance_mva=self.cfg.tolerance_mva,
                             numba=True, check_connectivity=True)
                    return True, init
                except pp.LoadflowNotConverged:
                    continue
            return False, "failed"
        for init in inits:
            self._reset_modes()
            try:
                self._runpp(init)
                for _ in range(max_outer):
                    changed = self.cfg.distributed_slack and self._p_limit_step()
                    if self.cfg.enforce_q_lims:
                        changed = self._q_limit_step() or changed
                    if not changed:
                        return True, init
                    self._runpp("results")
            except pp.LoadflowNotConverged:
                continue
        return False, "failed"

    def results(self, set_info: dict) -> dict:
        net, ds = self.net, self.ds
        vm = net.res_bus.loc[ds.bus_ids, "vm_pu"].to_numpy(float)
        g = net.gen.loc[self.online].copy()
        pv = g.in_service.to_numpy(bool)
        mirrors = [self.mirror_of[i] for i in g.index]
        g["p_mw_res"] = np.where(pv, net.res_gen.loc[g.index, "p_mw"], net.res_sgen.loc[mirrors, "p_mw"])
        g["q_mvar_res"] = np.where(pv, net.res_gen.loc[g.index, "q_mvar"], net.res_sgen.loc[mirrors, "q_mvar"])
        q_lim = pd.Series(~pv, index=g.index)
        if self.cfg.native:  # no mirror units: a unit is limited when its Q sits at a limit
            q_lim = (((g.q_mvar_res >= g.max_q_mvar - 1e-3) | (g.q_mvar_res <= g.min_q_mvar + 1e-3))
                     & (g.max_q_mvar - g.min_q_mvar > 1e-3))
        conv = g.index.isin(self.conv_idx)
        p_out = (g.p_mw_res < g.min_p_mw - 1e-3) | (g.p_mw_res > g.max_p_mw + 1e-3)
        losses = float(net.res_line.pl_mw.sum() + net.res_impedance.pl_mw.sum())
        return {
            "vm": vm, "gens": g, "q_limited": q_lim,
            "losses_mw": losses,
            "slack_mw": float(g.loc[conv, "p_mw_res"].sum() - set_info["p_set"].sum()),
            "n_units_p_outside_limits": int((p_out & conv).sum()),
        }
