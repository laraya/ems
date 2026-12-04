"""Command line: ``python -m ems.baseline --config configs/baseline_2025.toml --out results/baseline_2025``."""

from __future__ import annotations

import argparse
import json
import logging


def _days(spec: str | None) -> list[int] | None:
    if not spec:
        return None
    out: list[int] = []
    for part in spec.split(","):
        a, _, b = part.partition("-")
        out += list(range(int(a), int(b or a) + 1))
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="KPG 193 baseline load flow with pandapower (no voltage control)")
    ap.add_argument("--config", help="TOML file with BaselineConfig overrides")
    ap.add_argument("--out", default="results/baseline_2025", help="output folder")
    ap.add_argument("--days", help="day-of-year subset, e.g. 1-31 or 1-7,180-186")
    ap.add_argument("--workers", type=int, help="parallel processes")
    ap.add_argument("--report", action="store_true", help="also write violation tables and figures")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    from .config import BaselineConfig
    from .runner import run_year

    over = {"workers": args.workers} if args.workers else {}
    cfg = BaselineConfig.from_toml(args.config, **over) if args.config else BaselineConfig(**over)
    rep = run_year(cfg, args.out, _days(args.days))
    print(json.dumps(rep, indent=2, ensure_ascii=False, default=str))
    if args.report:
        from .report import write_report

        write_report(cfg, args.out)


if __name__ == "__main__":
    main()
