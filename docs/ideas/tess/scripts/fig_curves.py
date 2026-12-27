"""Report figure: per event the raw 3x3 aperture (top) and tessocc's star curve vs the simulated prediction."""
import json, sys
import numpy as np, matplotlib
matplotlib.use("Agg"); import matplotlib.pyplot as plt, matplotlib.patches
from matplotlib.lines import Line2D
S, out = sys.argv[1], sys.argv[2]
rows = {}
for f in ["res_kreusa.json", "res_batch1.json", "res_batch2.json"]:
    for x in json.load(open(f"{S}/{f}")):
        rows[x["event"].split(")")[0].strip("(").split("_")[0]] = x
order = ["488", "4489", "45", "1093", "934", "165", "978", "1268", "6392", "3032"]
BLUE, ORANGE, GREY, INK, INK2 = "#257de0", "#f47230", "#9c9c9c", "#191919", "#666666"
fig = plt.figure(figsize=(17, 11))
gs = fig.add_gridspec(5, 5, height_ratios=[0.55, 1, 0.3, 0.55, 1], hspace=0.08, wspace=0.28)
for i, num in enumerate(order):
    r0, c = 3 * (i // 5), i % 5
    d = np.load(f"{S}/curves/{num}.npy", allow_pickle=True).item(); x = rows[num]
    T = d["cadence_s"]; tm = (d["mid"] - d["t_pred"]) / 60; m = np.abs(tm) <= 90
    k0 = int(np.argmin(np.abs(tm)))
    axr = fig.add_subplot(gs[r0, c]); ax = fig.add_subplot(gs[r0 + 1, c], sharex=axr)
    raw = d["raw"] / np.nanmedian(d["raw"][np.abs(tm) > 300] if np.sum(np.abs(tm) > 300) > 10 else d["raw"])
    axr.step(tm[m], raw[m], where="mid", color=GREY, lw=1.1)
    axr.set_title(d["name"], fontsize=10, color=INK, loc="left")
    axr.tick_params(labelbottom=False, labelsize=7.5, colors=INK2)
    sim = np.ones(len(tm)); sim[k0] = 1 - x["pred_crm"] / 100
    if "star" in d:
        st = d["star"]
        kk = d["dips"][:, 0].astype(int)
        ax.axvspan(tm[kk.min()] - T / 120, tm[kk.max()] + T / 120, color="#e7e7e7", lw=0, zorder=0)
        ax.step(tm[m], st[m], where="mid", color=BLUE, lw=1.3)
        for k, f, s in d["dips"]:
            k = int(k)
            if abs(tm[k]) <= 90:
                ax.errorbar(tm[k], 1 - f, yerr=abs(s), fmt="o", color=BLUE, ms=3.5, mec="white", mew=0.6, lw=1)
        lab = f"tessocc  {-100 * d['dips'][np.argmin(np.abs(d['dips'][:, 0] - k0)), 1]:+.2f} %   χ²/dof {d['chi2']:.1f}"
    else:
        st = sim; lab = "tessocc  fails"
    ax.step(tm[m], sim[m], where="mid", color=ORANGE, lw=1.6, ls=(0, (4, 2)))
    lo = min(np.nanmin(st[m]), sim[k0]); hi = max(np.nanmax(st[m]), 1)
    ax.set_ylim(lo - 0.25 * (hi - lo) - 0.004, hi + 0.08 * (hi - lo) + 0.002)
    ax.text(0.03, 0.04, f"{lab}\npredicted {-x['pred_crm']:+.2f} % (chord {x['chord_s']:.1f} s)",
            transform=ax.transAxes, fontsize=7.3, family="monospace", color=INK, va="bottom")
    for a in (axr, ax):
        for sp in ("top", "right"): a.spines[sp].set_visible(False)
        a.tick_params(labelsize=7.5, colors=INK2)
    if c == 0:
        axr.set_ylabel("3×3 raw", fontsize=8.5, color=INK2); ax.set_ylabel("star flux / S", fontsize=8.5, color=INK2)
    if r0 == 3: ax.set_xlabel("minutes from the predicted time", fontsize=8.5, color=INK2)
    ax.set_xlim(-90, 90)
fig.legend([Line2D([], [], color=GREY, lw=1.1), Line2D([], [], color=BLUE, lw=1.3, marker="o", ms=4),
            Line2D([], [], color=ORANGE, lw=1.6, ls=(0, (4, 2))), matplotlib.patches.Patch(color="#e7e7e7")],
           ["raw 3×3 aperture (star + asteroid + neighbours), normalised",
            "tessocc extracted star (asteroid, background removed) with free dips ±1σ",
            "simulated: PySyzygos prediction after TESS cosmic-ray mitigation",
            "tessocc's free-dip cadences (ephemeris closest approach ±2)"],
           loc="upper left", bbox_to_anchor=(0.01, 0.97), ncol=2, fontsize=8.5, frameon=False)
fig.suptitle("TESS 200 s FFI light curves around the predicted occultations", fontsize=12, color=INK,
             x=0.01, ha="left", y=0.985)
fig.subplots_adjust(left=0.045, right=0.99, top=0.9, bottom=0.05)
fig.savefig(out, dpi=120)
