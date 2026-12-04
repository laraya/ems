"""Configuration of the pandapower baseline load flow (no voltage control)."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

import numpy as np


@dataclass
class Limits:
    """Voltage criterion (pu) for one nominal voltage level."""

    vmin: float = 0.95
    vmax: float = 1.05


@dataclass
class BaselineConfig:
    data_root: Path = Path("data/kpg-193")
    year: int = 2025

    # --- voltage criterion used to flag violations --------------------------
    # Default: 0.95-1.05 pu at every nominal voltage (154 / 345 / 765 kV).
    voltage_limits: dict[int, Limits] = field(
        default_factory=lambda: {154: Limits(), 345: Limits(), 765: Limits()}
    )
    # A bus violates the criterion when V < vmin - tol or V > vmax + tol.
    violation_tol_pu: float = 1e-4

    # --- modelling (same meaning as ems.vsc / ems.openreac) -----------------
    hydro_q_ratio: float = 0.5  # hydro / pumped-storage Q capability, fraction of capacity
    # "case": both HVDC terminals inject the fixed reactive power |P|/2 (as in
    #         ems.vsc / ems.openreac)
    # "zero": no reactive power at the terminals
    # "pv":   the terminals regulate the case set-points (VF, VT of mpc.dcline)
    #         within Q = +/- |P|/2 (MATPOWER dcline semantics)
    hvdc_q_mode: str = "case"
    loss_factor: float = 0.012  # loss allowance added to the economic-dispatch demand

    # --- load flow -------------------------------------------------------------
    # "pandapower" (ems.baseline.network), "openloadflow" (PowSyBl OpenLoadFlow
    # through pypowsybl, ems.baseline.olf) or "matpower" (MATPOWER 8 in GNU
    # Octave through oct2py, ems.baseline.mpw)
    engine: str = "pandapower"
    # Reactive limits of the units. MATPOWER with native = true also takes the
    # integer values of its pf.enforce_q_lims: 0 off, 1 all violating units
    # converted to PQ at once, 2 one unit (largest violation) per round.
    enforce_q_lims: bool | int = True
    # Distribute the slack over the committed conventional units in proportion
    # to Pmax (OpenLoadFlow PROPORTIONAL_TO_GENERATION_P_MAX in ems.openreac).
    distributed_slack: bool = True
    max_iteration: int = 30
    tolerance_mva: float = 1e-6
    # native = true: each engine with its own algorithms only. pandapower runpp
    # and MATPOWER runpf with their built-in reactive-limit enforcement and no
    # outer loops of this package (no Pmin / Pmax limit on the distributed
    # slack, no PQ -> PV back-switching, no limit on the reference bus beyond
    # what the engine does). OpenLoadFlow is native either way. With
    # distributed_slack = false every engine uses a single slack at the
    # reference unit (case reference bus, else the largest committed unit).
    native: bool = False

    workers: int = 4

    @classmethod
    def from_toml(cls, path: str | Path, **overrides) -> BaselineConfig:
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
        return cls.from_dict({**raw, **overrides})

    @classmethod
    def from_dict(cls, raw: dict) -> BaselineConfig:
        known = {f.name for f in fields(cls)}
        unknown = set(raw) - known
        if unknown:
            raise ValueError(f"unknown config keys: {sorted(unknown)}")
        kw = dict(raw)
        if "data_root" in kw:
            kw["data_root"] = Path(kw["data_root"])
        if "voltage_limits" in kw:
            kw["voltage_limits"] = {
                int(k): v if isinstance(v, Limits) else Limits(**v) for k, v in kw["voltage_limits"].items()
            }
        if kw.get("hvdc_q_mode", "case") not in ("case", "zero", "pv"):
            raise ValueError("hvdc_q_mode must be 'case', 'zero' or 'pv'")
        if kw.get("engine", "pandapower") not in ("pandapower", "openloadflow", "matpower"):
            raise ValueError("engine must be 'pandapower', 'openloadflow' or 'matpower'")
        q = kw.get("enforce_q_lims", True)
        if q not in (0, 1, 2):
            raise ValueError("enforce_q_lims must be true / false (or 0, 1, 2 with MATPOWER native)")
        if q == 2 and not isinstance(q, bool) and not (kw.get("engine") == "matpower" and kw.get("native")):
            raise ValueError("enforce_q_lims = 2 (one unit per round) needs engine = 'matpower' and native = true")
        return cls(**kw)

    @property
    def year_root(self) -> Path:
        return Path(self.data_root) / f"kpg193_v2_0_0_{self.year}"


def criterion_limits(ds, cfg: BaselineConfig) -> tuple[np.ndarray, np.ndarray]:
    """Per-bus (vmin, vmax) of the violation criterion, in case bus order."""
    kv = ds.nominal_kv()
    vmin = np.full(ds.n_bus, np.nan)
    vmax = np.full(ds.n_bus, np.nan)
    for level, lim in cfg.voltage_limits.items():
        sel = kv == level
        vmin[sel], vmax[sel] = lim.vmin, lim.vmax
    if np.isnan(vmin).any():
        missing = sorted(set(kv[np.isnan(vmin)].tolist()))
        raise ValueError(f"no voltage_limits for nominal voltage(s) {missing} kV")
    return vmin, vmax
