import numpy as np

from ems.vsc.shunt import count_switches, schedule_device

STEPS = np.array([0.0, 50.0, 100.0, 150.0])


def test_tracks_target_without_limit_pressure():
    target = np.array([0, 0, 100, 100, 100, 0] * 4, float)
    path = schedule_device(STEPS, target, max_switch=10, penalty=0.0, scale=50)
    assert np.allclose(STEPS[path], target)


def test_respects_daily_switch_limit():
    rng = np.random.default_rng(0)
    target = rng.uniform(0, 150, 24)
    for k in range(5):
        path = schedule_device(STEPS, target, max_switch=k, penalty=0.0, scale=50)
        assert count_switches(path) <= k


def test_initial_state_counts_as_switch():
    target = np.full(24, 150.0)
    path = schedule_device(STEPS, target, max_switch=0, penalty=0.0, scale=50, initial=0)
    assert (path == 0).all()  # cannot leave the initial step
    path = schedule_device(STEPS, target, max_switch=1, penalty=0.0, scale=50, initial=0)
    assert (STEPS[path] == 150).all() and count_switches(path, 0) == 1


def test_nan_hours_do_not_force_switching():
    target = np.full(24, np.nan)
    target[:3] = 100
    path = schedule_device(STEPS, target, max_switch=4, penalty=0.1, scale=50)
    assert count_switches(path) == 0 and (STEPS[path] == 100).all()
