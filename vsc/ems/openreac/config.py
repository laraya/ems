"""Configuration of the OpenReac-based voltage control study."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path


@dataclass
class Band:
    """Voltage limits (pu) given to OpenReac for one nominal voltage level.

    ``None`` keeps the MATPOWER case limits (154 kV: 0.90-1.10,
    345/765 kV: 0.95-1.05)."""

    vmin: float | None = 1.00
    vmax: float | None = 1.04


@dataclass
class ORConfig:
    data_root: Path = Path("data/kpg-193")
    year: int = 2025

    # --- modelling (same meaning as ems.vsc) ---------------------------------
    hydro_q_ratio: float = 0.5
    hvdc_q_mode: str = "case"
    # loss allowance added to the economic dispatch demand (fraction of load)
    loss_factor: float = 0.012

    # --- OpenReac -------------------------------------------------------------
    voltage_bands: dict[int, Band] = field(
        default_factory=lambda: {154: Band(), 345: Band(), 765: Band()}
    )
    # Retry with the case limits when OpenReac fails within the bands above.
    fallback_to_case_limits: bool = True
    # A solution using more reactive slack than this (Mvar, sum over buses) is
    # treated as not holding the limits, and the next limits are tried.
    max_reactive_slack_mvar: float = 1.0
    # OpenReac objective weights (see powsybl-optimizer docs; this is coeff_alpha).
    # alpha = 0 penalises the quadratic deviation from the economic-dispatch
    # targets; the penalty is weak, so units still move (tens to hundreds of MW)
    # when that helps hold the voltages; alpha = 1 (OpenReac default) minimises
    # total generation = losses. With alpha = 1 the dispatchable units share one
    # scaling variable, P = P_ED + s (Pmax - P_ED), so active power only moves to
    # cover the change in losses; the loss reduction comes from the voltage
    # profile (generator set-points, shunts, taps), not from re-dispatch.
    active_power_variation_rate: float = 0.0
    penalty_units_reactive: float = 0.1
    # pypowsybl enum names: NO_GENERATION / CONFIGURED / ALL_BUSES
    reactive_slack_buses_mode: str = "NO_GENERATION"
    log_level_ampl: str = "ERROR"
    log_level_solver: str = "NOTHING"

    # --- transformer taps -----------------------------------------------------
    # OLTC on the voltage-class transformers (the auxiliary 345/154, 765/345 and
    # 765/154 kV transformers of iidm.py). KPG 193 has no transformer data, so
    # the tap range below is an assumption (default +/-10 %, 17 positions =
    # 1.25 % per step). rho multiplies the side-1 (remote voltage class) ratio.
    tap_control: bool = True
    # Where the voltage-class transformers sit (see iidm.line_voltages):
    # "line_voltage": at each line end whose bus has another nominal voltage
    #                 than the line (95 transformers at 88 buses)
    # "to_bus":       at the to-bus of every route between two nominal voltages
    #                 (130 transformers; results archived before this option)
    aux_transformer_placement: str = "line_voltage"
    # leakage reactance of the tap transformers, pu on their own rating (= sum of
    # rateA of the routes they feed). Only used with tap_control.
    tap_transformer_xk: float = 0.15
    tap_rho_min: float = 0.90
    tap_rho_max: float = 1.10
    tap_positions: int = 17
    max_tap_ops_per_day: int = 10  # tap operations (one step = one operation) per transformer per day
    tap_op_penalty: float = 0.01   # DP penalty per operation, in (tap positions)^2 units
    # OpenReac objective weight on (rho - rho_0)^2 (OpenReac default 0). Without it
    # the taps are degenerate (many equivalent settings), ~120 of 130 move and the
    # rounded positions no longer hold the band; 10 moves only the useful ~20.
    penalty_transfo_ratio: float = 10.0

    # --- switched shunts --------------------------------------------------------
    max_switch_per_day: int = 4
    switch_penalty: float = 0.05
    step_scale_mvar: float = 50.0

    # --- solver backend ----------------------------------------------------------
    # "pyomo": open-source port of the OpenReac ACOPF (Pyomo + Ipopt), no AMPL
    # "ampl":  original OpenReac through pypowsybl (AMPL + Knitro/Ipopt)
    backend: str = "pyomo"
    ipopt_executable: str | None = None  # default: $IPOPT_EXECUTABLE or ipopt on PATH
    ipopt_options: dict = field(default_factory=dict)  # merged into ReacOptions.ipopt_options

    # --- execution --------------------------------------------------------------
    # "openreac": optimise with OpenReac (needs AMPL + solver)
    # "baseline": no optimisation; case voltage targets, switched shunts off
    mode: str = "openreac"
    workers: int = 4

    @classmethod
    def from_toml(cls, path: str | Path, **overrides) -> "ORConfig":
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
        return cls.from_dict({**raw, **overrides})

    @classmethod
    def from_dict(cls, raw: dict) -> "ORConfig":
        known = {f.name for f in fields(cls)}
        unknown = set(raw) - known
        if unknown:
            raise ValueError(f"unknown config keys: {sorted(unknown)}")
        kw = dict(raw)
        if "data_root" in kw:
            kw["data_root"] = Path(kw["data_root"])
        if "voltage_bands" in kw:
            kw["voltage_bands"] = {
                int(k): v if isinstance(v, Band) else Band(**v) for k, v in kw["voltage_bands"].items()
            }
        if kw.get("backend", "pyomo") not in ("pyomo", "ampl"):
            raise ValueError("backend must be 'pyomo' or 'ampl'")
        if kw.get("aux_transformer_placement", "line_voltage") not in ("line_voltage", "to_bus"):
            raise ValueError("aux_transformer_placement must be 'line_voltage' or 'to_bus'")
        if kw.get("mode", "openreac") not in ("openreac", "baseline"):
            raise ValueError("mode must be 'openreac' or 'baseline'")
        return cls(**kw)

    @property
    def year_root(self) -> Path:
        return Path(self.data_root) / f"kpg193_v2_0_0_{self.year}"
