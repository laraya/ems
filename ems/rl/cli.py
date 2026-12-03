"""Command line.

    python -m ems.rl pretrain  --config configs/rl_2025_v2.toml --out results/rl_2025_v2
    python -m ems.rl train     --config configs/rl_2025.toml --out results/rl_2025
    python -m ems.rl evaluate  --config configs/rl_2025.toml --out results/rl_2025 \\
                               [--model results/rl_2025/ppo_final.zip] [--schedule results/openreac_tap_2025]
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

import pandas as pd

from .config import RLConfig


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="ems.rl")
    ap.add_argument("command", choices=["pretrain", "train", "evaluate"])
    ap.add_argument("--config", type=Path)
    ap.add_argument("--out", type=Path, default=Path("results/rl_2025"))
    ap.add_argument("--model", action="append", default=[], help="trained model(s) to evaluate")
    ap.add_argument("--schedule", type=Path, help="ems.openreac result folder to replay (OPF+DP)")
    ap.add_argument("--days", choices=["test", "train", "all"], default="test")
    ap.add_argument("--max-days", type=int, default=None, help="evaluate on the first N days only")
    ap.add_argument("--skip-baselines", action="store_true", help="do not evaluate no_op and rule")
    ap.add_argument("--timesteps", type=int)
    ap.add_argument("--resume")
    a = ap.parse_args(argv)
    ov = {"total_timesteps": a.timesteps} if a.timesteps else {}
    cfg = RLConfig.from_toml(a.config, **ov) if a.config else RLConfig.from_dict(ov)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if a.command == "pretrain":
        from .imitation import pretrain

        print(pretrain(cfg, a.out, a.schedule))
        return

    if a.command == "train":
        from .train import train

        print(train(cfg, a.out, a.resume))
        return

    from .env import KPGVoltageEnv
    from .policies import NoOpPolicy, RulePolicy, SB3Policy, SchedulePolicy
    from .train import run_policy, summarise

    env = KPGVoltageEnv(cfg)
    train_days, test_days = cfg.split_days(env.ds.n_days)
    days = {"test": test_days, "train": train_days, "all": train_days + test_days}[a.days]
    days = sorted(days)[: a.max_days] if a.max_days else sorted(days)
    policies = [] if a.skip_baselines else [NoOpPolicy(), RulePolicy()]
    if a.schedule:
        policies.append(SchedulePolicy(a.schedule))
    for k, m in enumerate(a.model):
        policies.append(SB3Policy(m, name=Path(m).stem if len(a.model) > 1 else "ppo"))
    frames = []
    for p in policies:
        logging.info("evaluating %s on %d days", p.name, len(days))
        frames.append(run_policy(env, p, days))
    df = pd.concat(frames, ignore_index=True)
    a.out.mkdir(parents=True, exist_ok=True)
    df.to_csv(a.out / f"evaluation_{a.days}.csv.gz", index=False)
    s = summarise(df)
    if a.schedule:
        from .train import summarise_schedule

        s = pd.concat([s, summarise_schedule(a.schedule, days, cfg, cfg.taps)])
    s.to_csv(a.out / f"evaluation_{a.days}_summary.csv")
    with pd.option_context("display.width", 200, "display.max_columns", 20):
        print(s.round(3))


if __name__ == "__main__":
    main()
