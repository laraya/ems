"""Integration tests against the KPG 193 2025 data set.

Skipped unless the data is available at ``$KPG193_ROOT`` or ``data/kpg-193``.
"""

import os
from pathlib import Path

import numpy as np
import pytest

from ems.vsc.config import VSCConfig
from ems.vsc.dataset import KPGDataset
from ems.vsc.network import SHUNT, build_hour
from ems.vsc.solver import apply_switched_shunts, shunt_targets, stage1, stage2, verify_pf

ROOT = Path(os.environ.get("KPG193_ROOT", Path(__file__).parents[1] / "data/kpg-193"))
pytestmark = pytest.mark.skipif(not (ROOT / "kpg193_v2_0_0_2025").is_dir(), reason="KPG 193 data not available")


@pytest.fixture(scope="module")
def ds():
    cfg = VSCConfig(data_root=ROOT)
    return KPGDataset(cfg.year_root, cfg.year)


def test_dataset_shapes(ds):
    assert ds.n_bus == 193 and ds.n_gen == 190 and ds.n_days == 365
    assert len(ds.fixed_shunts) == 8 and len(ds.switched_shunts) == 13
    p = ds.day(1)
    assert p.demand_p.shape == (24, 193) and p.commitment.shape == (24, 190)


def test_hour1_net_load_matches_case(ds):
    """The case's Pd is the 2025-01-01 hour-1 net load (README)."""
    cfg = VSCConfig(data_root=ROOT)
    net = build_hour(ds, ds.day(1), 1, cfg)
    # case Pd = demand - solar - wind - hydro - psh; our bus Pd keeps hydro/psh
    # as generators and adds the HVDC terminals, so compare totals accordingly
    hp = net.ppc["gen"][(net.kind == "hydro") | (net.kind == "psh"), 1].sum()
    assert np.isclose(net.ppc["bus"][:, 2].sum() - hp, ds.case["bus"][:, 2].sum(), atol=1e-3)


def test_one_hour_end_to_end(ds):
    cfg = VSCConfig(data_root=ROOT)
    kv = ds.nominal_kv()
    net = build_hour(ds, ds.day(1), 1, cfg)
    s1 = stage1(net, cfg, kv)
    assert s1.success
    tgt = shunt_targets(net, s1, len(ds.switched_shunts))
    # round each target to the nearest step
    mvar = np.array([min(d.steps, key=lambda s: abs(s - t)) for d, t in zip(ds.switched_shunts, tgt)])
    ppc = apply_switched_shunts(net, mvar, ds.bus_index, ds.switched_shunts)
    s2 = stage2(net, ppc, s1.result["gen"][net.kind != SHUNT, 1], s1.result["bus"][:, 7], cfg, kv)
    assert s2.success
    vset = s2.result["bus"][:, 7]
    pf = verify_pf({**ppc, "gen": s2.result["gen"]}, vset)
    assert pf.converged
    assert np.abs(pf.vm - vset).max() < 1e-3
    assert 0 < s2.info["losses_mw"] < 2000
