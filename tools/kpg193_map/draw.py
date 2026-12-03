"""Switched shunts and OLTC transformers on the KPG 193 map (georeferenced)."""
import json, os, sys
import numpy as np, pandas as pd
from PIL import Image, ImageEnhance
import matplotlib
matplotlib.use("Agg")
import koreanize_matplotlib  # noqa: F401  (NanumGothic)
import matplotlib.pyplot as plt
import matplotlib.patheffects as pe
from matplotlib.lines import Line2D
from adjustText import adjust_text
from devices import load  # same folder

GEO, OUT = sys.argv[1], sys.argv[2]
CROP = tuple(map(int, sys.argv[3].split(","))) if len(sys.argv) > 3 else None  # x0,y0,x1,y1 (px)
A = np.array(json.load(open(GEO))["A"])
b, l, sh, tx = load()

def xy(bus_ids):
    bb = b.loc[list(bus_ids)]
    P = np.c_[np.radians(bb.Longitude) * np.cos(np.radians(36)), np.radians(bb.Latitude)]
    return P @ A[:, :2].T + A[:, 2]

C_SC, C_SHR, C_RL, C_TX = "#257de0", "#f47230", "#00b894", "#9a9a9a"
INK, SURF = "#191919", "#ffffff"

img = Image.open(os.environ.get("KPG193_ROOT", "data/kpg-193") + "/kpg193.png").convert("RGB")
img = ImageEnhance.Color(img).enhance(0.35)
img = Image.blend(img, Image.new("RGB", img.size, (255, 255, 255)), 0.45)
x0, y0, x1, y1 = CROP or (0, 0, img.width, img.height)
img = img.crop((x0, y0, x1, y1))
scale = 1.0 if CROP is None else 1.6
w_in = 12.0
fig = plt.figure(figsize=(w_in, w_in * img.height / img.width), dpi=220)
ax = fig.add_axes([0, 0, 1, 1])
ax.imshow(np.asarray(img), extent=(x0, x1, y1, y0))
ax.set_xlim(x0, x1); ax.set_ylim(y1, y0); ax.axis("off")
ring = [pe.withStroke(linewidth=3.2, foreground=SURF)]
halo = [pe.withStroke(linewidth=3.0, foreground=SURF)]

# transformers: one triangle per bus; aqua if any RL-controlled unit there
g = tx.groupby("bus").agg(rl=("rl", "any"), n=("rl", "size"))
p = xy(g.index)
other, rl = ~g.rl.to_numpy(), g.rl.to_numpy()
ax.scatter(p[other, 0], p[other, 1], marker="^", s=55 * scale, c=C_TX, edgecolors="#4d4d4d", linewidths=0.6, zorder=4)
# switched shunts (drawn under the RL triangles so co-located taps stay visible)
for typ, col, mk in [("SC", C_SC, "s"), ("SHR", C_SHR, "D")]:
    s = sh[sh.shunt_type == typ]
    q = xy(s.index)
    ax.scatter(q[:, 0], q[:, 1], marker=mk, s=230 * scale, c=col, edgecolors=INK, linewidths=1.0, zorder=5,
               path_effects=ring)
ax.scatter(p[rl, 0], p[rl, 1], marker="^", s=120 * scale, c=C_RL, edgecolors=INK, linewidths=0.9, zorder=6,
           path_effects=ring)

# labels: shunts (type + max Mvar) and RL-controlled taps (kV pair), merged per bus
lab = {}
for i, r in sh.iterrows():
    kind = "SC" if r.shunt_type == "SC" else "ShR"
    lab.setdefault(i, []).append(f"{kind} {r.max_mvar:.0f}Mvar")
for _, r in tx[tx.rl].iterrows():
    lab.setdefault(r.bus, []).append(f"{r.kv_hi}/{r.kv_lo}")
texts, fixed = [], []
# hand-placed labels at the east-coast edge: bus -> (dx, dy, ha, va) in image pixels
MANUAL = {150: (-55, 0, "right", "center"), 165: (-55, 0, "right", "center"), 158: (-55, 0, "right", "center"), 166: (0, 70, "center", "top")}
for bus, parts in lab.items():
    (px, py), = xy([bus])
    if not (x0 <= px <= x1 and y0 <= py <= y1):
        continue
    if CROP is None and bus in MANUAL:
        dx, dy, ha, va = MANUAL[bus]
        sep = "\n" if ha == "center" else " "  # centred labels at the coast: name on its own line
        fixed.append(ax.text(px + dx, py + dy, f"{b.name_Korean[bus]}{sep}{' · '.join(parts)}", fontsize=8.6,
                             color=INK, zorder=8, path_effects=halo, ha=ha, va=va, multialignment="center"))
        continue
    right = px > x0 + 0.72 * (x1 - x0)  # anchor labels near the east coast on their right end
    texts.append(ax.text(px + (-28 if right else 28), py, f"{b.name_Korean[bus]} {' · '.join(parts)}",
                         fontsize=8.6 * (1.25 if CROP else 1), color=INK, zorder=8, path_effects=halo,
                         ha="right" if right else "left", va="center"))
mk = np.r_[xy(sh.index), p[rl]]
adjust_text(texts, x=mk[:, 0], y=mk[:, 1], objects=fixed or None, ax=ax, expand=(1.3, 1.8), force_text=(0.8, 1.2),
            force_static=(0.6, 0.9), force_pull=(0.02, 0.02), ensure_inside_axes=True,
            arrowprops=dict(arrowstyle="-", color="#555555", lw=0.7), max_move=None, iter_lim=1500)

n_rl_bus = int(rl.sum())
handles = [
    Line2D([], [], ls="", marker="s", ms=10, mfc=C_SC, mec=INK, label=f"개폐형 조상설비 — 커패시터(SC) {int((sh.shunt_type == 'SC').sum())}개소"),
    Line2D([], [], ls="", marker="D", ms=9, mfc=C_SHR, mec=INK, label=f"개폐형 조상설비 — 리액터(ShR) {int((sh.shunt_type == 'SHR').sum())}개소"),
    Line2D([], [], ls="", marker="^", ms=10, mfc=C_RL, mec=INK, label=f"변압기 탭(OLTC) — 강화학습 제어 {int(tx.rl.sum())}대 ({n_rl_bus}개 모선)"),
    Line2D([], [], ls="", marker="^", ms=7, mfc=C_TX, mec="#4d4d4d", label=f"변압기 탭(OLTC) — 그 외 {int((~tx.rl).sum())}대 (OPF에서만 제어)"),
]
if CROP is not None:
    leg = ax.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.01, 0.99), fontsize=10.5, frameon=True,
                    framealpha=0.95, edgecolor="#bbbbbb", title="KPG 193 (2025) 수도권·충청 확대", title_fontsize=12.5,
                    borderpad=0.9, labelspacing=0.8)
    leg._legend_box.align = "left"
    ax.text(0.01, 0.005, "배경 지도: KPG 193 (agm-center/kpg-193, ODbL, © OpenStreetMap contributors)",
            transform=ax.transAxes, fontsize=8, color="#444444", ha="left", va="bottom", path_effects=halo)
if CROP is None:
    leg = ax.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.012, 0.955), fontsize=10.5, frameon=True,
                    framealpha=0.95, edgecolor="#bbbbbb", title="KPG 193 (2025) 전압제어 설비 위치", title_fontsize=12,
                    borderpad=0.9, labelspacing=0.8, handletextpad=0.6)
    leg._legend_box.align = "left"
    ax.text(0.012, 0.004, "라벨: 모선명 · 조상설비 종류·최대 용량 / 강화학습 제어 탭의 전압비(kV).  변압기는 해당 모선 위치에 표시.   "
            "배경 지도: KPG 193 (agm-center/kpg-193, ODbL, © OpenStreetMap contributors)",
            transform=ax.transAxes, fontsize=7.2, color="#444444", va="bottom", path_effects=halo)
fig.savefig(OUT, dpi=220)
print("saved", OUT, fig.get_size_inches() * 220)
