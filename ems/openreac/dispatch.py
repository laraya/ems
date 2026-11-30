"""Network-free economic dispatch of committed conventional units.

OpenReac is a reactive OPF: it keeps generator active power close to its
target, so active-power targets must be provided. Here they come from an
equal-incremental-cost dispatch (lambda iteration) of the quadratic costs
``a P^2 + b P + c`` under the hourly commitment; network losses are covered by
a fixed allowance and, in the load flow, by the distributed slack.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass
class DispatchResult:
    p: np.ndarray  # MW per unit (0 when offline)
    marginal_cost: float
    status: str  # "ok", "min_gen_excess" (sum Pmin > demand), "shortage" (sum Pmax < demand)


def economic_dispatch(a, b, pmin, pmax, online, demand: float, tol: float = 1e-6) -> DispatchResult:
    a, b, pmin, pmax = (np.asarray(x, float) for x in (a, b, pmin, pmax))
    on = np.asarray(online, bool)
    p = np.zeros_like(pmin)
    if not on.any():
        return DispatchResult(p, np.nan, "shortage" if demand > 0 else "ok")
    lo, hi = pmin[on].sum(), pmax[on].sum()
    if demand <= lo:
        p[on] = pmin[on]
        return DispatchResult(p, np.nan, "min_gen_excess" if demand < lo - tol else "ok")
    if demand >= hi:
        p[on] = pmax[on]
        return DispatchResult(p, np.nan, "shortage" if demand > hi + tol else "ok")
    aa = np.maximum(a[on], 1e-9)

    def output(lam):
        return np.clip((lam - b[on]) / (2 * aa), pmin[on], pmax[on])

    l_lo = np.min(b[on] + 2 * aa * pmin[on])
    l_hi = np.max(b[on] + 2 * aa * pmax[on])
    for _ in range(200):
        lam = 0.5 * (l_lo + l_hi)
        if output(lam).sum() < demand:
            l_lo = lam
        else:
            l_hi = lam
        if l_hi - l_lo < tol:
            break
    p[on] = output(0.5 * (l_lo + l_hi))
    # remove the residual bisection error proportionally to headroom
    resid = demand - p.sum()
    room = np.where(resid > 0, pmax - p, p - pmin) * on
    if room.sum() > 0:
        p += resid * room / room.sum()
    return DispatchResult(p, 0.5 * (l_lo + l_hi), "ok")
