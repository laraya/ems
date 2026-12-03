"""Device tables: 13 switched shunts and the 95 auxiliary (OLTC) transformers."""
import json, os
import numpy as np, pandas as pd
KPG = os.environ.get("KPG193_ROOT", "data/kpg-193")
ROOT = f"{KPG}/kpg193_v2_0_0_2025/network/metadata"
# OpenReac tap-control results with the line-voltage transformer placement
# (claude/openreac-voltage-control: results_archive/openreac_tap_2025_band095)
ARCH = os.environ.get("OPF_RESULTS", "results/openreac_tap_2025_band095")
# ems.rl DEFAULT_TAPS (line-voltage placement)
RL_TAPS = ["TX53x345", "TX95x154", "TX82x345", "TX63x345", "TX62x345", "TX28x345", "TX159x154",
           "TX81x154", "TX82x154", "TX55x154", "TX50x345", "TX151x154", "TX73x154", "TX168x345",
           "TX68x154", "TX149x154", "TX175x345", "TX166x154", "TX80x154", "TX167x154"]

def load():
    b = pd.read_csv(f"{ROOT}/bus_metadata/bus_metadata_2025.csv", encoding="utf-8-sig").set_index("bus_id")
    l = pd.read_csv(f"{ROOT}/line_metadata/line_metadata_2025.csv", encoding="utf-8-sig")
    summ = json.load(open(f"{ARCH}/summary.json"))
    # switched shunts: step_0 = 0, cumulative steps after
    sh = b[b.shunt_type.notna() & (b.step_0_mvar.fillna(0) == 0)].copy()
    steps = sh[[f"step_{k}_mvar" for k in range(1, 5)]]
    sh["n_steps"] = steps.notna().sum(1)
    sh["max_mvar"] = steps.abs().max(1)
    sh["opf_switches_year"] = [summ["shunt_switches_per_year"][str(i)] for i in sh.index]
    # auxiliary transformers (ems.openreac aux_transformer_placement = "line_voltage"):
    # TX<bus>x<line kV> at every line end whose bus has another nominal voltage
    kv = b.base_kv
    ends = pd.concat([pd.DataFrame({"bus": l.fbus, "line_id": l.line_id, "kv_line": l.voltage_kv, "rateA": l.rateA_mva}),
                      pd.DataFrame({"bus": l.tbus, "line_id": l.line_id, "kv_line": l.voltage_kv, "rateA": l.rateA_mva})])
    ends["kv_bus"] = kv.loc[ends.bus].to_numpy()
    x = ends[ends.kv_line != ends.kv_bus].copy()
    x["tx"] = "TX" + x.bus.astype(str) + "x" + x.kv_line.astype(int).astype(str)
    tx = x.groupby("tx").agg(bus=("bus", "first"), kv_line=("kv_line", "first"), kv_bus=("kv_bus", "first"),
                             n_routes=("line_id", "size"), rating_mva=("rateA", "sum"))
    tx["kv_hi"], tx["kv_lo"] = tx[["kv_line", "kv_bus"]].max(1).astype(int), tx[["kv_line", "kv_bus"]].min(1).astype(int)
    tp = pd.read_csv(f"{ARCH}/tap_schedule.csv.gz").sort_values(["transformer_id", "day", "hour"])
    ops = tp.groupby("transformer_id").tap.apply(lambda s: s.diff().abs().sum())
    tx["opf_tap_steps_year"] = ops.reindex(tx.index).fillna(0).astype(int)
    tx["rl"] = tx.index.isin(RL_TAPS)
    return b, l, sh, tx

if __name__ == "__main__":
    b, l, sh, tx = load()
    pd.set_option("display.width", 250); pd.set_option("display.max_rows", 200)
    print(sh[["name_Korean", "base_kv", "area", "shunt_type", "n_steps", "max_mvar", "opf_switches_year"]])
    print(tx.groupby(["kv_hi", "kv_lo"]).size())
    print("buses with transformers", tx.bus.nunique(), "| shunt buses with transformers", sorted(set(sh.index) & set(tx.bus)))
    r = tx[tx.rl].copy(); r["name"] = b.name_Korean.loc[r.bus].to_numpy()
    print(r.sort_values("opf_tap_steps_year", ascending=False)[["bus", "name", "kv_hi", "kv_lo", "rating_mva", "opf_tap_steps_year"]])
