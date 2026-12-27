import sys, json, numpy as np
exec(open(sys.argv[2]).read().split("# quiet star image")[0])          # cube, Scaled, base ...
from pystarlight import tessocc as to
import inspect
src = inspect.getsource(to.fit)
# the asteroid gets its own PRF (scaled), the star's dip = template - neighbour models with the MAST PRF
src = src.replace("        ast = psf.stamps(Pa[..., 0].ravel()", "        ast = APSF.stamps(Pa[..., 0].ravel()")
src = src.replace("        c[k] = -star_img\n", "        c[k] = -dip_img\n")
src = src.replace("    star_img = np.nan_to_num(template.ravel())\n",
  "    star_img = np.nan_to_num(template.ravel())\n"
  "    dip_img = psf.stamps(qx, qy, x0, y0, n)[0].ravel()\n")
ns = dict(vars(to)); exec(src, ns)
nbl = []
for st in tc.tic_cone(star[0], star[1], 6.5*tc.PIXEL_ARCSEC, 1970+ev/3.15576e7, 18.0):
    nbl.append((st["ra"], st["dec"], st["tmag"], st["name"]))
tm = [b[2] for b in nbl if b[3] == d["target"]["name"]][0]; nbl = [b for b in nbl if b[2] <= tm + 5]
for wx, wy in [(0.96, 0.98), (1, 1), (1.03, 1.03), (1.06, 1.06), (1.10, 1.10), (1.06, 1.0), (1.0, 1.06)]:
    ns["APSF"] = Scaled(base, wx, wy)
    f = ns["fit"](cube, idx, star, track, 7, lambda s: None, neighbours=nbl, systematics=False, jackknife=0)
    dd = max(f.dips, key=lambda x: x["f"])
    print(f"asteroid PRF width {wx:.2f} {wy:.2f}: chi2/dof {f.chi2_red:.3f}  dip {100*dd['f']:.2f} +- {100*dd['sigma']:.2f} %  conj {tc.format_utc(f.t_conj,1)[11:]}", flush=True)
