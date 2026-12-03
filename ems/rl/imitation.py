"""Behavior cloning of an OPF+DP schedule, to start PPO from a sensible policy.

The expert is :class:`~ems.rl.policies.SchedulePolicy` (the ``ems.openreac``
schedule replayed one step per hour within the environment's masks). Rolling it
in the environment gives observations from the states the expert itself visits,
its actions and masks, and the rewards under the current configuration, from
which Monte-Carlo returns are computed. The MaskablePPO actor is fitted by
maximum likelihood of the expert actions and the critic by regression on the
returns, so that PPO fine-tuning starts with a consistent value function.
"""

from __future__ import annotations

import logging
import multiprocessing
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from .config import RLConfig

log = logging.getLogger(__name__)


def _rollout(args) -> dict:
    cfg, schedule, days = args
    from .env import KPGVoltageEnv
    from .policies import SchedulePolicy

    env = KPGVoltageEnv(cfg, days)
    pol = SchedulePolicy(schedule)
    obs_l, act_l, mask_l, ret_l, day_l = [], [], [], [], []
    for d in days:
        obs, _ = env.reset(options={"day": d})
        o, a, m, r = [], [], [], []
        done = False
        while not done:
            mask = env.action_masks()
            act = pol(env, obs)
            o.append(obs)
            a.append(act)
            m.append(mask)
            obs, rew, done, trunc, _ = env.step(act)
            r.append(rew)
            done = done or trunc
        g, ret = 0.0, np.zeros(len(r))
        for t in range(len(r) - 1, -1, -1):
            g = r[t] + cfg.gamma * g
            ret[t] = g
        obs_l += o
        act_l += a
        mask_l += m
        ret_l.append(ret)
        day_l += [d] * len(r)
    return {"obs": np.asarray(obs_l, np.float32), "actions": np.asarray(act_l, np.int64),
            "masks": np.asarray(mask_l, bool), "returns": np.concatenate(ret_l).astype(np.float32),
            "days": np.asarray(day_l, np.int32)}


def collect(cfg: RLConfig, schedule: str | Path, days: list[int], workers: int = 4) -> dict:
    """Expert transitions on ``days`` (parallel over day chunks)."""
    t0 = time.time()
    chunks = [list(c) for c in np.array_split(sorted(days), workers) if len(c)]
    # spawn: pypowsybl's native runtime does not survive a fork of a process that
    # already loaded a network
    with ProcessPoolExecutor(len(chunks), mp_context=multiprocessing.get_context("spawn")) as ex:
        parts = list(ex.map(_rollout, [(cfg, str(schedule), c) for c in chunks]))
    data = {k: np.concatenate([p[k] for p in parts]) for k in parts[0]}
    log.info("collected %d expert steps on %d days in %.0f s", len(data["actions"]), len(days), time.time() - t0)
    return data


def _evaluate_bc(policy, data: dict) -> dict:
    import torch

    with torch.no_grad():
        obs = torch.as_tensor(data["obs"])
        dist = policy.get_distribution(obs, action_masks=data["masks"])
        pred = np.stack([d.probs.argmax(-1).numpy() for d in dist.distributions], axis=1)
    act = data["actions"]
    moving = act != 1
    return {"accuracy": float((pred == act).mean()),
            "recall_moves": float((pred[moving] == act[moving]).mean()) if moving.any() else float("nan"),
            "predicted_moves_per_step": float((pred != 1).sum(1).mean()),
            "expert_moves_per_step": float(moving.sum(1).mean())}


def pretrain(cfg: RLConfig, out_dir: str | Path, schedule: str | Path | None = None, workers: int = 4) -> Path:
    """Collect expert data, fit a MaskablePPO policy by behavior cloning and
    save it as ``bc.zip`` (to be fine-tuned with ``train --resume``)."""
    import torch
    from sb3_contrib import MaskablePPO
    from stable_baselines3.common.vec_env import DummyVecEnv

    from .env import KPGVoltageEnv

    schedule = schedule or cfg.bc_schedule
    if not schedule:
        raise ValueError("no schedule to imitate (bc_schedule)")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    probe = KPGVoltageEnv(cfg)
    train_days, test_days = cfg.split_days(probe.ds.n_days)

    cache = out / "bc_data.npz"
    if cache.exists():
        z = np.load(cache)
        data = {k: z[k] for k in z.files}
        log.info("loaded %d expert steps from %s", len(data["actions"]), cache)
    else:
        data = collect(cfg, schedule, train_days + test_days, workers)
        np.savez_compressed(cache, **data)
    is_test = np.isin(data["days"], test_days)
    tr = {k: v[~is_test] for k, v in data.items()}
    te = {k: v[is_test] for k, v in data.items()}

    torch.manual_seed(cfg.seed)
    venv = DummyVecEnv([lambda: probe])
    model = MaskablePPO(
        "MlpPolicy", venv, n_steps=cfg.n_steps, batch_size=cfg.batch_size, n_epochs=cfg.n_epochs,
        learning_rate=cfg.learning_rate, gamma=cfg.gamma, gae_lambda=cfg.gae_lambda,
        ent_coef=cfg.ent_coef, policy_kwargs={"net_arch": list(cfg.net_arch)},
        seed=cfg.seed, device="cpu", verbose=0)
    pol = model.policy
    # separate optimisers: the value targets (~-200) would otherwise dominate the
    # gradient clipping of the shared step (actor and critic have no shared layers)
    pi_params = list(pol.mlp_extractor.policy_net.parameters()) + list(pol.action_net.parameters())
    vf_params = list(pol.mlp_extractor.value_net.parameters()) + list(pol.value_net.parameters())
    opt_pi = torch.optim.Adam(pi_params, lr=cfg.bc_lr)
    opt_vf = torch.optim.Adam(vf_params, lr=cfg.bc_lr)
    obs = torch.as_tensor(tr["obs"])
    act = torch.as_tensor(tr["actions"])
    ret = torch.as_tensor(tr["returns"])
    masks = tr["masks"]
    n = len(act)
    rng = np.random.default_rng(cfg.seed)
    t0 = time.time()
    for ep in range(cfg.bc_epochs):
        pol.train()
        perm = rng.permutation(n)
        tot_pi = tot_v = 0.0
        for s in range(0, n, cfg.bc_batch_size):
            idx = perm[s: s + cfg.bc_batch_size]
            values, logp, _ = pol.evaluate_actions(obs[idx], act[idx], action_masks=masks[idx])
            loss_pi = -logp.mean()
            loss_v = torch.nn.functional.mse_loss(values.flatten(), ret[idx])
            opt_pi.zero_grad()
            opt_vf.zero_grad()
            (loss_pi + cfg.bc_value_coef * loss_v).backward()
            torch.nn.utils.clip_grad_norm_(pi_params, 1.0)
            torch.nn.utils.clip_grad_norm_(vf_params, 10.0)
            opt_pi.step()
            opt_vf.step()
            tot_pi += float(loss_pi) * len(idx)
            tot_v += float(loss_v) * len(idx)
        if ep % 5 == 4 or ep == cfg.bc_epochs - 1:
            pol.eval()
            log.info("bc epoch %d: -logp %.3f  value mse %.3f  train %s  test %s", ep + 1, tot_pi / n, tot_v / n,
                     _round(_evaluate_bc(pol, tr)), _round(_evaluate_bc(pol, te)))
    log.info("behavior cloning finished in %.0f s", time.time() - t0)
    path = out / "bc.zip"
    model.save(str(path))
    return path


def _round(d: dict) -> dict:
    return {k: round(v, 3) for k, v in d.items()}
