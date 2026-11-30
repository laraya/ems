"""Configuration for the Voltage Schedule Control (VSC) study."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path


@dataclass
class VoltageBand:
    """Operating voltage band (pu) for buses of one nominal voltage level.

    ``target`` +/- ``deadband`` is the operating band imposed on both OPF
    stages (relaxed to ``vmin``/``vmax`` only when the band is infeasible).
    ``vmin``/``vmax`` are the hard limits; ``None`` keeps the MATPOWER case
    limits.
    """

    target: float = 1.02
    deadband: float = 0.02
    vmin: float | None = None
    vmax: float | None = None


@dataclass
class VSCConfig:
    # --- data -------------------------------------------------------------
    data_root: Path = Path("data/kpg-193")
    year: int = 2025

    # --- modelling assumptions -------------------------------------------
    # Reactive output of solar/wind as a ratio of active output (0 = unity PF).
    renewable_q_ratio: float = 0.0
    # Hydro / pumped-storage reactive capability: +/- ratio * bus turbine Pmax,
    # available only in hours with non-zero output. These units also regulate
    # voltage (PV buses) like conventional generators.
    hydro_q_ratio: float = 0.5
    # HVDC (LCC) terminal reactive injection: "case" keeps the case convention
    # (Q = |P|/2 injected at each terminal), "zero" sets it to 0.
    hvdc_q_mode: str = "case"

    # --- voltage bands per nominal kV ------------------------------------
    voltage_bands: dict[int, VoltageBand] = field(
        default_factory=lambda: {
            154: VoltageBand(target=1.02, deadband=0.02),
            345: VoltageBand(target=1.02, deadband=0.02),
            765: VoltageBand(target=1.02, deadband=0.02),
        }
    )

    # --- switched shunts ---------------------------------------------------
    max_switch_per_day: int = 4  # max step changes per device per day
    switch_penalty: float = 0.05  # DP penalty per change (in (step/50 Mvar)^2 units)
    step_scale_mvar: float = 50.0  # normalisation for DP tracking error

    # --- solver -----------------------------------------------------------
    opf_max_it: int = 300
    workers: int = 4

    @classmethod
    def from_toml(cls, path: str | Path, **overrides) -> "VSCConfig":
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
        return cls.from_dict({**raw, **overrides})

    @classmethod
    def from_dict(cls, raw: dict) -> "VSCConfig":
        known = {f.name for f in fields(cls)}
        unknown = set(raw) - known
        if unknown:
            raise ValueError(f"unknown config keys: {sorted(unknown)}")
        kw = dict(raw)
        if "data_root" in kw:
            kw["data_root"] = Path(kw["data_root"])
        if "voltage_bands" in kw:
            kw["voltage_bands"] = {
                int(k): v if isinstance(v, VoltageBand) else VoltageBand(**v)
                for k, v in kw["voltage_bands"].items()
            }
        return cls(**kw)

    @property
    def year_root(self) -> Path:
        return Path(self.data_root) / f"kpg193_v2_0_0_{self.year}"
