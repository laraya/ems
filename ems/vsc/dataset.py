"""Loader for one year of the KPG 193 test system (v2.0.0 layout)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from .matpower import load_case

HOURS = 24


@dataclass(frozen=True)
class ShuntDevice:
    bus_id: int
    kind: str  # "SC" (capacitor, +) or "SHR" (reactor, -)
    steps: tuple[float, ...]  # cumulative Mvar at 1 pu, steps[0] is the base state

    @property
    def fixed(self) -> bool:
        return len(self.steps) == 1

    @property
    def qmin(self) -> float:
        return min(self.steps)

    @property
    def qmax(self) -> float:
        return max(self.steps)


@dataclass
class DayProfile:
    """Hourly inputs of one day. Arrays are (24, n_bus) in case bus order,
    except ``commitment`` which is (24, n_gen) in ``mpc.gen`` row order."""

    day: int
    demand_p: np.ndarray
    demand_q: np.ndarray
    pv: np.ndarray
    wind: np.ndarray
    hydro: np.ndarray
    psh: np.ndarray
    commitment: np.ndarray


def _csv(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, encoding="utf-8-sig")


class KPGDataset:
    def __init__(self, year_root: str | Path, year: int):
        self.root = Path(year_root)
        self.year = year
        if not self.root.is_dir():
            raise FileNotFoundError(f"KPG 193 year folder not found: {self.root}")

        self.case = load_case(self.root / f"network/m/kpg193_v2_0_0_{year}.m")
        self.bus_ids = self.case["bus"][:, 0].astype(int)
        self.bus_index = {b: i for i, b in enumerate(self.bus_ids)}
        self.n_bus = len(self.bus_ids)
        self.n_gen = self.case["gen"].shape[0]

        meta = self.root / "network/metadata"
        self.bus_meta = _csv(meta / f"bus_metadata/bus_metadata_{year}.csv").set_index("bus_id")
        self.gen_meta = _csv(meta / f"generator_metadata/generator_metadata_{year}.csv")
        if len(self.gen_meta) != self.n_gen:
            raise ValueError("generator metadata does not match mpc.gen")
        self.gen_ids = self.gen_meta["gen_id"].to_numpy(int)
        self.gen_types = self.gen_meta["gen_type"].astype(str).to_numpy()

        self.shunts = self._load_shunts()
        cap = self.root / "renewables_capacity"
        self.cap_solar = self._bus_cap(_csv(cap / f"solar_generators_{year}.csv"))
        self.cap_wind = self._bus_cap(_csv(cap / f"wind_generators_{year}.csv"))
        hp = _csv(cap / f"hydropower_generators_{year}.csv")
        self.cap_hydro = self._bus_cap(hp[hp["Type"] == "hydro"])
        self.cap_psh = self._bus_cap(hp[hp["Type"] == "psh"])

        self.mustoff = self._load_mustoff()
        self.n_days = len(list((self.root / "profile/demand").glob("demand_*.csv")))

    # ------------------------------------------------------------------
    def _bus_cap(self, df: pd.DataFrame) -> np.ndarray:
        out = np.zeros(self.n_bus)
        for b, p in zip(df["bus_ID"].astype(int), df["Pmax [MW]"].astype(float)):
            out[self.bus_index[b]] += p
        return out

    def _load_shunts(self) -> list[ShuntDevice]:
        cols = [f"step_{k}_mvar" for k in range(5)]
        devs = []
        for bus_id, row in self.bus_meta.iterrows():
            if pd.isna(row.get("shunt_type")):
                continue
            steps = tuple(float(row[c]) for c in cols if not pd.isna(row[c]))
            devs.append(ShuntDevice(int(bus_id), str(row["shunt_type"]), steps))
        return devs

    @property
    def fixed_shunts(self) -> list[ShuntDevice]:
        return [d for d in self.shunts if d.fixed]

    @property
    def switched_shunts(self) -> list[ShuntDevice]:
        return [d for d in self.shunts if not d.fixed]

    def _load_mustoff(self) -> np.ndarray:
        """Boolean (n_hours, n_gen) mask of conventional-unit outages."""
        n_hours = 366 * HOURS
        mask = np.zeros((n_hours, self.n_gen), dtype=bool)
        path = self.root / "mustoff/mustoff.csv"
        if not path.exists():
            return mask
        df = _csv(path)
        row_of = {g: i for i, g in enumerate(self.gen_ids)}
        for r in df.itertuples(index=False):
            ident = str(r.id)
            if not ident.isdigit() or int(ident) not in row_of:
                continue  # hydro / psh outages are already in the bus profiles
            a = (int(r.off_start_day) - 1) * HOURS + int(r.off_start_time) - 1
            b = (int(r.off_end_day) - 1) * HOURS + int(r.off_end_time)
            mask[a:b, row_of[int(ident)]] = True
        return mask

    # ------------------------------------------------------------------
    def _pivot(self, df: pd.DataFrame, col: str, key: str = "bus_id") -> np.ndarray:
        p = df.pivot(index="hour", columns=key, values=col).sort_index()
        if len(p) != HOURS:
            raise ValueError(f"expected {HOURS} hours, got {len(p)}")
        return p.to_numpy(float)

    def day(self, day: int) -> DayProfile:
        prof = self.root / "profile"
        dem = _csv(prof / f"demand/demand_{day}.csv")
        ren = _csv(prof / f"renewables/renewables_{day}.csv")
        com = _csv(prof / f"commitment_decision/commitment_decision_{day}.csv")
        for df in (dem, ren):
            if list(np.sort(df["bus_id"].unique())) != list(self.bus_ids):
                raise ValueError(f"day {day}: bus set mismatch")
        com = com[com["generator_id"].isin(self.gen_ids)]
        commit = com.pivot(index="hour", columns="generator_id", values="status").sort_index()
        commit = commit.reindex(columns=self.gen_ids).fillna(0).to_numpy(float) > 0.5
        h0 = (day - 1) * HOURS
        commit &= ~self.mustoff[h0 : h0 + HOURS]
        return DayProfile(
            day=day,
            demand_p=self._pivot(dem, "demandP"),
            demand_q=self._pivot(dem, "demandQ"),
            pv=self._pivot(ren, "pv_profile_ratio"),
            wind=self._pivot(ren, "wind_profile_ratio"),
            hydro=self._pivot(ren, "hydro_profile_ratio"),
            psh=self._pivot(ren, "psh_profile_ratio"),
            commitment=commit,
        )

    def nominal_kv(self) -> np.ndarray:
        return self.case["bus"][:, 9].astype(int)
