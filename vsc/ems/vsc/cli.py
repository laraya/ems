"""Command line entry point.

    python -m ems.vsc --data-root data/kpg-193 --year 2025 --out results/vsc_2025
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from .config import VSCConfig
from .pipeline import run_year


def _days(spec: str | None) -> list[int] | None:
    if not spec:
        return None
    out: list[int] = []
    for part in spec.split(","):
        a, _, b = part.partition("-")
        out.extend(range(int(a), int(b or a) + 1))
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="ems.vsc", description="KPG 193 voltage schedule control")
    ap.add_argument("--config", type=Path, help="TOML file with VSCConfig fields")
    ap.add_argument("--data-root", type=Path, help="folder containing kpg193_v2_0_0_<year>/")
    ap.add_argument("--year", type=int)
    ap.add_argument("--days", help="e.g. 1-31 or 1,32,60 (default: whole year)")
    ap.add_argument("--workers", type=int)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    overrides = {k: v for k, v in {"data_root": args.data_root, "year": args.year,
                                   "workers": args.workers}.items() if v is not None}
    cfg = VSCConfig.from_toml(args.config, **overrides) if args.config else VSCConfig.from_dict(overrides)
    out = args.out or Path("results") / f"vsc_{cfg.year}"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    report = run_year(cfg, out, _days(args.days))
    print(json.dumps({k: v for k, v in report.items() if k != "config"}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
