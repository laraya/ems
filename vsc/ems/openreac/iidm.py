"""Build a PowSyBl IIDM network of KPG 193 with real nominal voltages.

The stock MATPOWER importer gives every voltage level a nominal voltage of
1 kV, which distorts OpenReac's voltage-level handling and the units of shunt
susceptances. The network is therefore built element by element:

* one substation / bus-breaker voltage level / bus per KPG bus, nominal voltage
  = ``baseKV`` (154, 345, 765 kV)
* branches -> lines at their own voltage (``voltage_kv`` of the line
  metadata). Where a line ends at a bus of another nominal voltage (KPG 193
  lumps each substation into one bus and leaves its transformers out, i.e.
  ideal), the line ends at an auxiliary bus of the line voltage inside that
  substation, joined to the bus by a 1.0 pu voltage-class transformer (see
  ``build_network``)
* conventional units ``G<gen_id>``, hydro ``H<bus>``, pumped storage ``P<bus>``
* one load per bus ``L<bus>`` (demand minus solar/wind), HVDC terminals as
  fixed loads ``DC<k>F`` / ``DC<k>T``
* optional on-load tap changers on the auxiliary voltage-class transformers
  (``cfg.tap_control``; the transformers then get a leakage reactance, see
  ``aux_x_pu``)
* fixed shunts (one section) and switched shunts (non-linear sections with the
  cumulative steps of the bus metadata) ``SH<bus>``
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pypowsybl as pp

from ems.vsc.dataset import KPGDataset

from .config import ORConfig

BUS, PD, QD, BASE_KV, VMAX, VMIN = 0, 2, 3, 9, 11, 12
F_BUS, T_BUS, BR_R, BR_X, BR_B, RATE_A, BR_STATUS = 0, 1, 2, 3, 4, 5, 10
TX_X_PU = 1e-5  # reactance of the auxiliary voltage-class transformers
G_BUS, G_PG, G_QMAX, G_QMIN, G_VG, G_STATUS, G_PMAX, G_PMIN = 0, 1, 3, 4, 5, 7, 8, 9


def vl_id(bus: int) -> str:
    return f"VL{bus}"


def bus_id(bus: int) -> str:
    return f"B{bus}"


def conv_gen_id(gen_id: int) -> str:
    return f"G{gen_id}"


def shunt_id(bus: int) -> str:
    return f"SH{bus}"


def build_network(ds: KPGDataset, cfg: ORConfig) -> pp.network.Network:
    case = ds.case
    base = float(case["baseMVA"])
    bus = case["bus"]
    kv = {int(b): float(k) for b, k in zip(bus[:, BUS], bus[:, BASE_KV])}
    n = pp.network.create_empty(f"kpg193_{ds.year}")

    ids = [int(b) for b in bus[:, BUS]]
    n.create_substations(id=[f"S{b}" for b in ids])
    vmin, vmax = voltage_limits(ds, cfg)
    n.create_voltage_levels(
        id=[vl_id(b) for b in ids],
        substation_id=[f"S{b}" for b in ids],
        topology_kind=["BUS_BREAKER"] * len(ids),
        nominal_v=[kv[b] for b in ids],
        low_voltage_limit=[vmin[i] * kv[b] for i, b in enumerate(ids)],
        high_voltage_limit=[vmax[i] * kv[b] for i, b in enumerate(ids)],
    )
    n.create_buses(id=[bus_id(b) for b in ids], voltage_level_id=[vl_id(b) for b in ids])

    # ---- branches --------------------------------------------------------
    # PowSyBl cannot solve a line joining two nominal voltages, and a
    # transformer must stay inside one substation. Each line is therefore
    # built at its own voltage (line_voltages); at an end whose bus has another
    # nominal voltage it stops at an auxiliary bus of the line voltage inside
    # that substation, joined to the bus by a voltage-class transformer
    # TX<bus>x<line kV> shared by all lines of that voltage at the bus.
    # With a 1.0 ratio and negligible impedance (TX_X_PU, no tap control) this
    # reproduces the KPG case, where the transformers are ideal.
    line_kv = line_voltages(ds, cfg)
    lines, aux, aux_rating = [], {}, {}

    def end(b: int, lkv: float, rating: float) -> tuple[str, str]:
        if kv[b] == lkv:
            return vl_id(b), bus_id(b)
        aux_rating[(b, lkv)] = aux_rating.get((b, lkv), 0.0) + rating
        return aux.setdefault((b, lkv), (f"VL{b}x{int(lkv)}", f"B{b}x{int(lkv)}"))

    for k, br in enumerate(case["branch"]):
        f, t = int(br[F_BUS]), int(br[T_BUS])
        if br[BR_STATUS] <= 0:
            continue
        lkv = line_kv[k]
        zb = lkv ** 2 / base
        vl1, b1 = end(f, lkv, br[RATE_A])
        vl2, b2 = end(t, lkv, br[RATE_A])
        lines.append(dict(id=f"LN{k + 1}", voltage_level1_id=vl1, bus1_id=b1,
                          voltage_level2_id=vl2, bus2_id=b2,
                          r=br[BR_R] * zb, x=br[BR_X] * zb, g1=0.0, g2=0.0,
                          b1=br[BR_B] / 2 / zb, b2=br[BR_B] / 2 / zb))
    if aux:
        keys = list(aux)
        n.create_voltage_levels(
            id=[aux[k][0] for k in keys], substation_id=[f"S{t}" for t, _ in keys],
            topology_kind=["BUS_BREAKER"] * len(keys), nominal_v=[v for _, v in keys],
            low_voltage_limit=[0.8 * v for _, v in keys], high_voltage_limit=[1.2 * v for _, v in keys])
        n.create_buses(id=[aux[k][1] for k in keys], voltage_level_id=[aux[k][0] for k in keys])
        n.create_2_windings_transformers(
            id=[f"TX{t}x{int(v)}" for t, v in keys],
            voltage_level1_id=[aux[k][0] for k in keys], bus1_id=[aux[k][1] for k in keys],
            voltage_level2_id=[vl_id(t) for t, _ in keys], bus2_id=[bus_id(t) for t, _ in keys],
            rated_u1=[v for _, v in keys], rated_u2=[kv[t] for t, _ in keys],
            r=[0.0] * len(keys), x=[aux_x_pu(aux_rating[k], cfg, base) * kv[k[0]] ** 2 / base for k in keys],
            g=[0.0] * len(keys), b=[0.0] * len(keys))
    n.create_lines(pd.DataFrame(lines).set_index("id"))
    if aux and cfg.tap_control:
        add_tap_changers(n, [f"TX{t}x{int(v)}" for t, v in keys], [kv[t] for t, _ in keys], cfg)

    # ---- loads (updated hourly) -------------------------------------------
    load_ids = [f"L{b}" for b in ids]
    n.create_loads(id=load_ids, voltage_level_id=[vl_id(b) for b in ids], bus_id=[bus_id(b) for b in ids],
                   p0=bus[:, PD], q0=bus[:, QD])
    dcl = case.get("dcline", np.zeros((0, 7)))
    dc_rows = []
    for k, dc in enumerate(dcl):
        if dc[2] <= 0:
            continue
        f, t = int(dc[0]), int(dc[1])
        qf = abs(dc[3]) / 2 if cfg.hvdc_q_mode == "case" else 0.0
        qt = abs(dc[4]) / 2 if cfg.hvdc_q_mode == "case" else 0.0
        dc_rows += [(f"DC{k + 1}F", f, dc[3], -qf), (f"DC{k + 1}T", t, -dc[4], -qt)]
    if dc_rows:
        n.create_loads(id=[r[0] for r in dc_rows], voltage_level_id=[vl_id(r[1]) for r in dc_rows],
                       bus_id=[bus_id(r[1]) for r in dc_rows], p0=[r[2] for r in dc_rows],
                       q0=[r[3] for r in dc_rows])

    # ---- generators ----------------------------------------------------------
    g = case["gen"]
    gb = g[:, G_BUS].astype(int)
    rows = []
    for i, gid in enumerate(ds.gen_ids):
        b = int(gb[i])
        rows.append(dict(id=conv_gen_id(int(gid)), voltage_level_id=vl_id(b), bus_id=bus_id(b),
                         energy_source="THERMAL" if ds.gen_types[i] != "Nuclear" else "NUCLEAR",
                         min_p=g[i, G_PMIN], max_p=g[i, G_PMAX], target_p=g[i, G_PMIN],
                         min_q=g[i, G_QMIN], max_q=g[i, G_QMAX], voltage_regulator_on=True,
                         target_v=g[i, G_VG] * kv[b], rated_s=g[i, G_PMAX]))
    for prefix, cap in (("H", ds.cap_hydro), ("P", ds.cap_psh)):
        for i in np.flatnonzero(cap > 0):
            b = int(ds.bus_ids[i])
            q = cfg.hydro_q_ratio * cap[i]
            # pumped storage may pump below -Pmax (see KPG README)
            pmin = -2.0 * cap[i] if prefix == "P" else 0.0
            rows.append(dict(id=f"{prefix}{b}", voltage_level_id=vl_id(b), bus_id=bus_id(b),
                             energy_source="HYDRO", min_p=pmin, max_p=cap[i], target_p=0.0,
                             min_q=-q, max_q=q, voltage_regulator_on=True, target_v=kv[b],
                             rated_s=cap[i]))
    gdf = pd.DataFrame(rows).set_index("id")
    n.create_generators(gdf.drop(columns=["min_q", "max_q"]))
    n.create_minmax_reactive_limits(gdf[["min_q", "max_q"]])

    # ---- shunts ----------------------------------------------------------------
    sh, sections = [], []
    for dev in ds.shunts:
        b = dev.bus_id
        steps = list(dev.steps)
        sid = shunt_id(b)
        # IIDM sections are cumulative from section 1; section_count 0 = all off.
        nonzero = steps[1:] if steps[0] == 0 else steps
        sh.append(dict(id=sid, voltage_level_id=vl_id(b), bus_id=bus_id(b), model_type="NON_LINEAR",
                       section_count=0 if steps[0] == 0 else 1))
        for q in nonzero:
            sections.append(dict(id=sid, g=0.0, b=q / kv[b] ** 2))  # Mvar / kV^2 = S
    n.create_shunt_compensators(pd.DataFrame(sh).set_index("id"),
                                non_linear_model_df=pd.DataFrame(sections).set_index("id"))
    return n


def line_voltages(ds: KPGDataset, cfg: ORConfig) -> np.ndarray:
    """Nominal voltage (kV) at which each case branch is built.

    ``aux_transformer_placement = "line_voltage"``: the ``voltage_kv`` of the
    line metadata. 392 of the 746 KPG 193 (2025) lines end at a bus of another
    nominal voltage: the 346 routes between 154/345/765 kV buses (always 154 or
    345 kV lines) and 46 154 kV lines between two 345 kV buses. Their reactance
    per km equals that of ordinary lines of the same voltage, so the case holds
    no transformer impedance.

    ``"to_bus"`` (results before this option): the from-bus voltage, so the
    transformer sits at the to-bus. KPG 193 lists every branch from the lower
    to the higher bus number, so this placement follows the bus numbering."""
    case = ds.case
    bus = case["bus"]
    kv = {int(b): float(k) for b, k in zip(bus[:, BUS], bus[:, BASE_KV])}
    f_bus = case["branch"][:, F_BUS].astype(int)
    if cfg.aux_transformer_placement == "to_bus":
        return np.array([kv[f] for f in f_bus])
    path = Path(ds.root) / f"network/metadata/line_metadata/line_metadata_{ds.year}.csv"
    meta = pd.read_csv(path, encoding="utf-8-sig")
    t_bus = case["branch"][:, T_BUS].astype(int)
    if len(meta) != len(f_bus) or not ((meta.fbus.to_numpy() == f_bus) & (meta.tbus.to_numpy() == t_bus)).all():
        raise ValueError(f"{path} does not match the case branches")
    return meta.voltage_kv.to_numpy(dtype=float)


def aux_x_pu(rating_mva: float, cfg: ORConfig, base: float = 100.0) -> float:
    """Reactance (pu on ``base``) of an auxiliary voltage-class transformer.

    Without tap control the transformer is ideal (TX_X_PU), which reproduces
    the KPG case. With tap control a leakage reactance is required - with a
    near-zero impedance, taps that differ by one step around a loop drive
    huge circulating currents. It is ``tap_transformer_xk`` (pu on the
    transformer's own rating) with the rating taken as the sum of the rateA
    of the lines the transformer feeds (an assumption: KPG 193 has no
    transformer data)."""
    if not cfg.tap_control:
        return TX_X_PU
    rating = rating_mva if rating_mva > 0 else 1000.0
    return cfg.tap_transformer_xk * base / rating


def tap_steps(cfg: ORConfig) -> np.ndarray:
    """rho of each tap position (position 0 = lowest ratio)."""
    if cfg.tap_positions < 2:
        raise ValueError("tap_positions must be >= 2")
    return np.linspace(cfg.tap_rho_min, cfg.tap_rho_max, cfg.tap_positions)


def neutral_tap(cfg: ORConfig) -> int:
    return int(np.argmin(np.abs(tap_steps(cfg) - 1.0)))


def add_tap_changers(n: pp.network.Network, ids: list[str], kv2: list[float], cfg: ORConfig) -> None:
    """Non-regulating on-load ratio tap changers (positions set by the optimiser).

    A voltage regulation target (side 2 nominal voltage) is stored but not
    activated; PowSyBl needs it to be defined."""
    rho = tap_steps(cfg)
    rtc = pd.DataFrame({"tap": neutral_tap(cfg), "low_tap": 0, "oltc": True, "regulating": False,
                        "regulation_mode": "VOLTAGE", "regulated_side": "TWO",
                        "regulation_value": kv2, "target_deadband": 0.0},
                       index=pd.Index(ids, name="id"))
    steps = pd.DataFrame({"id": np.repeat(ids, len(rho)), "rho": np.tile(rho, len(ids)),
                          "r": 0.0, "x": 0.0, "g": 0.0, "b": 0.0}).set_index("id")
    n.create_ratio_tap_changers(rtc, steps)


def voltage_limits(ds: KPGDataset, cfg: ORConfig) -> tuple[np.ndarray, np.ndarray]:
    """Per-bus (vmin, vmax) in pu: operating band if configured, else the case limits."""
    bus = ds.case["bus"]
    vmin, vmax = bus[:, VMIN].copy(), bus[:, VMAX].copy()
    for level, band in cfg.voltage_bands.items():
        sel = bus[:, BASE_KV].astype(int) == level
        vmin[sel] = band.vmin if band.vmin is not None else vmin[sel]
        vmax[sel] = band.vmax if band.vmax is not None else vmax[sel]
    return vmin, vmax


def shunt_step_mvar(ds: KPGDataset) -> dict[str, list[float]]:
    """IIDM section_count -> nominal Mvar, per switched shunt id."""
    return {shunt_id(d.bus_id): list(d.steps) for d in ds.switched_shunts}
