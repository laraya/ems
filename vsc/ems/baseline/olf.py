"""OpenLoadFlow (PowSyBl, through pypowsybl) engine for the baseline load flow.

Same hourly inputs and modelling as the pandapower engine
(``ems.baseline.network``) so that the two solvers can be compared:

* network: the IIDM model of ``ems.openreac.iidm`` without tap control. Lines
  between nominal voltages end at an auxiliary bus joined by a 1.0-ratio
  transformer with x = 1e-5 pu, i.e. the ideal KPG transformers (pypowsybl's
  pandapower converter cannot be used: it drops ``impedance`` elements)
* economic dispatch, commitment, hydro / pumped storage, HVDC terminal loads,
  fixed shunts in / switched shunts off as in the pandapower engine
* hydro / PSH regulate the case Vg of the conventional units at the same bus
  (1.0 pu otherwise), as in the pandapower engine
* distributed slack over the committed conventional units in proportion to
  Pmax (hydro / PSH do not participate); OpenLoadFlow keeps it within
  Pmin / Pmax and switches PV <-> PQ at reactive limits itself
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ems.openreac.config import ORConfig
from ems.openreac.dispatch import economic_dispatch
from ems.vsc.dataset import DayProfile, KPGDataset

from .config import BaselineConfig

BASE_VARIANT, WORK_VARIANT = "InitialState", "hour"


@dataclass
class OLFModel:
    ds: KPGDataset
    cfg: BaselineConfig
    net: object = field(init=False)

    def __post_init__(self) -> None:
        import pypowsybl as pp

        from ems.openreac.iidm import build_network, conv_gen_id

        from .config import criterion_limits

        if self.cfg.hvdc_q_mode == "pv":
            raise ValueError("the OpenLoadFlow engine supports hvdc_q_mode 'case' and 'zero' only")
        self.pp = pp
        ds, cfg = self.ds, self.cfg
        orc = ORConfig(data_root=cfg.data_root, year=cfg.year, hydro_q_ratio=cfg.hydro_q_ratio,
                       hvdc_q_mode=cfg.hvdc_q_mode, tap_control=False, aux_transformer_placement="line_voltage")
        n = build_network(ds, orc)
        case = ds.case
        self.kv = case["bus"][:, 9]
        self.vmin, self.vmax = criterion_limits(ds, cfg)
        gb = case["gen"][:, 0].astype(int)
        self.conv_ids = [conv_gen_id(int(g)) for g in ds.gen_ids]
        self.conv_bus = gb
        kv_of = dict(zip(ds.bus_ids, self.kv))
        self.conv_vset_kv = np.array([case["gen"][i, 5] * kv_of[b] for i, b in enumerate(gb)])
        bus_vset = {int(b): float(v) for b, v in zip(gb, case["gen"][:, 5])}
        gc = case["gencost"]
        self.cost_a, self.cost_b = gc[:, 4], gc[:, 5]
        self.pmin, self.pmax = case["gen"][:, 9], case["gen"][:, 8]

        gens = n.get_generators()
        self.hyd_ids = [g for g in gens.index if g[0] in "HP"]
        self.hyd_pos = []
        for g in self.hyd_ids:
            b = int(g[1:])
            i = ds.bus_index[b]
            self.hyd_pos.append((g[0], i, ds.cap_hydro[i] if g[0] == "H" else ds.cap_psh[i]))
        n.update_generators(id=self.hyd_ids,
                            target_v=[bus_vset.get(int(g[1:]), 1.0) * kv_of[int(g[1:])] for g in self.hyd_ids])
        # distribution key: conventional units in proportion to Pmax, hydro / PSH
        # not participating. With PROPORTIONAL_TO_GENERATION_P_MAX OpenLoadFlow
        # uses maxP / droop as participation factor, so the droop must be the
        # same for every unit (droop = Pmax would share the slack equally).
        n.create_extensions("activePowerControl", id=self.conv_ids + self.hyd_ids,
                            participate=[True] * len(self.conv_ids) + [False] * len(self.hyd_ids),
                            droop=[4.0] * (len(self.conv_ids) + len(self.hyd_ids)))
        self.vl_ids = [f"VL{b}" for b in ds.bus_ids]
        self.ref_bus = int(case["bus"][case["bus"][:, 1] == 3, 0][0])
        self.params = pp.loadflow.Parameters(
            use_reactive_limits=cfg.enforce_q_lims, distributed_slack=cfg.distributed_slack,
            balance_type=pp.loadflow.BalanceType.PROPORTIONAL_TO_GENERATION_P_MAX)
        self.net = n

    # ------------------------------------------------------------------
    def set_hour(self, prof: DayProfile, hour: int) -> dict:
        ds, n, h = self.ds, self.net, hour - 1
        n.clone_variant(BASE_VARIANT, WORK_VARIANT, True)
        n.set_working_variant(WORK_VARIANT)
        p_load = prof.demand_p[h] - prof.pv[h] * ds.cap_solar - prof.wind[h] * ds.cap_wind
        n.update_loads(id=[f"L{b}" for b in ds.bus_ids], p0=p_load, q0=prof.demand_q[h])
        p_hyd = np.array([(prof.hydro if k == "H" else prof.psh)[h, i] * c for k, i, c in self.hyd_pos])
        n.update_generators(id=self.hyd_ids, target_p=p_hyd, connected=list(np.abs(p_hyd) > 1e-6))
        on = prof.commitment[h]
        demand = (p_load.sum() - p_hyd.sum()) * (1 + self.cfg.loss_factor)
        ed = economic_dispatch(self.cost_a, self.cost_b, self.pmin, self.pmax, on, demand)
        n.update_generators(id=self.conv_ids, target_p=ed.p, connected=on.tolist(), target_v=self.conv_vset_kv)
        if not self.cfg.distributed_slack:
            # single slack at the reference unit's bus, as in the other engines
            # (OpenLoadFlow would otherwise pick the most meshed bus itself)
            cand = np.flatnonzero(on & (self.conv_bus == self.ref_bus))
            if not len(cand):
                on_idx = np.flatnonzero(on)
                cand = on_idx[[np.argmax(self.pmax[on_idx])]]
            self.params = self.pp.loadflow.Parameters(
                use_reactive_limits=self.cfg.enforce_q_lims, distributed_slack=False,
                provider_parameters={"slackBusSelectionMode": "NAME",
                                     "slackBusesIds": f"VL{int(self.conv_bus[cand[0]])}"})
        return {"dispatch": ed.status, "demand_mw": float(demand), "p_set": ed.p, "online": on}

    def run(self, warm: bool) -> tuple[bool, str]:
        r = self.pp.loadflow.run_ac(self.net, self.params)[0]
        self.status = r.status.name
        # with a single slack OpenLoadFlow leaves the generators at target_p and
        # reports the balance as slack-bus mismatch
        self.slack_mismatch = {x.id: x.active_power_mismatch for x in r.slack_bus_results}
        return r.status.name == "CONVERGED", "olf"

    def results(self, set_info: dict) -> dict:
        n = self.net
        b = n.get_buses().set_index("voltage_level_id")
        vm = b.loc[self.vl_ids, "v_mag"].to_numpy(float) / self.kv
        g = n.get_generators(all_attributes=True)
        g = g[g.connected]
        vl_kv = n.get_voltage_levels().nominal_v
        out = pd.DataFrame({
            "name": g.index, "bus": g.voltage_level_id.str[2:].astype(int).to_numpy(),
            "p_mw_res": -g.p.to_numpy(), "q_mvar_res": -g.q.to_numpy(),
            "vm_pu": (g.target_v / g.voltage_level_id.map(vl_kv)).to_numpy(),
            "min_q": g.min_q.to_numpy(), "max_q": g.max_q.to_numpy(),
            "min_p": g.min_p.to_numpy(), "max_p": g.max_p.to_numpy()}, index=g.index)
        if not self.cfg.distributed_slack:
            # attribute the slack-bus mismatch to the first committed unit there,
            # as pandapower and MATPOWER do
            bus_of = n.get_buses().voltage_level_id
            for bid, mis in self.slack_mismatch.items():
                vl = bus_of.get(bid, bid.rsplit("_", 1)[0])
                at = [u for u in self.conv_ids if u in out.index and g.at[u, "voltage_level_id"] == vl]
                if at:
                    out.loc[at[0], "p_mw_res"] += mis
        q_lim = (((out.q_mvar_res >= out.max_q - 1e-3) | (out.q_mvar_res <= out.min_q + 1e-3))
                 & (out.max_q - out.min_q > 1e-3))
        conv = out.index.isin(self.conv_ids)
        p_out = (out.p_mw_res < out.min_p - 1e-3) | (out.p_mw_res > out.max_p + 1e-3)
        lines = n.get_lines()
        tx = n.get_2_windings_transformers()
        losses = float((lines.p1 + lines.p2).sum() + (tx.p1 + tx.p2).sum())
        return {
            "vm": vm, "gens": out, "q_limited": q_lim, "losses_mw": losses,
            "slack_mw": float(out.loc[conv, "p_mw_res"].sum() - set_info["p_set"].sum()),
            "n_units_p_outside_limits": int((p_out & conv).sum()),
        }
