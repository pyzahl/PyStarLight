import sys, numpy as np
from pystarlight import tessocc as to
orig = to.model_psf
class Blur:
    def __init__(s, p, sig, ell=0.0):
        s.p, s.sig = p, sig
        g = np.linspace(-2, 2, 7); w = np.exp(-g**2/2); 
        X, Y = np.meshgrid(g, g); W = np.outer(w, w); s.off = np.c_[X.ravel(), Y.ravel()] * sig
        s.w = W.ravel() / W.sum(); s.where = getattr(p, "where", None)
    def stamps(s, xc, yc, x0, y0, n):
        xc = np.atleast_1d(np.asarray(xc, float)); yc = np.atleast_1d(np.asarray(yc, float))
        if s.sig == 0: return s.p.stamps(xc, yc, x0, y0, n)
        xs = (xc[:, None] + s.off[None, :, 0]).ravel(); ys = (yc[:, None] + s.off[None, :, 1]).ravel()
        st = s.p.stamps(xs, ys, x0, y0, n).reshape(len(xc), len(s.w), -1)
        return np.einsum("kjp,j->kp", st, s.w)
sig = float(sys.argv[2]) if len(sys.argv) > 2 else 0.0
to.model_psf = lambda *a, **k: Blur(orig(*a, **k), sig)
logs = []
f, j, p = to.run(sys.argv[1], diameter_km=168, log=logs.append)
keep = ("star from", "fit: chi2", "conjunction from", "best centre", "cadence   73", "expected depth", "measured depth", "near radius")
print(f"blur {sig}:", *[l for l in logs if any(k in l for k in keep)], sep="\n  ")
