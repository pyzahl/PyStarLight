"""Methods compared on TESS asteroid occultations: prediction (PySyzygos pick) against the fits."""
import csv, inspect, json, math, sys, time
from pathlib import Path
import numpy as np
from pystarlight import tessocc as to, tesscut as tc

src = inspect.getsource(to.fit)
src = src.replace("        c[k] = -star_img\n", "        c[k] = -dip_img\n")
src = src.replace("    star_img = np.nan_to_num(template.ravel())\n",
  "    star_img = np.nan_to_num(template.ravel())\n"
  "    if DIP['mode'] == 'empirical':\n"
  "        _o = np.array(others, float).reshape(-1, 2)\n"
  "        _c = [psf.stamps(qx, qy, x0, y0, n)[0].ravel()] + (list(psf.stamps(qx + _o[:, 0], qy + _o[:, 1], x0, y0, n).reshape(len(_o), -1)) if len(_o) else []) + [np.ones(n*n)]\n"
  "        _X = np.column_stack(_c); _w = 1 / qsig.ravel()\n"
  "        _b, *_ = np.linalg.lstsq(_X * _w[:, None], np.nan_to_num(qimg.ravel()) * _w, rcond=None)\n"
  "        dip_img = np.nan_to_num(template.ravel()) - (_X[:, 1:-1] @ _b[1:-1]) / qflux\n"
  "    else:\n"
  "        dip_img = star_img\n")
NS = dict(vars(to)); exec(src, NS); NS["DIP"] = {}

def neighbours_of(star, name, ev, stamp):
    out = []
    for st in tc.tic_cone(star[0], star[1], (stamp / 2 + 3) * tc.PIXEL_ARCSEC, 1970 + ev / 3.15576e7, 18.0):
        out.append((st["ra"], st["dec"], st["tmag"], st["name"]))
    tm = [b[2] for b in out if b[3] == name] or [min([b[2] for b in out] or [99])]
    return [b for b in out if b[2] <= tm[0] + to.NEIGHBOUR_DMAG]

def quick_look(cube, idx, sx, sy, k_pred):
    f = tc.aperture_curve(cube, idx, sx, sy, 1)
    K = len(f); ref = []
    for k in range(K):
        w = [j for j in range(max(0, k - 8), min(K, k + 9)) if abs(j - k) > 1]
        ref.append(np.median(f[w]))
    r = f / np.array(ref) - 1
    sig = 1.4826 * np.median(np.abs(r - np.median(r)))
    return -r[k_pred], sig

def run(jpath, pick, tag):
    info = json.load(open(jpath))
    cube = tc.read_cube(info["cube"], info.get("source", ""))
    req = info["request"]; ev = tc.parse_utc(req["event"])
    idx = tc.select(cube, ev - req["hours"] * 3600, ev + req["hours"] * 3600)
    track = [(h.get("unix") or tc.parse_utc(h["utc"]), h["ra"], h["dec"]) for h in info["asteroid"]["horizons"]]
    deltas = [h.get("delta_au") for h in info["asteroid"]["horizons"] if h.get("delta_au")]
    delta = float(np.median(deltas)) if deltas else None
    star = (info["target"]["ra"], info["target"]["dec"])
    sx, sy = cube.pixel(*star)
    mid = cube.mid_unix[idx]; T = cube.cadence_s
    t_pred = tc.parse_utc(pick["utc"]) if pick else ev
    k_pred = int(np.argmin(np.abs(mid - t_pred)))
    tag = info["asteroid"]["name"]
    row = {"event": tag, "star": info["target"]["name"], "cadence_s": T, "cadences": len(idx),
           "pred_utc": pick["utc"] if pick else None}
    if pick:
        D = float(pick["D_km"]); chord = float(pick["chord_s"]); off = float(pick["ffi_offset_s"])
        row.update(D_km=D, chord_s=chord, ffi_offset_s=off, miss_km=float(pick["miss_km"]),
                   sigma_km=float(pick["sigma_km"]), chance=float(pick["chance"]), dip_upper=float(pick["dip_pct"]),
                   cadence_start=tc.format_utc(mid[k_pred] - T / 2, 1),
                   pred_crm=100 * to.crm_missing(off - chord / 2, off + chord / 2, 0.0, int(cube.header.get("NUM_FRM") or 100),
                                                 float(cube.header.get("FRAMETIM") or 2.0), float(cube.header.get("INT_TIME") or 1.98),
                                                 int(cube.header.get("CRBLKSZ") or 10)))
    else:
        D = None
    q, qs = quick_look(cube, idx, sx, sy, k_pred)
    row.update(quick=100 * q, quick_sigma=100 * qs)
    for mode, stamp in (("template", 7), ("empirical", 7), ("empirical", 9)):
        NS["DIP"]["mode"] = mode
        t0 = time.time()
        try:
            nb = neighbours_of(star, info["target"]["name"], ev, stamp)
            f = NS["fit"](cube, idx, star, track, stamp, lambda s: None, neighbours=nb)
            to.miss_floor(f, T, D, delta, lambda s: None)
        except Exception as e:
            row[f"{mode}{stamp}"] = {"error": str(e)}; print(tag, mode, stamp, "failed:", e, flush=True); continue
        dk = [d for d in f.dips if d["index"] == k_pred]
        dd = dk[0] if dk else max(f.dips, key=lambda x: x["z"])
        best = max(f.dips, key=lambda x: x["z"])
        row[f"{mode}{stamp}"] = {"chi2": f.chi2_red, "f": 100 * dd["f"], "sigma": 100 * dd["sigma"], "z": dd["z"],
                                 "best_cad": tc.format_utc(best["start"], 0)[11:], "best_z": best["z"],
                                 "others": [round(100 * d["f"], 2) for d in f.dips if d is not dd],
                                 "conj": tc.format_utc(f.t_conj, 1), "conj_sigma": f.t_conj_sigma,
                                 "O-C_s": f.t_conj - t_pred, "miss_arcsec": abs(f.miss_px) * tc.PIXEL_ARCSEC,
                                 "best_t": tc.format_utc(f.best["t"], 1), "best_method": f.best["method"],
                                 "ast_over_star": float(np.nanmedian(f.curves["asteroid_flux"])),
                                 "star_e_s": f.star_flux, "secs": time.time() - t0}
        print(tag, mode, stamp, json.dumps(row[f"{mode}{stamp}"], default=float), flush=True)
    return row

if __name__ == "__main__":
    picks = {}
    for pf in sorted((Path(__file__).resolve().parent.parent / "results" / "picks").glob("*.csv")):
        picks.update({x["number"]: x for x in csv.DictReader(open(pf))})
    rows = []
    for arg in sys.argv[2:]:
        jp, num = arg.split("=")
        rows.append(run(jp, picks.get(num), Path(jp).name.split("_s0")[0]))
        json.dump(rows, open(sys.argv[1], "w"), indent=1, default=float)
