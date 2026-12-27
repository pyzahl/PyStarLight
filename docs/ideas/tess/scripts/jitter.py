import sys, json, numpy as np, inspect
exec(open(sys.argv[2]).read().split("# quiet star image")[0])
from pystarlight import tessocc as to
src = inspect.getsource(to.fit)
src = src.replace("        c[k] = -star_img\n", "        c[k] = -dip_img\n")
src = src.replace("    star_img = np.nan_to_num(template.ravel())\n",
  "    star_img = np.nan_to_num(template.ravel())\n"
  "    dip_img = psf.stamps(qx, qy, x0, y0, n)[0].ravel()\n"
  "    _gy, _gx = np.gradient(np.nan_to_num(template))\n")
src = src.replace("    fixed_X = np.column_stack(fixed)\n",
  "    if JIT:\n"
  "        for _g in (_gx.ravel(), _gy.ravel()):\n"
  "            _c = np.zeros((K, npx, K)); _c[np.arange(K), :, np.arange(K)] = _g\n"
  "            fixed += list(_c.reshape(K * npx, K).T)\n"
  "    fixed_X = np.column_stack(fixed)\n")
ns = dict(vars(to)); exec(src, ns)
nbl = []
for st in tc.tic_cone(star[0], star[1], 6.5*tc.PIXEL_ARCSEC, 1970+ev/3.15576e7, 18.0):
    nbl.append((st["ra"], st["dec"], st["tmag"], st["name"]))
tm = [b[2] for b in nbl if b[3] == d["target"]["name"]][0]; nbl = [b for b in nbl if b[2] <= tm + 5]
for jit in (0, 1):
    ns["JIT"] = jit
    f = ns["fit"](cube, idx, star, track, 7, lambda s: None, neighbours=nbl, systematics=False, jackknife=0)
    dd = max(f.dips, key=lambda x: x["f"])
    print(f"jitter terms {jit}: chi2/dof {f.chi2_red:.3f}  dip {100*dd['f']:.2f} +- {100*dd['sigma']:.2f} %  conj {tc.format_utc(f.t_conj,1)[11:]} +- {f.t_conj_sigma:.1f} s", flush=True)
