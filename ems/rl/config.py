"""Configuration of the reinforcement-learning voltage control study."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

# The 20 transformers whose OLTC moved most in the OpenReac/Pyomo OPF with tap
# control (pass 1, January 2025, mean |tap - neutral|); the others stay at the
# neutral tap. One list per transformer placement (ems.openreac
# aux_transformer_placement).
# "line_voltage" (95 transformers), from the run with the 0.95-1.05 pu band:
DEFAULT_TAPS = [
    "TX53x345", "TX95x154", "TX82x345", "TX63x345", "TX62x345", "TX28x345", "TX159x154",
    "TX81x154", "TX82x154", "TX55x154", "TX50x345", "TX151x154", "TX73x154", "TX168x345",
    "TX68x154", "TX149x154", "TX175x345", "TX166x154", "TX80x154", "TX167x154",
]  # the only 20 of 95 that left the neutral tap in January
# "to_bus" (130 transformers; RL v1/v2), from the run with the 1.00-1.04 pu band:
DEFAULT_TAPS_TO_BUS = [
    "TX50x345", "TX57x765", "TX68x154", "TX51x765", "TX81x154", "TX28x345", "TX2x154",
    "TX16x154", "TX3x154", "TX48x345", "TX55x765", "TX51x154", "TX82x345", "TX63x345",
    "TX22x154", "TX58x765", "TX20x345", "TX64x765", "TX146x345", "TX62x154",
]


@dataclass
class RLConfig:
    data_root: Path = Path("data/kpg-193")
    year: int = 2025

    # --- network ------------------------------------------------------------------
    # voltage-class transformer layout of the ems.openreac network
    aux_transformer_placement: str = "line_voltage"

    # --- controlled devices ----------------------------------------------------
    taps: list[str] | None = None  # None: DEFAULT_TAPS of the placement
    control_shunts: bool = True  # the 13 switched shunts
    max_shunt_ops_per_day: int = 4  # per device, as in the OPF+DP schedule
    max_tap_ops_per_day: int = 10  # per transformer (one step = one operation)

    # Generator voltage set-points. With gen_vset_control the agent moves one
    # set-point per KPG area (14 areas; all regulating units of the area follow
    # it) by +/- gen_v_step. Otherwise every unit keeps gen_vset ("case" = the
    # MATPOWER case Vg, or a pu value). Fixed set-points leave 9-11 units per
    # hour at a reactive limit and the band violated every hour, whatever the
    # value, so the default lets the agent control them.
    gen_vset_control: bool = True
    gen_v_min: float = 0.98
    gen_v_max: float = 1.06
    gen_v_step: float = 0.005
    gen_v_init: float = 1.03
    max_gen_v_ops_per_day: int = 24  # per area
    gen_vset: str | float = 1.03

    # --- reward (MW-equivalent costs, divided by reward_scale) ----------------------
    # r = -(P_loss + c_shunt_op*ops_shunt + c_tap_op*ops_tap + c_gen_v_op*ops_gen_v
    #       + c_voltage * sum_i viol_i[%] + c_qlimit * n_q_limited) / reward_scale
    c_shunt_op: float = 5.0  # MW-equivalent per shunt step change
    c_tap_op: float = 2.0  # MW-equivalent per tap operation
    c_gen_v_op: float = 0.5  # MW-equivalent per area set-point change (not an equipment operation)
    c_voltage: float = 20.0  # MW-equivalent per bus and per 1 % outside the band
    c_qlimit: float = 5.0  # MW-equivalent per unit at a reactive limit
    nonconvergence_penalty: float = 50.0  # reward units, episode ends
    reward_scale: float = 100.0
    band_vmin: float = 1.00
    band_vmax: float = 1.04
    # a bus counts as outside the band only beyond this margin (pu); the same
    # tolerance as the ems.openreac hourly summaries, so counts are comparable
    viol_count_tol: float = 1e-4

    # --- data split -------------------------------------------------------------
    # every ``test_every``-th day (starting at ``test_offset``) is held out
    test_every: int = 7
    test_offset: int = 0

    # --- PPO ----------------------------------------------------------------------
    total_timesteps: int = 300_000
    n_envs: int = 3
    n_steps: int = 240  # per env per update (10 days)
    batch_size: int = 240
    n_epochs: int = 10
    learning_rate: float = 3e-4
    gamma: float = 0.97
    gae_lambda: float = 0.95
    ent_coef: float = 0.01
    net_arch: list[int] = field(default_factory=lambda: [256, 256])
    checkpoint_every: int = 50_000
    seed: int = 0

    # --- behavior cloning (pre-training on an OPF+DP schedule) ------------------------
    bc_schedule: str | None = None  # ems.openreac result folder; None = no pre-training
    bc_epochs: int = 30
    bc_lr: float = 1e-3
    bc_batch_size: int = 256
    bc_value_coef: float = 0.5  # weight of the value (Monte-Carlo return) regression

    @classmethod
    def from_toml(cls, path: str | Path, **overrides) -> "RLConfig":
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
        return cls.from_dict({**raw, **overrides})

    @classmethod
    def from_dict(cls, raw: dict) -> "RLConfig":
        known = {f.name for f in fields(cls)}
        unknown = set(raw) - known
        if unknown:
            raise ValueError(f"unknown config keys: {sorted(unknown)}")
        kw = dict(raw)
        if "data_root" in kw:
            kw["data_root"] = Path(kw["data_root"])
        return cls(**kw)

    def __post_init__(self) -> None:
        if self.taps is None:
            self.taps = list(DEFAULT_TAPS_TO_BUS if self.aux_transformer_placement == "to_bus" else DEFAULT_TAPS)

    def split_days(self, n_days: int) -> tuple[list[int], list[int]]:
        test = [d for d in range(1, n_days + 1) if (d - 1 - self.test_offset) % self.test_every == 0]
        train = [d for d in range(1, n_days + 1) if d not in set(test)]
        return train, test
