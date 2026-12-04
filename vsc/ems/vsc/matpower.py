"""Minimal parser for MATPOWER v2 ``.m`` case files (numeric matrices only)."""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np

_BLOCK = re.compile(r"mpc\.(\w+)\s*=\s*\[(.*?)\];", re.S)
_SCALAR = re.compile(r"mpc\.(\w+)\s*=\s*([-+0-9.eE]+)\s*;")


def _parse_matrix(body: str) -> np.ndarray:
    rows = []
    for line in body.splitlines():
        line = line.split("%", 1)[0].strip().rstrip(";").strip()
        if line:
            rows.append([float(x) for x in line.split()])
    if not rows:
        return np.zeros((0, 0))
    width = max(len(r) for r in rows)
    out = np.zeros((len(rows), width))
    for i, r in enumerate(rows):
        out[i, : len(r)] = r
    return out


def load_case(path: str | Path) -> dict:
    """Return a PYPOWER-style case dict from a MATPOWER ``.m`` file."""
    text = Path(path).read_text(encoding="utf-8")
    case: dict = {"version": "2"}
    for name, value in _SCALAR.findall(text):
        case[name] = float(value)
    for name, body in _BLOCK.findall(text):
        case[name] = _parse_matrix(body)
    for key in ("baseMVA", "bus", "gen", "branch", "gencost"):
        if key not in case:
            raise ValueError(f"{path}: missing mpc.{key}")
    return case
