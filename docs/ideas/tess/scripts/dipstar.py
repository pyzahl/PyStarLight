import inspect, sys, textwrap
from pystarlight import tessocc as to
src = inspect.getsource(to.fit)
old = "        c[k] = -star_img\n"
assert old in src
src = src.replace(old, "        c[k] = -dip_img\n")
src = src.replace("    star_img = np.nan_to_num(template.ravel())\n",
  "    star_img = np.nan_to_num(template.ravel())\n"
  "    dip_img = psf.stamps(qx, qy, x0, y0, n)[0].ravel() if DIP == 'prf' else star_img\n")
ns = dict(vars(to)); exec(src, ns); to.fit = ns["fit"]
import builtins
for mode in sys.argv[2:]:
    ns["DIP"] = mode
    logs = []
    f, *_ = to.run(sys.argv[1], diameter_km=168, log=logs.append)
    print(mode, [l for l in logs if "fit: chi2" in l][0][:22],
          *[f"{d['frame']}: {100*d['f']:+.2f} +- {100*d['sigma']:.2f}" for d in f.dips], sep=" | ")
    print("   ", [l for l in logs if "measured depth" in l or "expected depth" in l])
