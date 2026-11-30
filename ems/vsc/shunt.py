"""Daily discretisation of switched-shunt schedules.

For each device the continuous stage-1 compensation (one value per hour) is
mapped onto the device's discrete cumulative steps with dynamic programming:

    minimise  sum_h ((step[s_h] - target_h) / scale)^2 + penalty * [s_h != s_{h-1}]
    s.t.      number of step changes within the day <= max_switch

Hours whose target is NaN (stage 1 failed) carry no tracking cost.
"""

from __future__ import annotations

import numpy as np


def schedule_device(
    steps: np.ndarray,
    target: np.ndarray,
    max_switch: int,
    penalty: float,
    scale: float,
    initial: int | None = None,
) -> np.ndarray:
    """Return the chosen step index per hour.

    ``initial`` is the step in service before the first hour; when given, a
    change in the first hour counts as a switching operation.
    """
    steps = np.asarray(steps, float)
    target = np.asarray(target, float)
    T, S, K = len(target), len(steps), max_switch
    err = np.where(np.isnan(target)[:, None], 0.0, ((steps[None, :] - target[:, None]) / scale) ** 2)

    INF = np.inf
    cost = np.full((T, S, K + 1), INF)
    back = np.zeros((T, S, K + 1, 2), dtype=int)
    for s in range(S):
        if initial is None or s == initial:
            cost[0, s, 0] = err[0, s]
        elif K >= 1:
            cost[0, s, 1] = err[0, s] + penalty
    for t in range(1, T):
        for s in range(S):
            for k in range(K + 1):
                best, arg = cost[t - 1, s, k], (s, k)  # stay
                if k >= 1:
                    prev = cost[t - 1, :, k - 1] + penalty
                    prev[s] = INF
                    j = int(np.argmin(prev))
                    if prev[j] < best:
                        best, arg = prev[j], (j, k - 1)
                if best < INF:
                    cost[t, s, k] = best + err[t, s]
                    back[t, s, k] = arg
    s, k = np.unravel_index(np.argmin(cost[-1]), cost[-1].shape)
    path = np.zeros(T, dtype=int)
    for t in range(T - 1, -1, -1):
        path[t] = s
        if t:
            s, k = back[t, s, k]
    return path


def count_switches(path: np.ndarray, initial: int | None = None) -> int:
    n = int(np.count_nonzero(np.diff(path)))
    if initial is not None and len(path) and path[0] != initial:
        n += 1
    return n
