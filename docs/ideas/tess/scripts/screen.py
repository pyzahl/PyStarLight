"""The skydex-style screen, rebuilt from the figure's footnote (our reading of it)."""
import csv, json, sys, glob
import numpy as np
from pystarlight import tesscut as tc, tessocc as to
picks = {}
for pf in sys.argv[1:]:
    picks.update({x["number"]: x for x in csv.DictReader(open(pf))})
out = {}
SER = {}
for p in sorted(glob.glob("mast_data/s*/*.tesscut.json")):
    info = json.load(open(p)); name = info["asteroid"]["name"]
    num = name.strip("(").split(")")[0]
    cube = tc.read_cube(info["cube"], info.get("source", ""))
    ev = tc.parse_utc(info["request"]["event"]); idx = tc.select(cube, ev - 10 * 3600, ev + 10 * 3600)
    sx, sy = cube.pixel(info["target"]["ra"], info["target"]["dec"])
    cx, cy = round(sx), round(sy)
    st = cube.flux[idx][:, cy - 3:cy + 4, cx - 3:cx + 4].astype(float)
    st = st - np.nanpercentile(st.reshape(len(st), -1), 20, axis=1)[:, None, None]
    c = st[:, 1:6, 1:6].reshape(len(st), -1)
    track = [(h.get("unix") or tc.parse_utc(h["utc"]), h["ra"], h["dec"]) for h in info["asteroid"]["horizons"]]
    P = to._ephemeris_px(cube, track, cube.mid_unix[idx]); dist = np.hypot(P[:, 0] - sx, P[:, 1] - sy)
    T = np.nanmedian(c[dist > 4], axis=0)
    a = c @ T / (T @ T)                                  # projection on the static template (star = 1)
    K = len(a); res = np.full(K, np.nan)
    for k in range(2, K - 2):
        x = np.array([-2, -1, 1, 2]); y = a[[k - 2, k - 1, k + 1, k + 2]]
        res[k] = a[k] - np.polyval(np.polyfit(x, y, 3), 0)
    pk = picks.get(num); t = tc.parse_utc(pk["utc"]) if pk else ev
    k0 = int(np.argmin(np.abs(cube.mid_unix[idx] - t)))
    mad = 1.4826 * np.nanmedian(np.abs(res - np.nanmedian(res)))
    SER[name] = {"t": (cube.mid_unix[idx] - cube.mid_unix[idx][k0]) / 60, "a": a, "res": res, "img": (c[k0] / a[k0] - T).reshape(5, 5) if np.isfinite(a[k0]) else np.zeros((5, 5))}
    out[name] = {"res_pct": 100 * res[k0], "mad_pct": 100 * mad, "A_MAD": -res[k0] / mad,
                 "blend_pct": 100 * (a[k0] - 1), "cadence": tc.format_utc(cube.mid_unix[idx][k0] - 100, 0)}
    print(name, {k: round(v, 2) if isinstance(v, float) else v for k, v in out[name].items()}, flush=True)
np.save(f"{sys.path[0]}/series_screen.npy", SER, allow_pickle=True)
json.dump(out, open(f"{sys.path[0]}/res_screen.json", "w"), indent=1)
