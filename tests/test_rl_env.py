"""Tests of the Gymnasium voltage-control environment (needs pypowsybl,
gymnasium and the KPG 193 data)."""

import os
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("gymnasium")
pytest.importorskip("pypowsybl")

from ems.rl.config import RLConfig  # noqa: E402

ROOT = Path(os.environ.get("KPG193_ROOT", Path(__file__).parents[1] / "data/kpg-193"))
pytestmark = pytest.mark.skipif(not (ROOT / "kpg193_v2_0_0_2025").is_dir(), reason="KPG 193 data not available")


@pytest.fixture(scope="module")
def env():
    from ems.rl.env import KPGVoltageEnv

    return KPGVoltageEnv(RLConfig(data_root=ROOT))


def test_gymnasium_api(env):
    from gymnasium.utils.env_checker import check_env

    check_env(env, skip_render_check=True)
    assert env.action_space.nvec.size == 13 + 20 + 14


def test_episode_and_budget(env):
    obs, info = env.reset(seed=1, options={"day": 8})
    assert obs.shape == env.observation_space.shape and info["day"] == 8
    total_ops, steps = 0, 0
    done = False
    while not done:
        a = np.full(env.n_dev, 2)  # try to step every device up every hour
        obs, r, done, trunc, info = env.step(a)
        total_ops += info["ops_shunt"] + info["ops_tap"] + info["ops_gen_v"]
        steps += 1
        assert np.isfinite(r)
        assert (env.pos >= 0).all() and (env.pos < env.npos).all()
        assert (env.ops_left >= 0).all()
    assert steps == 24
    assert total_ops <= env.budget.sum()


def test_masks_block_exhausted_devices(env):
    env.reset(options={"day": 15})
    env.ops_left[:] = 0
    m = env.action_masks().reshape(env.n_dev, 3)
    assert m[:, 1].all() and not m[:, 0].any() and not m[:, 2].any()


def test_split_disjoint():
    tr, te = RLConfig().split_days(365)
    assert not set(tr) & set(te) and len(tr) + len(te) == 365


SCHEDULE = Path(__file__).parents[1] / "results/openreac_tap_2025"


@pytest.mark.skipif(not (SCHEDULE / "tap_schedule.csv.gz").exists(), reason="OPF schedule not available")
def test_expert_rollout_respects_masks():
    from ems.rl.imitation import _rollout

    cfg = RLConfig(data_root=ROOT, max_tap_ops_per_day=6, aux_transformer_placement="to_bus")  # schedule layout
    d = _rollout((cfg, str(SCHEDULE), [2]))
    n = len(d["actions"])
    assert n == 24 and d["obs"].shape[0] == n and d["returns"].shape == (n,)
    m = d["masks"].reshape(n, -1, 3)
    assert m[np.arange(n)[:, None], np.arange(m.shape[1]), d["actions"]].all()
    assert (d["returns"] < 0).all()  # discounted sums of negative rewards


@pytest.mark.skipif(not (SCHEDULE / "bus_voltage.csv.gz").exists(), reason="OPF results not available")
def test_summarise_schedule_matches_hourly_summary():
    import pandas as pd

    from ems.rl.train import summarise_schedule

    cfg = RLConfig(data_root=ROOT, aux_transformer_placement="to_bus")  # layout of SCHEDULE
    days = [1, 8, 15]
    s = summarise_schedule(SCHEDULE, days, cfg, cfg.taps).iloc[0]
    h = pd.read_csv(SCHEDULE / "hourly_summary.csv")
    h = h[h.day.isin(days)]
    # same 1e-4 pu tolerance as the ems.openreac hourly summary
    assert s.mean_n_viol_main == pytest.approx(h.n_bus_outside_band.mean())
    assert s.mean_loss_mw == pytest.approx(h.losses_mw.mean())
    assert 0 <= s.tap_ops_per_day_controlled <= s.tap_ops_per_day
