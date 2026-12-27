"""Per event: rerun the template7 fit, save tessocc's figure + the curves for the report figure."""
import csv, json, sys
import numpy as np
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import compare as C
from pystarlight import tessocc as to, tesscut as tc

jp, num, out = sys.argv[1], sys.argv[2], sys.argv[3]
picks = {}
for pf in sorted((Path(__file__).resolve().parent.parent / "results" / "picks").glob("*.csv")):
    picks.update({x["number"]: x for x in csv.DictReader(open(pf))})
pick = picks[num]
info = json.load(open(jp)); cube = tc.read_cube(info["cube"], info.get("source", ""))
req = info["request"]; ev = tc.parse_utc(req["event"])
idx = tc.select(cube, ev - req["hours"] * 3600, ev + req["hours"] * 3600)
track = [(h.get("unix") or tc.parse_utc(h["utc"]), h["ra"], h["dec"]) for h in info["asteroid"]["horizons"]]
star = (info["target"]["ra"], info["target"]["dec"]); sx, sy = cube.pixel(*star)
mid = cube.mid_unix[idx]; T = cube.cadence_s
raw = tc.aperture_curve(cube, idx, sx, sy, 1)
res = {"mid": mid, "raw": raw, "t_pred": tc.parse_utc(pick["utc"]), "cadence_s": T,
       "name": info["asteroid"]["name"]}
C.NS["DIP"]["mode"] = "template"
try:
    nb = C.neighbours_of(star, info["target"]["name"], ev, 7)
    f = C.NS["fit"](cube, idx, star, track, 7, lambda s: None, neighbours=nb)
    deltas = [h.get("delta_au") for h in info["asteroid"]["horizons"] if h.get("delta_au")]
    to.miss_floor(f, T, float(pick["D_km"]), float(np.median(deltas)) if deltas else None, lambda s: None)
    f.best = to.best_time(f, T)
    cv = f.curves
    res.update(star=cv["star"], ast=cv["asteroid_flux"], dist=cv["dist_px"],
               dips=np.array([(d["index"], d["f"], d["sigma"]) for d in f.dips]), t_conj=f.t_conj,
               t_conj_sigma=f.t_conj_sigma, chi2=f.chi2_red)
    for d in f.dips:
        d["sigma"] = abs(d["sigma"])        # a failed covariance gives negative variances
    to.figure(f, f"{out}/{num}_tessocc.png", f"{res['name']}  -  tessocc template7, TESS 200 s FFI")
except Exception as e:
    res["error"] = str(e)
np.save(f"{out}/{num}.npy", res, allow_pickle=True)
print(num, res.get("error", "ok"), flush=True)
