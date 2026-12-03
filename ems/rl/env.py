"""Gymnasium environment: discrete voltage control of KPG 193.

One episode is one day (24 steps, one per hour). At each step the agent moves
every controlled device by -1 / 0 / +1 step (switched shunt sections, OLTC
taps, and - by default - one generator voltage set-point per KPG area); the
hour's load, unit commitment, dispatch and hydro output come from
the KPG 193 profiles. The AC load flow (OpenLoadFlow, reactive limits and
distributed slack on) gives losses and voltages for the reward.

Observation (float32):
    net active / reactive load per bus (193 + 193, /1000 MW)
    bus voltages measured in the previous hour ((V-1)*10, 193)
    device positions scaled to [-1, 1] and remaining daily operations [0, 1]
    hour of day (sin, cos)

Action: MultiDiscrete([3] * n_devices), 0 = step down, 1 = hold, 2 = step up.
``action_masks()`` forbids moves beyond the end positions and moves of devices
whose daily operation budget is used up (for MaskablePPO). Without masking
such moves are ignored (hold).

Reward (MW-equivalent, see RLConfig):
    -(P_loss + c_shunt*ops_shunt + c_tap*ops_tap + c_gv*ops_gen_v + c_V*sum viol[%] + c_Q*n_Qlim) / scale
"""

from __future__ import annotations

import gymnasium as gym
import numpy as np
from gymnasium import spaces

from ems.openreac.config import ORConfig
from ems.openreac.runner import HourlyModel
from ems.vsc.dataset import HOURS, KPGDataset

from .config import RLConfig


class KPGVoltageEnv(gym.Env):
    metadata = {"render_modes": []}

    def __init__(self, cfg: RLConfig, days: list[int] | None = None, model: HourlyModel | None = None):
        super().__init__()
        self.cfg = cfg
        if model is None:
            orc = ORConfig(data_root=cfg.data_root, year=cfg.year, mode="baseline", tap_control=True,
                           aux_transformer_placement=cfg.aux_transformer_placement)
            model = HourlyModel(KPGDataset(orc.year_root, orc.year), orc)
        self.m = m = model
        self.ds = m.ds
        self.days = list(days or range(1, self.ds.n_days + 1))

        # ---- devices ----------------------------------------------------------
        self.shunt_ids = list(m.switched) if cfg.control_shunts else []
        self.shunt_npos = np.array([len(d.steps) for d in self.ds.switched_shunts], int)
        missing = set(cfg.taps) - set(m.taps)
        if missing:
            raise ValueError(f"unknown transformers: {sorted(missing)}")
        self.tap_ids = list(cfg.taps)
        self.tap_idx = np.array([m.taps.index(t) for t in self.tap_ids], int)
        self.n_shunt, self.n_tap = len(self.shunt_ids), len(self.tap_ids)

        # generator set-point areas
        gens = m.n.get_generators()
        vl = m.n.get_voltage_levels()
        self.all_gen_ids = list(gens.index)
        self.gen_kv = vl.loc[gens.voltage_level_id, "nominal_v"].to_numpy()
        gen_bus = gens.voltage_level_id.str[2:].astype(int).to_numpy()
        gen_area = self.ds.bus_meta.loc[gen_bus, "area"].to_numpy(int)
        self.areas = sorted(set(gen_area)) if cfg.gen_vset_control else []
        self.gen_area_idx = np.array([self.areas.index(a) for a in gen_area]) if self.areas else None
        self.bus_area = self.ds.bus_meta.loc[self.ds.bus_ids, "area"].to_numpy(int)
        self.n_area = len(self.areas)
        self.gv_levels = np.round(np.arange(cfg.gen_v_min, cfg.gen_v_max + 1e-9, cfg.gen_v_step), 6)
        gv0 = int(np.argmin(np.abs(self.gv_levels - cfg.gen_v_init)))

        self.n_dev = self.n_shunt + self.n_tap + self.n_area
        self.npos = np.r_[self.shunt_npos[: self.n_shunt], np.full(self.n_tap, m.cfg.tap_positions),
                          np.full(self.n_area, len(self.gv_levels))]
        self.budget = np.r_[np.full(self.n_shunt, cfg.max_shunt_ops_per_day),
                            np.full(self.n_tap, cfg.max_tap_ops_per_day),
                            np.full(self.n_area, cfg.max_gen_v_ops_per_day)]
        self.init_pos = np.r_[np.zeros(self.n_shunt, int), np.full(self.n_tap, m.tap_neutral),
                              np.full(self.n_area, gv0)]
        self.sl_tap = slice(self.n_shunt, self.n_shunt + self.n_tap)
        self.sl_area = slice(self.n_shunt + self.n_tap, self.n_dev)

        nb = self.ds.n_bus
        self.obs_dim = 3 * nb + 2 * self.n_dev + 2
        self.observation_space = spaces.Box(-np.inf, np.inf, (self.obs_dim,), np.float32)
        self.action_space = spaces.MultiDiscrete([3] * self.n_dev)

        # fixed generator voltage set-points (used when gen_vset_control is off)
        kv = self.gen_kv
        if cfg.gen_vset == "case":
            conv = {g: v for g, v in zip(m.conv_ids, m.conv_vset)}
            self.gen_target_v = np.array([conv.get(g, kv[i]) for i, g in enumerate(self.all_gen_ids)])
        else:
            self.gen_target_v = float(cfg.gen_vset) * kv

        self.vmin = np.r_[np.full(nb, cfg.band_vmin), np.full(len(m.aux_vl), cfg.band_vmin)]
        self.vmax = np.r_[np.full(nb, cfg.band_vmax), np.full(len(m.aux_vl), cfg.band_vmax)]
        self.day = self.days[0]
        self.prof = None
        self.h = 1
        self.pos = self.init_pos.copy()
        self.ops_left = self.budget.copy()
        self.v_prev = np.ones(nb)

    # ------------------------------------------------------------------
    def _net_load(self, h: int) -> tuple[np.ndarray, np.ndarray]:
        p, ds = self.prof, self.ds
        i = h - 1
        pn = (p.demand_p[i] - p.pv[i] * ds.cap_solar - p.wind[i] * ds.cap_wind
              - p.hydro[i] * ds.cap_hydro - p.psh[i] * ds.cap_psh)
        return pn, p.demand_q[i]

    def _obs(self) -> np.ndarray:
        h = min(self.h, HOURS)
        pn, qn = self._net_load(h)
        pos = 2 * self.pos / np.maximum(self.npos - 1, 1) - 1
        ang = 2 * np.pi * (h - 1) / HOURS
        return np.concatenate([pn / 1000, qn / 1000, (self.v_prev - 1) * 10, pos,
                               self.ops_left / np.maximum(self.budget, 1),
                               [np.sin(ang), np.cos(ang)]]).astype(np.float32)

    def _full_positions(self) -> tuple[list[int], list[int]]:
        m = self.m
        secs = np.zeros(len(m.switched), int)
        secs[: self.n_shunt] = self.pos[: self.n_shunt]
        taps = np.full(len(m.taps), m.tap_neutral, int)
        taps[self.tap_idx] = self.pos[self.sl_tap]
        return secs.tolist(), taps.tolist()

    def area_vset(self) -> np.ndarray:
        return self.gv_levels[self.pos[self.sl_area]]

    def _simulate(self) -> dict:
        m = self.m
        secs, taps = self._full_positions()
        m.set_hour(self.prof, self.h, secs, taps)
        if self.n_area:
            target = self.area_vset()[self.gen_area_idx] * self.gen_kv
        else:
            target = self.gen_target_v
        m.n.update_generators(id=self.all_gen_ids, target_v=target)
        return m.loadflow()

    def action_masks(self) -> np.ndarray:
        down = (self.pos > 0) & (self.ops_left > 0)
        up = (self.pos < self.npos - 1) & (self.ops_left > 0)
        return np.stack([down, np.ones(self.n_dev, bool), up], axis=1).ravel()

    # ------------------------------------------------------------------
    def reset(self, *, seed=None, options=None):
        super().reset(seed=seed)
        options = options or {}
        self.day = int(options["day"]) if "day" in options else int(self.np_random.choice(self.days))
        self.prof = self.ds.day(self.day)
        self.h = 1
        self.pos = np.asarray(options.get("positions", self.init_pos), int).copy()
        self.ops_left = self.budget.copy()
        lf = self._simulate()  # measurement before the first decision
        self.v_prev = lf["vm"] if lf["status"] == "CONVERGED" else np.ones(self.ds.n_bus)
        return self._obs(), {"day": self.day}

    def step(self, action):
        cfg = self.cfg
        move = np.asarray(action, int) - 1
        allowed = self.action_masks().reshape(self.n_dev, 3)
        move = np.where(allowed[np.arange(self.n_dev), move + 1], move, 0)
        self.pos = self.pos + move
        moved = move != 0
        self.ops_left = self.ops_left - moved
        ops_sh = int(moved[: self.n_shunt].sum())
        ops_tap = int(moved[self.sl_tap].sum())
        ops_gv = int(moved[self.sl_area].sum())

        lf = self._simulate()
        info = {"day": self.day, "hour": self.h, "ops_shunt": ops_sh, "ops_tap": ops_tap, "ops_gen_v": ops_gv,
                "positions": self.pos.copy(), "status": lf["status"]}
        if lf["status"] != "CONVERGED":
            info.update(loss_mw=np.nan, viol_pct=np.nan, n_qlim=0)
            self.h += 1
            return self._obs(), -cfg.nonconvergence_penalty, True, False, info
        v = np.r_[lf["vm"], lf["vm_aux"]]
        viol = np.maximum(0, v - self.vmax) + np.maximum(0, self.vmin - v)
        viol_pct = float(viol.sum() * 100)
        n_q = int(lf["q_limited"].sum())
        loss = float(lf["losses_mw"])
        cost = (loss + cfg.c_shunt_op * ops_sh + cfg.c_tap_op * ops_tap + cfg.c_gen_v_op * ops_gv
                + cfg.c_voltage * viol_pct + cfg.c_qlimit * n_q)
        nb = self.ds.n_bus  # main (KPG) buses first, auxiliary transformer buses after
        over = viol > cfg.viol_count_tol
        info.update(loss_mw=loss, viol_pct=viol_pct, n_qlim=n_q, vmin=float(v.min()), vmax=float(v.max()),
                    n_viol=int(over.sum()), n_viol_main=int(over[:nb].sum()),
                    viol_pct_main=float(viol[:nb].sum() * 100), cost_mw=cost)
        self.v_prev = lf["vm"]
        self.h += 1
        terminated = self.h > HOURS
        return self._obs(), -cost / cfg.reward_scale, terminated, False, info
