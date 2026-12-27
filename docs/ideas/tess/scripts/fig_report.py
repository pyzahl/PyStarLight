import json, sys
import numpy as np, matplotlib
matplotlib.use("Agg"); import matplotlib.pyplot as plt
S = sys.argv[1]; out = sys.argv[2]
SER = np.load(f"{S}/series_screen.npy", allow_pickle=True).item()
rows = {}
for f in ["res_kreusa.json", "res_batch1.json", "res_batch2.json"]:
    for x in json.load(open(f"{S}/{f}")):
        rows[x["event"].split(")")[0].strip("(").split("_")[0]] = x
SKY = {"488": -7.16, "4489": -3.58, "45": -3.72, "1093": -1.83, "934": -0.98}
order = ["488", "4489", "45", "1093", "934", "165", "978", "1268", "6392", "3032"]
BLUE, GREY, INK, INK2 = "#257de0", "#b8b8b8", "#191919", "#666666"
fig, axs = plt.subplots(2, 5, figsize=(16, 6.4), sharex=True)
for ax, num in zip(axs.flat, order):
    name = next(k for k in SER if k.startswith(f"({num})"))
    s = SER[name]; t = np.asarray(s["t"]); r = 100 * np.asarray(s["res"]); x = rows[num]
    m = np.abs(t) <= 60
    mad = 1.4826 * np.nanmedian(np.abs(r - np.nanmedian(r)))
    ax.axhspan(-3 * mad, 3 * mad, color=GREY, alpha=0.25, lw=0)
    ax.axhline(0, color=INK2, lw=0.6)
    ax.plot(t[m], r[m], "-", color=BLUE, lw=1.2)
    ax.plot(t[m], r[m], "o", color=BLUE, ms=3.5, mec="white", mew=0.6)
    ax.plot([-1.67, 1.67], [-x["pred_crm"]] * 2, color=INK, lw=2, solid_capstyle="butt")
    tv = x["template7"]
    tl = f"{-tv['f']:+.2f} ± {abs(tv['sigma']):.2f} %" if "f" in tv else "fails"
    txt = [f"pred. {-x['pred_crm']:+.2f} %  (chance {x['chance']:.2f})",
           f"screen {100 * s['a'][0] * 0 + np.nan if False else ''}".rstrip()]
    k0 = int(np.nanargmin(np.abs(t)))
    txt = [f"predicted   {-x['pred_crm']:+.2f} %", f"screen      {r[k0]:+.2f} %",
           f"tessocc     {tl}"]
    if num in SKY: txt.append(f"skydex      {SKY[num]:+.2f} %")
    ax.text(0.03, 0.04, "\n".join(txt), transform=ax.transAxes, fontsize=7.5, family="monospace",
            color=INK, va="bottom")
    ax.set_title(name, fontsize=10, color=INK, loc="left")
    lo = min(np.nanmin(r[m]), -x["pred_crm"]) ; hi = np.nanmax(r[m])
    ax.set_ylim(lo - 0.9 * (hi - lo), hi + 0.15 * (hi - lo))
    for sp in ("top", "right"): ax.spines[sp].set_visible(False)
    ax.tick_params(labelsize=8, colors=INK2)
for ax in axs[1]: ax.set_xlabel("minutes from the predicted cadence", fontsize=9, color=INK2)
for ax in axs[:, 0]: ax.set_ylabel("residual (% of star)", fontsize=9, color=INK2)
fig.suptitle("TESS FFI asteroid occultations: rebuilt skydex screen (blue), PySyzygos prediction "
             "(black bar), grey = ±3 MAD", fontsize=11, color=INK, x=0.01, ha="left")
fig.tight_layout(rect=(0, 0, 1, 0.95)); fig.savefig(out, dpi=130)
