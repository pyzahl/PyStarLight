# Long, shallow events: exoplanet transits and the like (to-do)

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
  - fit a Mandel–Agol transit (limb darkening, Rp/R*, a/R*, impact parameter;
    `batman` as an optional extra) together with a baseline in airmass or a low polynomial;
  - report the contact times T1–T4, mid time, depth, duration and Rp/R*, with errors from
    MCMC or a bootstrap.
- Viewer: an analysis mode "transit" that skips the step fit, the diffraction fit and the
  occultation reports, and shows its own figure.
- Until then: export the CSV and fit it in a dedicated tool (batman / juliet / exoplanet,
  AstroImageJ).
