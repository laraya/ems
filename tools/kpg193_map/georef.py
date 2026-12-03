"""Georeference kpg193.png: affine map from projected bus coordinates to pixels,
refined so that the network's straight branches fall on line pixels."""
import json, os, sys
import numpy as np, pandas as pd
from PIL import Image
from scipy.optimize import minimize
from scipy.ndimage import binary_dilation

ROOT = os.environ.get("KPG193_ROOT", "data/kpg-193")
OUT = sys.argv[1]
b = pd.read_csv(f"{ROOT}/kpg193_v2_0_0_2025/network/metadata/bus_metadata/bus_metadata_2025.csv", encoding="utf-8-sig").set_index("bus_id")
l = pd.read_csv(f"{ROOT}/kpg193_v2_0_0_2025/network/metadata/line_metadata/line_metadata_2025.csv", encoding="utf-8-sig")
img = np.asarray(Image.open(f"{ROOT}/kpg193.png").convert("RGB")).astype(int)
H, W, _ = img.shape
r, g, bl = img[..., 0], img[..., 1], img[..., 2]
lum = 0.299 * r + 0.587 * g + 0.114 * bl
mask = (lum < 120) | ((bl - r > 60) & (bl - g > 40)) | ((r > 170) & (g < 90) & (bl < 90))
F = 4  # work on a 4x downsampled mask
small = mask[: H // F * F, : W // F * F].reshape(H // F, F, W // F, F).any(axis=(1, 3))
small = binary_dilation(small, iterations=1)

def proj(name):
    lat, lon = np.radians(b.Latitude.to_numpy()), np.radians(b.Longitude.to_numpy())
    if name == "mercator":
        return np.c_[lon, np.log(np.tan(np.pi / 4 + lat / 2))]
    if name == "equirect":
        return np.c_[lon * np.cos(np.radians(36)), lat]
    raise ValueError(name)

ctrl = {82: (3592, 1706), 124: (707, 3409), 59: (503, 1947), 1: (1504, 551), 145: (948, 4373), 139: (328, 3932)}
idx = {bid: i for i, bid in enumerate(b.index)}
ts = np.linspace(0.15, 0.85, 15)

def score(A, P):
    xy = P @ A[:, :2].T + A[:, 2]
    f, t = xy[[idx[i] for i in l.fbus]], xy[[idx[i] for i in l.tbus]]
    pts = f[:, None, :] + (t - f)[:, None, :] * ts[None, :, None]
    px, py = (pts[..., 0] / F).astype(int), (pts[..., 1] / F).astype(int)
    ok = (px >= 0) & (px < small.shape[1]) & (py >= 0) & (py < small.shape[0])
    hit = np.zeros(ok.shape, bool)
    hit[ok] = small[py[ok], px[ok]]
    return hit.mean()

res = {}
for name in ["mercator", "equirect"]:
    P = proj(name)
    ids = list(ctrl)
    X = np.c_[P[[idx[i] for i in ids]], np.ones(len(ids))]
    Y = np.array([ctrl[i] for i in ids], float)
    coef, *_ = np.linalg.lstsq(X, Y, rcond=None)
    A0 = coef.T  # 2x3
    resid = np.linalg.norm(X @ coef - Y, axis=1)
    s0 = score(A0, P)
    opt = minimize(lambda a: -score(a.reshape(2, 3), P), A0.ravel(), method="Nelder-Mead",
                   options={"maxiter": 4000, "xatol": 1e-3, "fatol": 1e-5, "initial_simplex": None})
    A = opt.x.reshape(2, 3)
    res[name] = dict(A=A.tolist(), ctrl_resid_px=dict(zip(map(int, ids), np.round(resid, 1).tolist())),
                     score_init=round(s0, 4), score_opt=round(-opt.fun, 4))
    print(name, res[name]["ctrl_resid_px"], "score", s0, "->", -opt.fun)
best = max(res, key=lambda k: res[k]["score_opt"])
json.dump({"projection": best, **res[best], "all": res}, open(OUT, "w"), indent=1)
print("best", best)
