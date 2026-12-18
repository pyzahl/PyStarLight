# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "lightkurve",
#     "matplotlib",
#     "starlight-photometry",
# ]
#
# [tool.uv.sources]
# starlight-photometry = { path = "..", editable = true }
# ///
"""Fetch a TESS light curve from MAST, save it as a CSV for pystarlight transit, fit and plot it.

    uv run tests/mast_lc.py                                 # WASP-121 b, first SPOC sector
    uv run tests/mast_lc.py "WASP-18" 0 0.9414526           # star, sector index, period in days
    pystarlight transit mast_data/WASP-121_s0007.csv --period 1.2749255 --fit-ld

Not a pytest test (needs the network and lightkurve). The CSV has the columns BJD_TDB, flux,
flux_err (PDCSAP flux, points flagged by the pipeline and NaN rows left out); lcfile.read_table
reads it and takes the times as BJD_TDB from the column name. With a period the transit is fitted
(transit.fit, limb darkening fitted: TESS's red band darkens the limb less than the defaults) and
the data with the fit are shown and saved as mast_data/<name>-fit.png.
"""

import sys
from pathlib import Path

import lightkurve as lk
import matplotlib.pyplot as plt
import numpy as np

KNOWN_PERIODS = {"WASP-121": 1.2749255, "WASP-18": 0.9414526}     # days

target = sys.argv[1] if len(sys.argv) > 1 else "WASP-121"
index = int(sys.argv[2]) if len(sys.argv) > 2 else 0
period = float(sys.argv[3]) if len(sys.argv) > 3 else KNOWN_PERIODS.get(target)

# Search for SPOC 2-minute (120s) or 20-second (20s) light curves on MAST
search_result = lk.search_lightcurve(target, mission="TESS", author="SPOC")
print(search_result)

# Download one sector (index 0: the first, e.g. Sector 7 for WASP-121 b); quality-flagged points removed
lc = search_result[index].download(download_dir="./mast_data")

# Inspect available flux columns (SAP_FLUX vs PDCSAP_FLUX)
print(lc.colnames)

# CSV for pystarlight transit: full BJD_TDB (TESS times are BTJD = BJD_TDB - 2457000)
bjd = np.asarray(lc.time.tdb.jd, dtype=float)
flux = np.asarray(lc.pdcsap_flux.value, dtype=float)
err = np.asarray(lc.pdcsap_flux_err.value, dtype=float)
ok = np.isfinite(bjd) & np.isfinite(flux) & np.isfinite(err) & (err > 0)
sector = lc.meta.get("SECTOR")
name = f"{target.replace(' ', '_')}_s{int(sector):04d}" if sector is not None else target.replace(" ", "_")
out = Path("./mast_data") / f"{name}.csv"
out.parent.mkdir(exist_ok=True)
exposure = float(np.median(np.diff(bjd[ok]))) if ok.sum() > 1 else 0.0      # days
with open(out, "w") as f:
    f.write(f"# {target}, TESS sector {sector}, SPOC PDCSAP flux, {exposure * 1440:.2f} min cadence\n")
    meta = lc.meta
    f.write(f"# object {meta.get('OBJECT', '')}  RA {meta.get('RA_OBJ')}  Dec {meta.get('DEC_OBJ')}\n")
    f.write("BJD_TDB,flux,flux_err\n")
    for t, y, e in zip(bjd[ok], flux[ok], err[ok]):
        f.write(f"{t:.7f},{y:.3f},{e:.3f}\n")
print(f"wrote {out} ({int(ok.sum())} points)")

lc.plot(column="pdcsap_flux")

if period is None:
    print(f"no period for {target}: give it as the third argument to fit the transit")
    plt.show()
    sys.exit(0)

# --------------------------------------------------------------------------- fit and plot
from pystarlight import transit as tr  # noqa: E402
from pystarlight import transit_plot as tplot  # noqa: E402

t, y, e = bjd[ok], flux[ok], err[ok]
fit = tr.fit(t, y, e, period=period, exposure=exposure, fit_period=True, fit_ld=True)
print("\n".join(tplot.result_lines(fit)))
p = fit.params
scale = float(np.median(y))

fig, (ax_all, ax_fold, ax_res) = plt.subplots(3, 1, figsize=(10, 9), height_ratios=[1, 1.4, 0.6],
                                              constrained_layout=True)
# whole sector: data, and the transit model times each transit's fitted baseline
ax_all.plot(t - 2457000, y / scale, ".", ms=1, color="0.6", label="PDCSAP flux")
for g in np.unique(fit.groups):
    m = fit.groups == g
    ax_all.plot(fit.t[m] - 2457000, fit.model[m], "-", color="C3", lw=1,
                label="transit x baseline" if g == fit.groups.min() else None)
ax_all.set_xlabel("BTJD (BJD_TDB - 2457000) in d")
ax_all.set_ylabel("Relative flux")
ax_all.legend(loc="lower left", fontsize=8)
ax_all.set_title(f"{target}, TESS sector {sector}: {np.unique(fit.groups).size} transits fitted")

# folded on the fitted period, divided by the baseline: data, 5-minute bins, model
phase_h = ((fit.t - p.t0 + 0.5 * p.period) % p.period - 0.5 * p.period) * 24
det = fit.flux / fit.baseline
o = np.argsort(phase_h)
ax_fold.plot(phase_h, det, ".", ms=1.5, color="0.6", alpha=0.6, label="data / baseline")
bx, by, be = tplot.binned(phase_h, det, 5 / 60)
ax_fold.errorbar(bx, by, be, fmt="o", ms=3, color="k", lw=0.8, label="5 min bins")
fine = np.linspace(phase_h.min(), phase_h.max(), 3000)
ax_fold.plot(fine, tr.light_curve(p.t0 + fine / 24, p, fit.exposure, fit.supersample), "-", color="C3",
             lw=1.5, label="fit")
for key in ("T1", "T2", "T3", "T4"):
    if np.isfinite(fit.contacts.get(key, np.nan)):
        ax_fold.axvline((fit.contacts[key] - p.t0) * 24, color="0.7", lw=0.6, ls=":")
ax_fold.set_ylabel("Flux / baseline")
ax_fold.legend(loc="lower left", fontsize=8)
ax_fold.text(0.99, 0.03, "\n".join(tplot.result_lines(fit)[:5]), transform=ax_fold.transAxes, ha="right",
             va="bottom", fontsize=7, family="monospace", multialignment="left")

res = (fit.flux - fit.model) * 1e3
ax_res.plot(phase_h, res, ".", ms=1.5, color="0.6", alpha=0.6)
rx, ry, re_ = tplot.binned(phase_h[o], res[o], 5 / 60)
ax_res.errorbar(rx, ry, re_, fmt="o", ms=3, color="k", lw=0.8)
ax_res.axhline(0, color="C3", lw=0.8)
ax_res.set_xlabel("Time from mid-transit in h (folded on the fitted period)")
ax_res.set_ylabel("Residual in ppt")

png = out.with_name(f"{name}-fit.png")
fig.savefig(png, dpi=150)
print(f"wrote {png}")
plt.show()
