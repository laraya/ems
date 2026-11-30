"""Daily scheduling of on-load tap changer positions.

The reactive OPF gives an hourly tap position per transformer. Real OLTCs
move one step per operation and are limited in the number of operations, so
each day is re-scheduled with dynamic programming:

    minimise  sum_h (pos_h - target_h)^2 + penalty * |pos_h - pos_{h-1}|
    s.t.      sum_h |pos_h - pos_{h-1}| <= max_ops        (operations per day)

The position before the first hour is the last position of the previous day.
Hours with no target (OPF failed) carry no tracking cost.
"""

from __future__ import annotations

import numpy as np


def schedule_taps(n_pos: int, target: np.ndarray, max_ops: int, penalty: float, initial: int) -> np.ndarray:
    target = np.asarray(target, float)
    T, S, K = len(target), n_pos, max_ops
    pos = np.arange(S)
    err = np.where(np.isnan(target)[:, None], 0.0, (pos[None, :] - target[:, None]) ** 2)
    kk = np.arange(K + 1)
    INF = np.inf

    # cost[s, k]: best cost with position s after using k operations
    d0 = np.abs(pos - initial)
    cost = np.where(kk[None, :] == d0[:, None], err[0][:, None] + penalty * d0[:, None], INF)
    cost[d0 > K] = INF
    back = np.zeros((T, S, K + 1), dtype=np.int16)
    for t in range(1, T):
        new = np.full((S, K + 1), INF)
        arg = np.zeros((S, K + 1), dtype=np.int16)
        for j in range(S):  # previous position
            d = np.abs(pos - j)  # operations to reach s from j
            src = kk[None, :] - d[:, None]  # budget used before the move
            cand = np.where(src >= 0, cost[j, np.clip(src, 0, K)], INF) + penalty * d[:, None]
            better = cand < new
            new[better] = cand[better]
            arg[better] = j
        cost = new + err[t][:, None]
        back[t] = arg
    s, k = np.unravel_index(np.argmin(cost), cost.shape)
    path = np.zeros(T, dtype=int)
    for t in range(T - 1, -1, -1):
        path[t] = s
        if t:
            j = back[t, s, k]
            k -= abs(s - j)
            s = j
    return path


def tap_operations(path: np.ndarray, initial: int) -> int:
    path = np.asarray(path)
    return int(np.abs(np.diff(np.r_[initial, path])).sum())
