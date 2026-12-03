"""Device tables: 13 switched shunts and 130 auxiliary (OLTC) transformers."""
import json, os
import numpy as np, pandas as pd
KPG = os.environ.get("KPG193_ROOT", "data/kpg-193")
ROOT = f"{KPG}/kpg193_v2_0_0_2025/network/metadata"
# OpenReac tap-control results (claude/openreac-voltage-control: results_archive/openreac_tap_2025)
ARCH = os.environ.get("OPF_RESULTS", "results/openreac_tap_2025")
RL_TAPS = ["TX50x345", "TX57x765", "TX68x154", "TX51x765", "TX81x154", "TX28x345", "TX2x154",
           "TX16x154", "TX3x154", "TX48x345", "TX55x765", "TX51x154", "TX82x345", "TX63x345",
           "TX22x154", "TX58x765", "TX20x345", "TX64x765", "TX146x345", "TX62x154"]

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
    # auxiliary transformers: route f(kV1) -> t(kV2) = transformer TX<t>x<kV1> at bus t
    kv = b.base_kv
    l["kvf"], l["kvt"] = kv.loc[l.fbus].to_numpy(), kv.loc[l.tbus].to_numpy()
    x = l[l.kvf != l.kvt].copy()
    x["tx"] = "TX" + x.tbus.astype(str) + "x" + x.kvf.astype(int).astype(str)
    tx = x.groupby("tx").agg(bus=("tbus", "first"), kv_line=("kvf", "first"), kv_bus=("kvt", "first"),
                             n_routes=("line_id", "size"), rating_mva=("rateA_mva", "sum"))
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
