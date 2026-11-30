"""Tests of the OpenReac pipeline (pypowsybl required; OpenReac itself only
when AMPL is configured in ~/.itools/config.yml)."""

import os
from pathlib import Path

import numpy as np
import pytest

pp = pytest.importorskip("pypowsybl")

from ems.openreac.config import ORConfig  # noqa: E402
from ems.openreac.dispatch import economic_dispatch  # noqa: E402

ROOT = Path(os.environ.get("KPG193_ROOT", Path(__file__).parents[1] / "data/kpg-193"))
HAS_DATA = (ROOT / "kpg193_v2_0_0_2025").is_dir()
ITOOLS = Path.home() / ".itools/config.yml"
HAS_AMPL = ITOOLS.exists() and "ampl:" in ITOOLS.read_text()
try:
    from ems.openreac.pyomo_reac import find_ipopt

    IPOPT = find_ipopt()
except (ImportError, FileNotFoundError):
    IPOPT = None


def test_dispatch_equal_lambda():
    a, b = np.array([0.01, 0.02]), np.array([10.0, 10.0])
    r = economic_dispatch(a, b, [0, 0], [500, 500], [True, True], 300)
    assert r.status == "ok" and np.isclose(r.p.sum(), 300)
    assert np.isclose(2 * a[0] * r.p[0] + b[0], 2 * a[1] * r.p[1] + b[1], atol=1e-3)


def test_dispatch_limits():
    r = economic_dispatch([0.01], [10], [100], [200], [True], 50)
    assert r.status == "min_gen_excess" and r.p[0] == 100
    r = economic_dispatch([0.01, 0.01], [10, 10], [0, 0], [100, 100], [True, False], 150)
    assert r.status == "shortage" and r.p[0] == 100 and r.p[1] == 0


@pytest.fixture(scope="module")
def model():
    if not HAS_DATA:
        pytest.skip("KPG 193 data not available")
    from ems.openreac.runner import HourlyModel
    from ems.vsc.dataset import KPGDataset

    cfg = ORConfig(data_root=ROOT, mode="baseline")
    return HourlyModel(KPGDataset(cfg.year_root, cfg.year), cfg)


def test_network_reproduces_case_operating_point(model):
    """With the case's own operating point the IIDM load flow must match the
    MATPOWER solution (validates the voltage-class transformer modelling)."""
    ds, n = model.ds, model.n
    c = ds.case
    n.clone_variant("InitialState", "check", True)
    n.set_working_variant("check")
    g = c["gen"]
    n.update_generators(id=model.conv_ids, target_p=g[:, 1], connected=(g[:, 7] > 0).tolist(),
                        target_v=model.conv_vset)
    hyd = model.hydro_ids + model.psh_ids
    n.update_generators(id=hyd, connected=[False] * len(hyd))
    n.update_loads(id=[f"L{b}" for b in ds.bus_ids], p0=c["bus"][:, 2], q0=c["bus"][:, 3])
    n.update_shunt_compensators(id=[f"SH{d.bus_id}" for d in ds.shunts], section_count=[0] * len(ds.shunts))
    r = pp.loadflow.run_ac(n, pp.loadflow.Parameters(distributed_slack=False, use_reactive_limits=False))
    assert r[0].status.name == "CONVERGED"
    b = n.get_buses().set_index("voltage_level_id")
    vm = b.loc[[f"VL{x}" for x in ds.bus_ids], "v_mag"].to_numpy() / model.kv
    assert np.abs(vm - c["bus"][:, 7]).max() < 2e-4
    n.set_working_variant("InitialState")


def test_baseline_hour(model):
    info = model.set_hour(model.ds.day(1), 1, None)
    assert info["dispatch_status"] == "ok"
    lf = model.loadflow()
    assert lf["status"] == "CONVERGED"
    assert 0.9 < lf["vm"].min() and lf["vm"].max() < 1.1


@pytest.mark.skipif(IPOPT is None, reason="Ipopt executable not found")
def test_pyomo_reac_matches_load_flow(model):
    """The Pyomo port's optimal voltages must satisfy the AC load flow."""
    from ems.openreac import pyomo_reac

    ds, n = model.ds, model.n
    model.set_hour(ds.day(100), 13, [0] * len(model.switched))
    model._set_limits(model.band_vmin, model.band_vmax)
    pp.loadflow.run_ac(n, model.lf_params)
    # shunts fixed: with variable shunts the applied (rounded) sections differ
    r = pyomo_reac.solve(n, pyomo_reac.ReacOptions(ipopt_executable=IPOPT), None)
    assert r.ok, r.status
    assert r.slack_pos_mvar < 1 and r.slack_neg_mvar < 1
    assert (r.vm >= 0.9999).all() and (r.vm <= 1.0401).all()  # 1.00-1.04 band (incl. aux buses)
    pyomo_reac.apply(n, r)
    params = pp.loadflow.Parameters(distributed_slack=False, use_reactive_limits=False)
    assert pp.loadflow.run_ac(n, params)[0].status.name == "CONVERGED"
    b = n.get_buses()
    vm_lf = b.v_mag / n.get_voltage_levels().loc[b.voltage_level_id, "nominal_v"].to_numpy()
    assert (vm_lf - r.vm[vm_lf.index]).abs().max() < 2e-4


@pytest.mark.skipif(IPOPT is None, reason="Ipopt executable not found")
def test_reactive_opf_hour_pyomo(model):
    model.cfg.mode = "openreac"
    model.cfg.backend = "pyomo"
    model.cfg.ipopt_executable = IPOPT
    model.set_hour(model.ds.day(1), 1, None)
    ok, relax, ind = model.openreac(variable_shunts=True)
    assert ok, ind
    assert model.loadflow()["status"] == "CONVERGED"


@pytest.mark.skipif(not HAS_AMPL, reason="AMPL not configured for OpenReac")
def test_openreac_hour_ampl(model):
    model.cfg.mode = "openreac"
    model.cfg.backend = "ampl"
    model.set_hour(model.ds.day(1), 1, None)
    ok, relax, _ = model.openreac(variable_shunts=True)
    assert ok, relax
    assert model.loadflow()["status"] == "CONVERGED"
