"""Command line entry point.

    python -m ems.openreac --config configs/openreac_2025.toml --out results/openreac_2025
    python -m ems.openreac --mode baseline --days 1-7      # no AMPL needed
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from .config import ORConfig
from .runner import run_year


def _days(spec: str | None) -> list[int] | None:
    if not spec:
        return None
    out: list[int] = []
    for part in spec.split(","):
        a, _, b = part.partition("-")
        out.extend(range(int(a), int(b or a) + 1))
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="ems.openreac", description="KPG 193 voltage control with OpenReac")
    ap.add_argument("--config", type=Path)
    ap.add_argument("--data-root", type=Path)
    ap.add_argument("--year", type=int)
    ap.add_argument("--mode", choices=["openreac", "baseline"])
    ap.add_argument("--days", help="e.g. 1-31 or 1,32,60 (default: whole year)")
    ap.add_argument("--workers", type=int)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    ov = {k: v for k, v in {"data_root": a.data_root, "year": a.year, "mode": a.mode,
                            "workers": a.workers}.items() if v is not None}
    cfg = ORConfig.from_toml(a.config, **ov) if a.config else ORConfig.from_dict(ov)
    out = a.out or Path("results") / f"openreac_{cfg.mode}_{cfg.year}"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    report = run_year(cfg, out, _days(a.days))
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
