import json, math, numpy as np
from pystarlight import tessocc as to, tesscut as tc
from pystarlight.tessprf import TessPrf, HALF
d = json.load(open(f"{__import__('sys').argv[1]}"))
cube = tc.read_cube(d["cube"], d.get("source", ""))
ev = tc.parse_utc(d["request"]["event"]); idx = tc.select(cube, ev - 10*3600, ev + 10*3600)
track = [(h["unix"], h["ra"], h["dec"]) for h in d["asteroid"]["horizons"]]
star = (d["target"]["ra"], d["target"]["dec"])
sx, sy = cube.pixel(*star); n = 7; x0, y0 = round(sx) - 3, round(sy) - 3
P = to._ephemeris_px(cube, track, cube.mid_unix[idx]); dist = np.hypot(P[:, 0]-sx, P[:, 1]-sy)
Y = cube.flux[idx][:, y0:y0+n, x0:x0+n].astype(float)
q = dist > 4; img = np.nanmedian(Y[q], axis=0)
sig = np.sqrt(np.clip(img, 1, None)*158 + 80*100)/158 / math.sqrt(q.sum())
nb = []
for st in tc.tic_cone(star[0], star[1], 6.5*tc.PIXEL_ARCSEC, 1970+ev/3.15576e7, 18.0):
    nx, ny = cube.pixel(st["ra"], st["dec"])
    if math.hypot(nx-sx, ny-sy) > 0.2 and st["tmag"] < 15.7 and -2 <= nx-x0 <= n+1 and -2 <= ny-y0 <= n+1:
        nb.append((nx-sx, ny-sy))
print("neighbours", len(nb), "phys", cube.physical, "cam/ccd", cube.header.get("CAMERA"), cube.header.get("CCD"))
base = TessPrf.for_cube(cube, sx, sy); print(base.where)
class Or:
    def __init__(s, p, fx, fy, tr): s.p, s.fx, s.fy, s.tr = p, fx, fy, tr
    def stamps(s, xc, yc, x0, y0, n):
        xc, yc = np.atleast_1d(xc).astype(float), np.atleast_1d(yc).astype(float)
        dx = (x0 + np.arange(n))[None, None, :] - xc[:, None, None]
        dy = (y0 + np.arange(n))[None, :, None] - yc[:, None, None]
        dx, dy = np.broadcast_arrays(dx, dy)
        a, b = (dx*s.fx, dy*s.fy)
        if s.tr: a, b = b, a
        v = s.p.spline.ev(b.ravel(), a.ravel()).reshape(dx.shape)
        v[(np.abs(dx) > HALF) | (np.abs(dy) > HALF)] = 0
        return np.clip(v, 0, None) / s.p.norm
for fx in (1, -1):
    for fy in (1, -1):
        for tr in (0, 1):
            r = to._fit_star(img, Or(base, fx, fy, tr), x0, y0, (sx, sy), sig, nb)
            print(f"flipx {fx:+d} flipy {fy:+d} transpose {tr}: chi2/dof {r[5]:9.1f}  pos {r[0]-sx:+.3f} {r[1]-sy:+.3f}")
np.save(f"{__import__('os').path.dirname(__import__('sys').argv[1])}/qimg.npy", img)
# grid points around: try the PRF of each of the 25 grid positions (identity orientation)
best = []
for row in (1, 513, 1025, 1536, 2048):
    for col in (45, 557, 1069, 1580, 2092):
        p = TessPrf(1, 3, col + 0.0, row + 0.0)  # column incl. collateral? as stored
        r = to._fit_star(img, p, x0, y0, (sx, sy), sig, nb)
        best.append((r[5], row, col))
for c, r_, c_ in sorted(best)[:6]: print(f"grid PRF row {r_} col {c_}: chi2/dof {c:.1f}")

r = to._fit_star(img, base, x0, y0, (sx, sy), sig, nb)
xs, ys, fl, bk = r[:4]
off = np.array(nb)
cols = [base.stamps(xs, ys, x0, y0, n)[0]] + list(base.stamps(xs+off[:,0], ys+off[:,1], x0, y0, n))
X = np.column_stack([c.ravel() for c in cols] + [np.ones(n*n)])
beta, *_ = np.linalg.lstsq(X/sig.ravel()[:,None], img.ravel()/sig.ravel(), rcond=None)
mod = (X@beta).reshape(n, n)
np.set_printoptions(linewidth=150)
print("data - bkg (% of star flux):"); print(np.round(100*(img-beta[-1])/beta[0], 2))
print("residual data-model (% of star flux):"); print(np.round(100*(img-mod)/beta[0], 2))
print("neighbour fluxes / star:", np.round(beta[1:-1]/beta[0], 3), "bkg", round(beta[-1],1))
print("star flux e/s", round(beta[0],1), " stamp sum-bkg / star flux", round((img-beta[-1]).sum()/beta[0],3))
star_only = beta[0]*cols[0]
print("star share of the stamp light (model):", round(star_only.sum()/ (mod-beta[-1]).sum(), 3))
print("noise per px of quiet median (% star)", np.round(100*sig/beta[0],3).max())

T = (img - beta[-1]) / beta[0]                    # the template the dip uses (star + neighbours)
Pst = cols[0] * 1.0                                # the star alone (PRF, unit flux)
Pemp = T - sum(b*c for b, c in zip(beta[1:-1]/beta[0], cols[1:]))   # template minus neighbour models
s1 = np.sqrt(np.clip(img, 1, None)*158 + 80*100)/158               # one cadence's noise
w = 1/s1**2
for nm, P in (("PRF star", Pst), ("template - neighbours", Pemp)):
    k = (w*P*T).sum()/(w*T*T).sum()
    print(f"dip measured with the template / true dip of {nm}: {k:.3f}  -> 6.11 % means {6.11/k:.2f} %")
