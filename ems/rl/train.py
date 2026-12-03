"""Training (MaskablePPO) and evaluation."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict
from pathlib import Path

import numpy as np
import pandas as pd

from .config import RLConfig
from .env import KPGVoltageEnv

log = logging.getLogger(__name__)


def _make_env(cfg: RLConfig, days: list[int], rank: int):
    def thunk():
        import torch

        torch.set_num_threads(1)
        from stable_baselines3.common.monitor import Monitor

        env = KPGVoltageEnv(cfg, days)
        env.reset(seed=cfg.seed + rank)
        return Monitor(env)

    return thunk


def train(cfg: RLConfig, out_dir: str | Path, resume: str | None = None) -> Path:
    import torch
    from sb3_contrib import MaskablePPO
    from stable_baselines3.common.callbacks import CheckpointCallback
    from stable_baselines3.common.vec_env import DummyVecEnv, SubprocVecEnv

    torch.set_num_threads(1)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    probe = KPGVoltageEnv(cfg)
    train_days, test_days = cfg.split_days(probe.ds.n_days)
    del probe
    (out / "config.json").write_text(json.dumps({**asdict(cfg), "data_root": str(cfg.data_root),
                                                 "train_days": train_days, "test_days": test_days}, indent=2))
    fns = [_make_env(cfg, train_days, i) for i in range(cfg.n_envs)]
    venv = SubprocVecEnv(fns, start_method="spawn") if cfg.n_envs > 1 else DummyVecEnv(fns)
    if resume:
        model = MaskablePPO.load(resume, env=venv, device="cpu")
        model.verbose = 1  # a behavior-cloned start is saved with verbose=0
    else:
        model = MaskablePPO(
            "MlpPolicy", venv, n_steps=cfg.n_steps, batch_size=cfg.batch_size, n_epochs=cfg.n_epochs,
            learning_rate=cfg.learning_rate, gamma=cfg.gamma, gae_lambda=cfg.gae_lambda,
            ent_coef=cfg.ent_coef, policy_kwargs={"net_arch": list(cfg.net_arch)},
            seed=cfg.seed, device="cpu", verbose=1, tensorboard_log=None)
    ckpt = CheckpointCallback(save_freq=max(cfg.checkpoint_every // cfg.n_envs, 1),
                              save_path=str(out / "checkpoints"), name_prefix="ppo")
    t0 = time.time()
    model.learn(total_timesteps=cfg.total_timesteps, callback=ckpt, reset_num_timesteps=resume is None,
                progress_bar=False)
    path = out / "ppo_final.zip"
    model.save(str(path))
    venv.close()
    log.info("training finished in %.0f s", time.time() - t0)
    return path


def run_policy(env: KPGVoltageEnv, policy, days: list[int]) -> pd.DataFrame:
    """Roll a policy over whole days; one row per hour."""
    rows = []
    for d in days:
        obs, _ = env.reset(options={"day": d})
        done = False
        while not done:
            a = policy(env, obs)
            obs, r, done, trunc, info = env.step(a)
            rows.append({"policy": policy.name, "day": d, "hour": info["hour"], "reward": r,
                         **{k: v for k, v in info.items() if k not in ("day", "hour", "positions")},
                         "positions": " ".join(map(str, info["positions"]))})
            done = done or trunc
    return pd.DataFrame(rows)


def summarise(df: pd.DataFrame) -> pd.DataFrame:
    g = df.groupby("policy")
    days = g["day"].nunique()
    return pd.DataFrame({
        "days": days,
        "mean_loss_mw": g["loss_mw"].mean(),
        "shunt_ops_per_day": g["ops_shunt"].sum() / days,
        "tap_ops_per_day": g["ops_tap"].sum() / days,
        "hours_with_violation_pct": g["n_viol"].apply(lambda s: float((s > 0).mean() * 100)),
        "mean_violation_pct_sum": g["viol_pct"].mean(),
        "vmin": g["vmin"].min(), "vmax": g["vmax"].max(),
        "q_limited_unit_hours": g["n_qlim"].sum(),
        "nonconverged_hours": g["status"].apply(lambda s: int((s != "CONVERGED").sum())),
        "mean_cost_mw_eq": g["cost_mw"].mean(),
        "episode_reward": g["reward"].sum() / days,
    })
