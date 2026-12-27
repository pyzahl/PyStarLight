"""Variants of the tessocc fit on Kreusa (scratch)."""
import inspect, json, math, sys, time
import numpy as np
from pystarlight import tessocc as to, tesscut as tc
from pystarlight.tessprf import TessPrf, HALF
J = sys.argv[1]
d = json.load(open(J))
cube = tc.read_cube(d["cube"], d.get("source", ""))
star = (d["target"]["ra"], d["target"]["dec"])
ev = tc.parse_utc(d["request"]["event"]); idx = tc.select(cube, ev - 10*3600, ev + 10*3600)
track = [(h["unix"], h["ra"], h["dec"]) for h in d["asteroid"]["horizons"]]
sx, sy = cube.pixel(*star)
base = TessPrf.for_cube(cube, sx, sy)

class Scaled:
    """PRF with its width scaled by (wx, wy) (focus) and rotated by rot (deg)."""
    def __init__(s, p, wx=1.0, wy=1.0, rot=0.0):
        s.p, s.wx, s.wy, s.c, s.s = p, wx, wy, math.cos(math.radians(rot)), math.sin(math.radians(rot))
        s.where = dict(p.where, scale=(wx, wy), rot=rot)
        k = np.arange(-6, 7); yy, xx = np.meshgrid(k, k, indexing="ij")
        s.norm = 1.0; s.norm = float(s._ev(yy.ravel().astype(float), xx.ravel().astype(float)).sum())
    def _ev(s, dy, dx):
        a = (s.c*dx + s.s*dy) / s.wx; b = (-s.s*dx + s.c*dy) / s.wy
        return s.p.spline.ev(b, a) / s.norm
    def stamps(s, xc, yc, x0, y0, n):
        xc, yc = np.atleast_1d(xc).astype(float), np.atleast_1d(yc).astype(float)
        dx = (x0 + np.arange(n))[None, None, :] - xc[:, None, None]
        dy = (y0 + np.arange(n))[None, :, None] - yc[:, None, None]
        dx, dy = np.broadcast_arrays(dx, dy)
        v = s._ev(dy.ravel(), dx.ravel()).reshape(dx.shape)
        v[(np.abs(dx) > HALF) | (np.abs(dy) > HALF)] = 0
        return np.clip(v, 0, None)

# quiet star image + neighbours, for the PRF shape fit
n = 7; x0, y0 = round(sx) - 3, round(sy) - 3
P = to._ephemeris_px(cube, track, cube.mid_unix[idx]); dist = np.hypot(P[:, 0]-sx, P[:, 1]-sy)
Y = cube.flux[idx][:, y0:y0+n, x0:x0+n].astype(float)
q = dist > 4; img = np.nanmedian(Y[q], axis=0)
sig = np.sqrt(np.clip(img, 1, None)*158 + 80*100)/158 / math.sqrt(q.sum())
nbl = []
for st in tc.tic_cone(star[0], star[1], (n/2+3)*tc.PIXEL_ARCSEC, 1970+ev/3.15576e7, 18.0):
    nbl.append((st["ra"], st["dec"], st["tmag"], st["name"]))
tm = [b[2] for b in nbl if b[3] == d["target"]["name"]][0]
nbl = [b for b in nbl if b[2] <= tm + 5]
off = []
for ra, de, *_ in nbl:
    nx, ny = cube.pixel(ra, de)
    if -2 <= nx-x0 <= n+1 and -2 <= ny-y0 <= n+1 and math.hypot(nx-sx, ny-sy) > 0.2: off.append((nx-sx, ny-sy))
from scipy.optimize import minimize
def chi(p):
    return to._fit_star(img, Scaled(base, *p), x0, y0, (sx, sy), sig, off)[5]
print("PRF as is: star chi2/dof", round(chi((1, 1, 0)), 1))
best = None
for wx in (0.8, 0.85, 0.9, 0.95, 1.0, 1.05):
    for wy in (0.8, 0.85, 0.9, 0.95, 1.0, 1.05):
        c = chi((wx, wy, 0))
        if best is None or c < best[0]: best = (c, wx, wy)
r = minimize(chi, [best[1], best[2], 0.0], method="Nelder-Mead", options=dict(xatol=2e-3, fatol=1, maxiter=150))
WX, WY, ROT = r.x
print(f"PRF width x {WX:.3f} y {WY:.3f} rot {ROT:+.1f} deg: star chi2/dof {r.fun:.1f}")
json.dump({"wx": WX, "wy": WY, "rot": ROT, "chi_scaled": r.fun}, open(J + ".shape.json", "w"))

# fit variants: dip shape and PRF
src = inspect.getsource(to.fit)
src = src.replace("        c[k] = -star_img\n", "        c[k] = -dip_img\n")
src = src.replace("    star_img = np.nan_to_num(template.ravel())\n",
  "    star_img = np.nan_to_num(template.ravel())\n"
  "    if VAR['dip'] == 'prf':\n"
  "        dip_img = psf.stamps(qx, qy, x0, y0, n)[0].ravel()\n"
  "    elif VAR['dip'] == 'empirical':\n"
  "        _o = np.array(others, float).reshape(-1, 2)\n"
  "        _c = [psf.stamps(qx, qy, x0, y0, n)[0].ravel()] + list(psf.stamps(qx + _o[:, 0], qy + _o[:, 1], x0, y0, n).reshape(len(_o), -1)) + [np.ones(n*n)]\n"
  "        _X = np.column_stack(_c); _w = 1 / qsig.ravel()\n"
  "        _b, *_ = np.linalg.lstsq(_X * _w[:, None], np.nan_to_num(qimg.ravel()) * _w, rcond=None)\n"
  "        dip_img = np.nan_to_num(template.ravel()) - (_X[:, 1:-1] @ _b[1:-1]) / qflux\n"
  "    else:\n"
  "        dip_img = star_img\n")
ns = dict(vars(to)); exec(src, ns); to.fit = ns["fit"]
orig = to.model_psf
VAR = ns["VAR"] = {}
rows = []
variants = [("template", 0, 7), ("prf", 0, 7), ("empirical", 0, 7), ("empirical", 0, 9), ("empirical", 0, 11),
            ("prf", 1, 5), ("prf", 1, 9), ("prf", 1, 11)]
for dip, plain, stamp in variants:
    VAR["dip"] = dip
    ns['model_psf'] = orig if plain else (lambda *a, **k: Scaled(orig(*a, **k), WX, WY, ROT))
    logs = []; t0 = time.time()
    try:
        f = to.fit(cube, idx, star, track, stamp, logs.append, neighbours=nbl)
    except Exception as e:
        print(dip, plain, stamp, "failed", e); continue
    dep = to.depth_check(f, cube, 168, None, 2.05)
    dd = max(f.dips, key=lambda x: x["f"])
    others = [x["f"] for x in f.dips if x is not dd]
    rows.append((dip, "MAST" if plain else "scaled", stamp, f.chi2_red, f.star_fit["chi2_red"], 100*dd["f"], 100*dd["sigma"],
                 100*np.std(others), tc.format_utc(f.t_conj, 1)[11:], f.t_conj_sigma, abs(f.miss_px)*tc.PIXEL_ARCSEC,
                 dep.get("chord_from_depth_km", float("nan")), time.time()-t0))
    print(*[f"{v:.3f}" if isinstance(v, float) else v for v in rows[-1]], flush=True)
json.dump(rows, open(J + ".variants.json", "w"))
