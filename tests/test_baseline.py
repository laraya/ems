"""Tests of the pandapower baseline load flow (``ems.baseline``).

The integration tests need the KPG 193 data at ``$KPG193_ROOT`` or ``data/kpg-193``.
"""

import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from ems.baseline.config import BaselineConfig
from ems.baseline.report import _runs

ROOT = Path(os.environ.get("KPG193_ROOT", Path(__file__).parents[1] / "data/kpg-193"))
HAS_DATA = (ROOT / "kpg193_v2_0_0_2025").is_dir()
needs_data = pytest.mark.skipif(not HAS_DATA, reason="KPG 193 data not available")


def test_runs_finds_contiguous_intervals():
    idx = pd.date_range("2025-01-01", periods=8, freq="h")
    m = pd.Series([False, True, True, False, True, False, True, True], index=idx)
    assert _runs(m) == [(idx[1], idx[2], 2), (idx[4], idx[4], 1), (idx[6], idx[7], 2)]
    assert _runs(pd.Series(False, index=idx)) == []


def test_config_defaults_and_toml(tmp_path):
    cfg = BaselineConfig()
    assert {k: (v.vmin, v.vmax) for k, v in cfg.voltage_limits.items()} == {
        154: (0.95, 1.05), 345: (0.95, 1.05), 765: (0.95, 1.05)}
    p = tmp_path / "c.toml"
    p.write_text('hvdc_q_mode = "pv"\n[voltage_limits.154]\nvmin = 0.9\nvmax = 1.1\n')
    c = BaselineConfig.from_toml(p)
    assert c.hvdc_q_mode == "pv" and c.voltage_limits[154].vmax == 1.1
    with pytest.raises(ValueError):
        BaselineConfig.from_dict({"hvdc_q_mode": "bogus"})


@pytest.fixture(scope="module")
def model():
    if not HAS_DATA:
        pytest.skip("KPG 193 data not available")
    from ems.baseline.network import BaselineModel
    from ems.vsc.dataset import KPGDataset

    cfg = BaselineConfig(data_root=ROOT)
    return BaselineModel(KPGDataset(cfg.year_root, cfg.year), cfg)


@needs_data
def test_network_reproduces_case_operating_point(model):
    """With the case's own operating point the pandapower load flow must match
    the MATPOWER solution (validates the line / impedance modelling)."""
    import copy

    import pandapower as pp

    ds, net = model.ds, copy.deepcopy(model.net)
    c = ds.case
    net.gen.loc[model.conv_idx, "p_mw"] = c["gen"][:, 1]
    net.gen.loc[model.conv_idx, "in_service"] = c["gen"][:, 7] > 0
    net.gen.loc[model.hyd_idx, "in_service"] = False
    net.load.loc[model.load_idx, "p_mw"] = c["bus"][:, 2]
    net.load.loc[model.load_idx, "q_mvar"] = c["bus"][:, 3]
    net.shunt["q_mvar"] = 0.0  # the case leaves the fixed shunts out
    net.gen["slack"] = False
    ref = np.flatnonzero((model.conv_bus == model.ref_bus) & (c["gen"][:, 7] > 0))[0]
    net.gen.loc[model.conv_idx[ref], "slack"] = True
    pp.runpp(net, algorithm="nr", init="flat", enforce_q_lims=False, distributed_slack=False,
             tolerance_mva=1e-8)
    vm = net.res_bus.loc[ds.bus_ids, "vm_pu"].to_numpy()
    assert np.abs(vm - c["bus"][:, 7]).max() < 1e-6
    assert np.isclose(net.res_gen.at[model.conv_idx[ref], "p_mw"], c["gen"][ref, 1], atol=1e-3)


@needs_data
def test_one_hour_respects_limits(model):
    """2025-01-01 01:00: converges, the distributed slack stays inside Pmin /
    Pmax, and every regulated bus is consistent with its reactive limits."""
    prof = model.ds.day(1)
    info = model.set_hour(prof, 1)
    ok, _ = model.run(warm=False)
    assert ok
    r = model.results(info)
    assert r["n_units_p_outside_limits"] == 0
    assert 0 < r["losses_mw"] < 2000
    g, net = r["gens"], model.net
    for b, grp in g.groupby("bus"):
        v, vset = net.res_bus.at[b, "vm_pu"], grp.vm_pu.iloc[0]
        q = grp.q_mvar_res.sum()
        if r["q_limited"][grp.index].all():
            # at Qmax the voltage must not exceed the set-point, at Qmin not fall below it
            at_max = np.isclose(q, grp.max_q_mvar.sum(), atol=1e-3)
            assert (v <= vset + 1e-5) if at_max else (v >= vset - 1e-5)
        else:
            assert abs(v - vset) < 1e-6
            assert grp.min_q_mvar.sum() - 1e-3 <= q <= grp.max_q_mvar.sum() + 1e-3 or b == net.gen.at[
                model.slack_gen, "bus"]


def test_month_ranges():
    from ems.baseline.report import _ranges

    assert _ranges([1, 2, 3, 5, 7, 8]) == "1–3, 5, 7–8"
    assert _ranges(list(range(1, 13))) == "1–12"
    assert _ranges([]) == ""


def test_engine_option():
    assert BaselineConfig.from_dict({"engine": "openloadflow"}).engine == "openloadflow"
    with pytest.raises(ValueError):
        BaselineConfig.from_dict({"engine": "bogus"})


@needs_data
def test_openloadflow_matches_pandapower(model):
    """Same hour on both engines: identical model, so the voltages agree to
    load-flow tolerance and the same units sit at a reactive limit."""
    pytest.importorskip("pypowsybl")
    from ems.baseline.olf import OLFModel

    olf = OLFModel(model.ds, model.cfg)
    for day, hour in ((1, 1), (68, 9)):  # 2025-03-09 08:00: reference bus 190 at Qmin
        prof = model.ds.day(day)
        ia, ib = model.set_hour(prof, hour), olf.set_hour(prof, hour)
        assert model.run(warm=False)[0] and olf.run(warm=False)[0]
        ra, rb = model.results(ia), olf.results(ib)
        assert np.abs(ra["vm"] - rb["vm"]).max() < 5e-4
        qa = set(ra["gens"].name[ra["q_limited"]])
        qb = set(rb["gens"].name[rb["q_limited"]])
        assert len(qa ^ qb) <= 1
        assert abs(ra["losses_mw"] - rb["losses_mw"]) < 5


@needs_data
def test_matpower_matches_pandapower(model):
    """MATPOWER 8 (Octave) on the same hour: the KPG case is used as is, the
    outer loops are the same, so the voltages agree to load-flow tolerance."""
    pytest.importorskip("oct2py")
    pytest.importorskip("matpower")
    import shutil

    if not shutil.which("octave-cli") and not shutil.which("octave"):
        pytest.skip("GNU Octave not installed")
    from ems.baseline.mpw import MatpowerModel

    mp = MatpowerModel(model.ds, model.cfg)
    for day, hour in ((1, 1), (68, 17)):  # 03-09 16:00: reference moves to a bus with two units
        prof = model.ds.day(day)
        ia, ib = model.set_hour(prof, hour), mp.set_hour(prof, hour)
        assert model.run(warm=False)[0] and mp.run(warm=False)[0]
        ra, rb = model.results(ia), mp.results(ib)
        assert np.abs(ra["vm"] - rb["vm"]).max() < 5e-4
        assert set(ra["gens"].name[ra["q_limited"]]) == set(rb["gens"].name[rb["q_limited"]])
        assert abs(ra["losses_mw"] - rb["losses_mw"]) < 2
        assert rb["n_units_p_outside_limits"] == 0


@needs_data
def test_native_engines_single_slack():
    """Engines "as is" (own algorithms, single slack): pandapower runpp and
    MATPOWER runpf solve the same equations, so an hour in which no reference
    bus reaches its reactive limit gives the same voltages."""
    pytest.importorskip("oct2py")
    pytest.importorskip("matpower")
    import shutil

    if not shutil.which("octave-cli") and not shutil.which("octave"):
        pytest.skip("GNU Octave not installed")
    from ems.baseline.mpw import MatpowerModel
    from ems.baseline.network import BaselineModel
    from ems.vsc.dataset import KPGDataset

    cfg = BaselineConfig(data_root=ROOT, native=True, distributed_slack=False)
    ds = KPGDataset(cfg.year_root, cfg.year)
    a, b = BaselineModel(ds, cfg), MatpowerModel(ds, cfg)
    prof = ds.day(1)
    ia, ib = a.set_hour(prof, 1), b.set_hour(prof, 1)
    assert a.run(warm=False)[0] and b.run(warm=False)[0]
    ra, rb = a.results(ia), b.results(ib)
    assert np.abs(ra["vm"] - rb["vm"]).max() < 1e-8
    assert abs(ra["slack_mw"] - rb["slack_mw"]) < 1e-3
    with pytest.raises(ValueError):
        MatpowerModel(ds, BaselineConfig(data_root=ROOT, native=True, distributed_slack=True))


@needs_data
def test_shunt_relief_one_hour():
    """2025-12-22 14:00, the smallest baseline violation (Sinan 139 at 1.05011
    pu): switching in the Yeongam reactor alone clears it."""
    from ems.baseline.shunt_relief import ShuntRelief

    sr = ShuntRelief(BaselineConfig(data_root=ROOT))
    sr.reproduce(356, 15)
    base = sr.evaluate(())
    assert base.n_viol == 1 and sr.ds.bus_ids[np.argmax(base.vm)] == 139
    n, sols, _, _ = sr.search(max_ops=1)
    assert n == 1 and len(sols) == 1
    (k, s), = sols[0].ops
    assert sr.dev[k].bus_id == 136 and sr.dev[k].steps[s] == -200


@needs_data
def test_shunt_relief_matpower_largest_violation():
    """2025-05-04 08:00, the largest baseline violation (13 buses, MATPOWER
    engine): the Yeongam reactor leaves Sinan and Pyeongtaek; a hypothetical
    shunt is cleared again by the next call."""
    pytest.importorskip("oct2py")
    pytest.importorskip("matpower")
    import shutil

    if not shutil.which("octave-cli") and not shutil.which("octave"):
        pytest.skip("GNU Octave not installed")
    from ems.baseline.shunt_relief import ShuntRelief

    sr = ShuntRelief(BaselineConfig(data_root=ROOT, engine="matpower"))
    sr.reproduce(124, 9)
    base = sr.evaluate(())
    assert base.n_viol == 13
    k = next(k for k, d in enumerate(sr.dev) if d.bus_id == 136)
    c = sr.evaluate(((k, 1),))
    left = {int(sr.ds.bus_ids[i]) for i in np.flatnonzero(c.vm > sr.vmax + 1e-4)}
    assert left == {51, 139}
    sr.evaluate_q({}, {51: -300.0})
    again = sr.evaluate(())
    assert np.abs(again.vm - base.vm).max() < 1e-8


@needs_data
def test_shunt_relief_solve_hour():
    """Per-hour search of the year run: the smallest violation is cleared by the
    Yeongam reactor alone (pandapower engine)."""
    from ems.baseline.shunt_relief import ShuntRelief

    sr = ShuntRelief(BaselineConfig(data_root=ROOT))
    sr.reproduce(356, 15)
    r = sr.solve_hour()
    assert r["base"].n_viol == 1 and len(r["solutions"]) == 1
    (k, _), = r["solutions"][0].ops
    assert sr.dev[k].bus_id == 136
    sr.restore_base()
    assert np.abs(sr.evaluate(()).vm - r["base"].vm).max() < 1e-8


@needs_data
def test_q_rounds_fake_overvoltage():
    """2025-06-09 19:00: replaying MATPOWER's pf.enforce_q_lims round by round
    gives runpf's own result; Gwangyang (134) is fixed at Qmax in round 1 and
    ends above its set-point, which the corrected engine does not reproduce."""
    pytest.importorskip("oct2py")
    pytest.importorskip("matpower")
    import shutil

    if not shutil.which("octave-cli") and not shutil.which("octave"):
        pytest.skip("GNU Octave not installed")
    from ems.baseline.q_rounds import analyse, tables

    native = BaselineConfig(data_root=ROOT, engine="matpower", native=True, distributed_slack=False)
    a = analyse(pd.Timestamp("2025-06-09 19:00").to_pydatetime(), native, BaselineConfig(data_root=ROOT, engine="matpower"), None)
    assert a["dv_check"] < 1e-9
    assert a["watch"] == [133, 134, 137]
    _, units, _, summary = tables(a)
    g = units.set_index("unit")
    assert (g.loc[["G144", "G145", "G146"], "converted_round"] == 1).all()
    assert g.loc["G144", "v_bus_runpf_pu"] > 1.05 > g.loc["G144", "v_bus_corrected_pu"]
    assert summary["buses_over_corrected"] == []


@needs_data
def test_q_rounds_one_at_a_time():
    """pf.enforce_q_lims = 2 at 2025-06-09 19:00: the replay matches runpf,
    the Suncheon hydro unit (largest violation) is fixed first and Gwangyang
    stays voltage-controlled, so no bus violates."""
    pytest.importorskip("oct2py")
    pytest.importorskip("matpower")
    import shutil

    if not shutil.which("octave-cli") and not shutil.which("octave"):
        pytest.skip("GNU Octave not installed")
    from ems.baseline.q_rounds import analyse, tables

    native = BaselineConfig(data_root=ROOT, engine="matpower", native=True, distributed_slack=False, enforce_q_lims=2)
    a = analyse(pd.Timestamp("2025-06-09 19:00").to_pydatetime(), native,
                BaselineConfig(data_root=ROOT, engine="matpower"), [133, 134, 137])
    assert a["dv_check"] < 1e-9
    _, units, _, summary = tables(a)
    g = units.set_index("unit")
    assert g.loc["H133", "converted_round"] == 1
    assert g.loc[["G144", "G145", "G146"], "converted_round"].isna().all()
    assert all(n == 1 for k, n in summary["n_converted"].items() if int(k) < len(summary["n_converted"]))
    assert summary["buses_over_runpf"] == []
