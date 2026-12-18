# Long, shallow events: exoplanet transits and the like (to-do)

**Status 2026-12-17:** built as an experimental tool, `pystarlight transit` (transit.py, transit_plot.py,
transit_viewer.py, lcfile.py; tests/test_transit.py). Test steps 1-2 below are done on simulated data and
against batman (agreement ~1e-7); step 2 on a real TESS file and steps 3-4 are still open. Not done: AAVSO
Exoplanet Database export, NASA Exoplanet Archive look-up of known planets, prayer-bead errors, emcee.

Owner, 2026-12-13: noted for later. Recordings would use long exposures (tens of seconds), so
there are not many frames.

## What works already

- Tracking: the target is dropped from tracking only when it fades below `dim_fraction` (0.4)
  of its usual level, compared with the other stars. A transit of about 1 % never does that.
- Normalisation: the target is divided by the sum of the references, smoothed over 101 rows.
  The target itself is not smoothed, so a slow dip stays in the curve.
- Length: nothing in the code limits the duration of an event.

## What is built for occultations

- `steps.fit_steps` fits flat levels joined by instant jumps. A transit's gradual
  ingress and egress and its curved bottom come out as a staircase. A simulated 1 % transit
  with gradual ingress gave 3 steps at 5k rows and 6 steps at 20k rows.
- `_best_box` (the search for a short dip anywhere in the curve) is O(n²): 0.4 s for 5k rows,
  4.3 s for 20k. That is no problem at long exposures; otherwise bin first.
- There is no detrending against airmass. The target and the references differ in colour, so
  they dim by different amounts at low altitude.
- The diffraction fit, the single-event search, the double-star labelling and the IOTA-ES and
  Tangra reports are all occultation-specific.
- Field rotation over hours (alt-az mounts) has not been tested.

## Plan

- New module `transit.py`:
  - bin the curve if needed;
  - fit a Mandel–Agol transit (limb darkening, Rp/R*, a/R*, impact parameter)
    together with a baseline in airmass or a low polynomial;
  - report the contact times T1–T4, mid time, depth, duration and Rp/R*, with errors from
    MCMC or a bootstrap.
- Model (2026-12-15): write our own (numpy + scipy). Sum the dimmed starlight in rings across
  the disc, quadratic limb darkening by default, about 50 lines; each long exposure averaged over
  sub-steps. Check it in the tests against PyAstronomy's `MandelAgolLC` (MIT), not a dependency.
  `batman` is GPL-3 as far as I know (check its LICENSE before any use): do not depend on it in MIT code.
- Viewer: an analysis mode "transit" that skips the step fit, the diffraction fit and the
  occultation reports, and shows its own figure.
- Until then: export the CSV and fit it in a dedicated tool (batman / juliet / exoplanet,
  AstroImageJ).

## Estimate (2026-12-15, rough, not measured)

About 2–3 working sessions for a usable first version:

| part | what | size |
|---|---|---|
| model | ring sum, quadratic limb darkening (other laws optional), each exposure averaged over its start and end stamps; geometry from mid time, Rp/R*, duration, impact parameter; tests against PyAstronomy `MandelAgolLC` and an analytic case | ~0.5 session, ~150 lines + tests |
| fit | scipy least squares, transit plus baseline (airmass per frame from site + RA/Dec of the plate solution, or a low polynomial); limb darkening fixed from filter + stellar temperature, or free | 0.5–1 session |
| errors | bootstrap or prayer bead (shifted residuals) plus a red-noise factor; emcee as an optional extra | ~0.5 session |
| viewer + output | "transit" mode (no step fit, diffraction fit or occultation reports); figure with data, model, residuals, binned points; JSON / CSV; maybe export to AAVSO Exoplanet Database / ETD (no IOTA-style form exists) | ~1 session |
| docs | manual section, CHANGELOG | small |

Not code work:

- A real transit to test on: a bright hot Jupiter, 1–2 % deep, a few hours with baseline before and after.
  A simulated curve only checks the code.
- Precision: a few millimag per point. This depends on the observing: flats, slight defocus, steady
  pointing, comparison stars of similar colour. Our photometry has not been checked at that level.

Order: model + fit on simulated data first (1–1.5 sessions); the viewer part once a recording exists.

## References

- Mandel & Agol 2002, ApJ 580, L171: the exact light curve, quadratic and nonlinear limb darkening.
- Kreidberg 2015, PASP 127, 1161 (batman): any limb-darkening law by summing the disc in rings,
  with an error bound and the step size that meets it.
- Kipping 2010, MNRAS 408, 1758: long exposures smear the transit; average the model over sub-steps.
- Seager & Mallén-Ornelas 2003, ApJ 585, 1038: contact times T1–T4, durations and how they relate
  to the transit's geometry.
- Agol, Luger & Foreman-Mackey 2020, AJ 159, 123: exact formulas without numerical trouble, any
  polynomial limb darkening (starry, exoplanet).
- Eastman, Gaudi & Agol 2013, PASP 125, 83: EXOFAST and fixes to the Mandel–Agol code.

## How others do it, and test data (2026-12-17)

- **Exoplanet Watch** (NASA citizen science,
  https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/how-to-analyze-your-data/):
  its pipeline is EXOTIC (https://github.com/rzellem/EXOTIC, Python, also as Colab notebooks). It starts
  from raw FITS images: darks / flats / biases, a comparison star, aperture and sky annulus, then a
  transit model fitted for depth and mid-transit time. Results go to the AAVSO Exoplanet Database
  (format: https://app.aavso.org/exosite/doc). Worth reading for the fit's details (priors, detrending)
  and as the obvious output format; running EXOTIC on one of our recordings would give a reference result.
- **TESS light curves** (MAST, https://archive.stsci.edu/missions-and-data/tess): `*_lc.fits` files
  of 2-minute cadence (SPOC), columns `TIME` (BTJD = BJD - 2457000), `SAP_FLUX`, `PDCSAP_FLUX`,
  `QUALITY`. A known hot Jupiter's sector gives many real transits to test the model and fit on,
  with published parameters to compare. They are light curves, not images: they test the fit, not our
  photometry. Single files via the MAST Portal or astroquery; per-sector cURL scripts at
  https://archive.stsci.edu/tess/bulk_downloads.html (whole sectors, far more than needed).
- So the order above gets a step in between: simulated curve, then a TESS light curve, then our own
  recording (compared with EXOTIC on the same images).

## Test order (2026-12-17)

The owner has no transit recordings planned; the mode is meant as an experimental option, for
curiosity and for others who may record transits some day. So the tests must stand on public data.

1. **Model against batman** (Kreidberg 2015), as a test only, never a runtime dependency: a grid of
   radius ratio, impact parameter and limb darkening, agreement to ~1e-6, including the hard cases
   (grazing, planet exactly over the star's centre, at the limb). TESS data cannot check this: their
   noise (~1e-4) hides a 1e-5 model error.
2. **Fit on TESS 2-minute light curves** of a bright hot Jupiter with published values (NASA Exoplanet
   Archive), e.g. WASP-18 b or WASP-121 b (~1 % deep): single transits and all together. The spread of
   single-transit results checks the error bars. The same star's 10 / 30-minute FFI light curves
   check the exposure smearing (Kipping 2010).
3. **TESS made to look like one night of ours:** one transit cut to ~4 h, an airmass-shaped trend and
   our noise level added, fitted with the baseline model. TESS's `PDCSAP_FLUX` is already detrended
   and dilution-corrected, so this is the only test of the baseline before real data exist.
4. **A real ground recording** whenever one turns up, with EXOTIC on the same images as the cross-check.

TESS differs from ours: red band (600-1000 nm, weaker limb darkening: take the published TESS
coefficients), 21"/px (dilution already corrected), many transits. Steps 1 + 2 + 3 are ~1 session
including the code, within the estimate above. Small TESS files (one target, one sector) could be
kept as test data if their size allows, otherwise fetched by hand and the tests skipped without them.
