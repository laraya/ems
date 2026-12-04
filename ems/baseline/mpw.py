"""MATPOWER 8 engine for the baseline load flow (GNU Octave through oct2py).

Same hourly inputs and operating rules as the pandapower engine
(``ems.baseline.network``) and the OpenLoadFlow engine (``ems.baseline.olf``):

* network: the KPG 193 MATPOWER case itself. Lines between nominal voltages
  are ordinary MATPOWER branches (tap ratio 0 = 1), i.e. ideal transformers
* economic dispatch, commitment, hydro / pumped storage (Q = +/- 0.5 x
  capacity, case Vg of the bus), HVDC terminals, fixed shunts as bus Bs
* the outer loops (distributed slack with Pmin / Pmax, PV <-> PQ switching
  with back-switching, reference bus limited too) are written in Octave around
  MATPOWER's ``newtonpf`` (``ems/baseline/matpower/kpg_baseline_pf.m``):
  MATPOWER's own ``runpf`` has no distributed slack and its
  ``pf.enforce_q_lims`` never switches a bus back to PV

Needs GNU Octave, MATPOWER 8.1 (``pip install matpower`` ships the MATPOWER
sources) and ``oct2py``. ``MATPOWER_PATH`` overrides the MATPOWER folder.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from ems.openreac.dispatch import economic_dispatch
from ems.vsc.dataset import DayProfile, KPGDataset

from .config import BaselineConfig, criterion_limits

# MATPOWER column indices (0-based)
BUS_TYPE, PD, QD, BS, VM, VA, BASE_KV = 1, 2, 3, 5, 7, 8, 9
G_BUS, G_PG, G_QG, G_QMAX, G_QMIN, G_VG, G_STATUS, G_PMAX, G_PMIN = 0, 1, 2, 3, 4, 5, 7, 8, 9
REF = 3
M_DIR = Path(__file__).with_name("matpower")


def matpower_root() -> Path:
    if os.environ.get("MATPOWER_PATH"):
        return Path(os.environ["MATPOWER_PATH"])
    import matpower

    return Path(matpower.path_matpower)


def start_octave():
    from oct2py import Oct2Py

    oc = Oct2Py()
    root = matpower_root()
    for d in ("lib", "data", "mips/lib", "mp-opt-model/lib", "mptest/lib", "most/lib"):
        oc.addpath(str(root / d))
    oc.addpath(str(M_DIR))
    oc.eval("warning('off', 'all');")
    return oc


@dataclass
class MatpowerModel:
    ds: KPGDataset
    cfg: BaselineConfig
    oc: object = field(init=False, repr=False)

    def __post_init__(self) -> None:
        ds, cfg = self.ds, self.cfg
        c = ds.case
        if cfg.native and cfg.distributed_slack:
            raise ValueError("MATPOWER's runpf has no distributed slack: use distributed_slack = false with native")
        if not (ds.bus_ids == np.arange(1, ds.n_bus + 1)).all():
            raise ValueError("the MATPOWER engine expects consecutive bus numbers 1..nb")
        self.base = float(c["baseMVA"])
        self.kv = c["bus"][:, BASE_KV]
        self.vmin, self.vmax = criterion_limits(ds, cfg)
        bus = c["bus"].copy()
        bus[:, BS] = 0.0
        for dev in ds.shunts:  # fixed shunts in, switched shunts in their base state (step 0)
            bus[ds.bus_index[dev.bus_id], BS] += dev.steps[0]
        self.bus0 = bus
        self.branch = c["branch"].copy()

        gen = c["gen"][:, :21].copy()
        self.n_conv = len(gen)
        self.conv_bus = gen[:, G_BUS].astype(int)
        self.pmin, self.pmax = gen[:, G_PMIN].copy(), gen[:, G_PMAX].copy()
        gc = c["gencost"]
        self.cost_a, self.cost_b = gc[:, 4], gc[:, 5]
        self.ref_bus = int(bus[bus[:, BUS_TYPE] == REF, 0][0])
        names = [f"G{g}" for g in ds.gen_ids]
        bus_vset = {int(b): float(v) for b, v in zip(self.conv_bus, gen[:, G_VG])}

        def unit(b, p, q, vset, pmax=0.0, pmin=0.0):
            row = np.zeros(21)
            row[[G_BUS, G_PG, G_QMAX, G_QMIN, G_VG, G_STATUS, G_PMAX, G_PMIN]] = [b, p, q, -q, vset, 0, pmax, pmin]
            row[6] = self.base
            return row

        extra, self.hyd_pos = [], []
        for prefix, cap in (("H", ds.cap_hydro), ("P", ds.cap_psh)):
            for i in np.flatnonzero(cap > 0):
                b = int(ds.bus_ids[i])
                extra.append(unit(b, 0.0, cfg.hydro_q_ratio * cap[i], bus_vset.get(b, 1.0), cap[i], -cap[i]))
                names.append(f"{prefix}{b}")
                self.hyd_pos.append((prefix, i, cap[i]))
        self.n_hyd = len(self.hyd_pos)
        self.hvdc_load = np.zeros((ds.n_bus, 2))
        self.n_hvdc = 0
        for k, dc in enumerate(c.get("dcline", np.zeros((0, 17)))):
            if dc[2] <= 0:
                continue
            fb, tb, pf, pt = int(dc[0]), int(dc[1]), float(dc[3]), float(dc[4])
            if cfg.hvdc_q_mode == "pv":
                for name, b, p, v in ((f"DC{k + 1}F", fb, -pf, dc[7]), (f"DC{k + 1}T", tb, pt, dc[8])):
                    row = unit(b, p, abs(p) / 2, bus_vset.get(b, float(v)), p, p)
                    row[G_STATUS] = 1
                    extra.append(row)
                    names.append(name)
                    self.n_hvdc += 1
            else:
                qf = abs(pf) / 2 if cfg.hvdc_q_mode == "case" else 0.0
                qt = abs(pt) / 2 if cfg.hvdc_q_mode == "case" else 0.0
                self.hvdc_load[ds.bus_index[fb]] += [pf, -qf]
                self.hvdc_load[ds.bus_index[tb]] += [-pt, -qt]
        self.gen0 = np.vstack([gen] + extra) if extra else gen
        self.names = np.array(names)
        self.gen_bus = self.gen0[:, G_BUS].astype(int)
        self.opt = {"tol": cfg.tolerance_mva / self.base, "max_it": float(cfg.max_iteration), "max_outer": 60.0,
                    "slack_tol_mw": 1e-4, "enforce_q": float(cfg.enforce_q_lims),
                    "dist_slack": float(cfg.distributed_slack), "max_back": 3.0}
        self.V = None
        self.oc = start_octave()

    # ------------------------------------------------------------------
    def set_hour(self, prof: DayProfile, hour: int) -> dict:
        ds, h = self.ds, hour - 1
        bus = self.bus0.copy()
        p_load = prof.demand_p[h] - prof.pv[h] * ds.cap_solar - prof.wind[h] * ds.cap_wind
        bus[:, PD] = p_load + self.hvdc_load[:, 0]
        bus[:, QD] = prof.demand_q[h] + self.hvdc_load[:, 1]
        gen = self.gen0.copy()
        p_hyd = np.array([(prof.hydro if k == "H" else prof.psh)[h, i] * c for k, i, c in self.hyd_pos])
        hs = slice(self.n_conv, self.n_conv + self.n_hyd)
        gen[hs, G_PG] = p_hyd
        gen[hs, G_STATUS] = np.abs(p_hyd) > 1e-6
        on = prof.commitment[h]
        demand = (p_load.sum() - p_hyd.sum()) * (1 + self.cfg.loss_factor)
        ed = economic_dispatch(self.cost_a, self.cost_b, self.pmin, self.pmax, on, demand)
        gen[: self.n_conv, G_PG] = ed.p
        gen[: self.n_conv, G_STATUS] = on
        w = np.zeros(len(gen))
        if self.cfg.distributed_slack:
            w[: self.n_conv] = np.where(on, self.pmax, 0.0)
        cand = np.flatnonzero(on & (self.conv_bus == self.ref_bus))
        if not len(cand):
            on_idx = np.flatnonzero(on)
            cand = on_idx[[np.argmax(self.pmax[on_idx])]]
        self.mpc = {"version": "2", "baseMVA": self.base, "bus": bus, "gen": gen, "branch": self.branch}
        self.w, self.ref_gen, self.on_gen = w, int(cand[0]) + 1, gen[:, G_STATUS] > 0
        return {"dispatch": ed.status, "demand_mw": float(demand), "p_set": ed.p, "online": on}

    def _solve(self, V0):
        if self.cfg.native:  # MATPOWER's own runpf (single slack, pf.enforce_q_lims)
            return self.oc.feval("kpg_native_pf", self.mpc, float(self.ref_gen),
                                 np.zeros((0, 1)) if V0 is None else V0.reshape(-1, 1), self.opt)
        return self.oc.feval("kpg_baseline_pf", self.mpc, self.w.reshape(-1, 1), float(self.ref_gen),
                             np.zeros((0, 1)) if V0 is None else V0.reshape(-1, 1), self.opt)

    def run(self, warm: bool) -> tuple[bool, str]:
        tries = (["results"] if warm and self.V is not None else []) + ["flat"]
        for init in tries:
            r = self._solve(self.V if init == "results" else None)
            if bool(r["success"]):
                self.r = r
                self.V = np.asarray(r["V"]).ravel()
                return True, init
        self.V = None
        return False, "failed"

    def results(self, set_info: dict) -> dict:
        r, gen = self.r, self.mpc["gen"]
        vm = np.abs(self.V)
        on = self.on_gen
        g = pd.DataFrame({
            "name": self.names[on], "bus": self.gen_bus[on],
            "p_mw_res": np.asarray(r["Pg"]).ravel()[on], "q_mvar_res": np.asarray(r["Qg"]).ravel()[on],
            "vm_pu": gen[on, G_VG], "min_q_mvar": gen[on, G_QMIN], "max_q_mvar": gen[on, G_QMAX],
            "min_p_mw": gen[on, G_PMIN], "max_p_mw": gen[on, G_PMAX]}, index=np.flatnonzero(on))
        if self.cfg.native:
            q_lim = (((g.q_mvar_res >= g.max_q_mvar - 1e-3) | (g.q_mvar_res <= g.min_q_mvar + 1e-3))
                     & (g.max_q_mvar - g.min_q_mvar > 1e-3))
        else:
            q_lim = pd.Series(np.asarray(r["qmode"]).ravel()[on] != 0, index=g.index)
        conv = g.index < self.n_conv
        p_out = (g.p_mw_res < g.min_p_mw - 1e-3) | (g.p_mw_res > g.max_p_mw + 1e-3)
        return {
            "vm": vm, "gens": g, "q_limited": q_lim, "losses_mw": float(r["losses_mw"]),
            "slack_mw": float(g.loc[conv, "p_mw_res"].sum() - set_info["p_set"].sum()),
            "n_units_p_outside_limits": int((p_out & conv).sum()),
            "ref_gen": str(self.names[int(r["ref_gen"]) - 1]),
        }
