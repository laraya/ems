"""Reference policies for the voltage-control environment."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from .env import KPGVoltageEnv


class NoOpPolicy:
    """Never operates: shunts out, taps neutral, area set-points at gen_v_init
    (generators still regulate to them)."""

    name = "no_op"

    def __call__(self, env: KPGVoltageEnv, obs) -> np.ndarray:
        return np.ones(env.n_dev, int)


class RulePolicy:
    """Conventional local dead-band control.

    Each device looks at the voltage of its own bus measured in the previous
    hour: below ``band_vmin + margin`` it moves one step towards more reactive
    support (capacitor in / reactor out / higher tap), above ``band_vmax -
    margin`` the opposite. Taps act on their side-2 (main) bus.
    """

    name = "rule"

    def __init__(self, margin: float = 0.005):
        self.margin = margin

    def __call__(self, env: KPGVoltageEnv, obs) -> np.ndarray:
        ds, cfg = env.ds, env.cfg
        act = np.ones(env.n_dev, int)
        lo, hi = cfg.band_vmin + self.margin, cfg.band_vmax - self.margin
        for j in range(env.n_shunt):
            dev = ds.switched_shunts[j]
            v = env.v_prev[ds.bus_index[dev.bus_id]]
            steps = np.array(dev.steps)
            p = env.pos[j]
            more_q = 1 if steps[-1] > steps[0] else -1  # index direction that injects more Mvar
            if v < lo:
                act[j] = 1 + more_q
            elif v > hi:
                act[j] = 1 - more_q
        meta = env.m.tap_meta
        for k, tid in enumerate(env.tap_ids):
            bus = int(meta.at[tid, "voltage_level2_id"][2:])
            v = env.v_prev[ds.bus_index[bus]]
            if v < lo:
                act[env.n_shunt + k] = 2
            elif v > hi:
                act[env.n_shunt + k] = 0
        for a, area in enumerate(env.areas):
            v = env.v_prev[env.bus_area == area]
            i = env.n_shunt + env.n_tap + a
            if v.min() < lo and v.max() < hi:
                act[i] = 2
            elif v.max() > hi and v.min() > lo:
                act[i] = 0
        mask = env.action_masks().reshape(env.n_dev, 3)
        return np.where(mask[np.arange(env.n_dev), act], act, 1)


class SchedulePolicy:
    """Replays an OPF+DP schedule (``ems.openreac`` outputs), moving each device
    one step per hour towards the scheduled position (the environment allows
    one step per hour). Area set-points follow the area mean of the OPF
    generator voltage set-points."""

    name = "opf_dp"

    def __init__(self, result_dir: str | Path):
        d = Path(result_dir)
        self.shunts = pd.read_csv(d / "shunt_schedule.csv")
        self.taps = pd.read_csv(d / "tap_schedule.csv.gz")
        self.sh = {(r.day, r.hour, r.bus_id): r.step for r in self.shunts.itertuples()}
        self.tp = {(r.day, r.hour, r.transformer_id): r.tap for r in self.taps.itertuples()}
        gv = d / "generator_voltage_schedule.csv.gz"
        self.gv = pd.read_csv(gv, usecols=["day", "hour", "bus_id", "v_set_pu"]) if gv.exists() else None
        self._gv_cache: dict = {}

    def _area_targets(self, env: KPGVoltageEnv) -> dict:
        """Mean OPF generator voltage set-point per area for the current hour."""
        if self.gv is None:
            return {}
        if env.day not in self._gv_cache:
            g = self.gv[self.gv.day == env.day].copy()
            g["area"] = env.ds.bus_meta.loc[g.bus_id, "area"].to_numpy(int)
            self._gv_cache = {env.day: g.groupby(["hour", "area"]).v_set_pu.mean().to_dict()}
        return self._gv_cache[env.day]

    def target(self, env: KPGVoltageEnv) -> np.ndarray:
        t = env.pos.copy()
        for j in range(env.n_shunt):
            t[j] = self.sh.get((env.day, env.h, env.ds.switched_shunts[j].bus_id), t[j])
        for k, tid in enumerate(env.tap_ids):
            t[env.n_shunt + k] = self.tp.get((env.day, env.h, tid), t[env.n_shunt + k])
        tg = self._area_targets(env)
        for a, area in enumerate(env.areas):
            if (env.h, area) in tg:
                t[env.n_shunt + env.n_tap + a] = int(np.argmin(np.abs(env.gv_levels - tg[(env.h, area)])))
        return t

    def __call__(self, env: KPGVoltageEnv, obs) -> np.ndarray:
        act = 1 + np.sign(self.target(env) - env.pos).astype(int)
        mask = env.action_masks().reshape(env.n_dev, 3)
        return np.where(mask[np.arange(env.n_dev), act], act, 1)


class SB3Policy:
    """Wraps a trained (Maskable)PPO model."""

    def __init__(self, path: str | Path, name: str = "ppo"):
        from sb3_contrib import MaskablePPO

        self.model = MaskablePPO.load(str(path), device="cpu")
        self.name = name

    def __call__(self, env: KPGVoltageEnv, obs) -> np.ndarray:
        a, _ = self.model.predict(obs, action_masks=env.action_masks(), deterministic=True)
        return np.asarray(a, int)
