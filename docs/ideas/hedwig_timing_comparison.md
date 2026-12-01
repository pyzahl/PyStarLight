# (476) Hedwig, 2026-09-19: PyOTE vs SORA vs PyStarLight (to be revisited)

Notes from 2026-11-30. Nothing was changed in the code; this is an evaluation to come back to.

Data: `CZ-Data/20260919_(476)_Hedwig/` (Carsten Ziolek, DVTI+CAM IMX430, ADV, 1.0 s exposures,
C-14 + 0.4x). The owner's SORA script: `SORA/sora_fir.py`, input `SORA/lc.cvs` (identical to the
PyStarLight `.pystarlight.csv` of the 18:54 run).

## Time stamps: ADV stores the centre, the CSVs carry the start

The ADV file stores the mid-exposure time (`UtcMidExposureTimestamp`). Adv2's
`StartOfExposureTimestampString` is mid - exposure/2, and that string is what PyMovie and
PyStarLight write to `timeInfo` (`movie.py` AdvReader.read). Read from this file:

| frame | stored mid | CSV `timeInfo` (start) | exposure |
|---|---|---|---|
| 0  | 18:55:59.402  | 18:55:58.902 | 1.000 s |
| 19 | 18:56:18.403  | 18:56:17.903 | 1.000 s |
| 31 | 18:56:30.4045 | 18:56:29.905 | 0.999 s |
| 59 | 18:56:58.406  | 18:56:57.906 | 1.000 s |

The camera overlay on frame 59 reads "18:56:57.907-58.907" (the exposure), consistent.
The owner first objected ("ADV is exposure center"); true for the file, not for the CSV column.

## SORA treats a point's time as mid-exposure

`sora/lightcurve/core.py:715` (sora-astro 0.3.3) integrates the model over t ± exptime/2. The
script passes the CSV (start) times, so SORA's printed times are 0.5 s early. Fix in the script:
`time_sec + exptime/2` (or `tref` half an exposure later).

## Results (UTC 18:56:..)

| | D | R | duration |
|---|---|---|---|
| SORA as printed | 17.361 ± 0.29 | 29.718 ± 0.13 | 12.36 |
| SORA + 0.5 s | 17.861 | 30.218 | 12.36 |
| PyOTE (PyMovie photometry, Carsten's report) | 17.903 ± 0.31 | 29.905 ± 0.31 | 12.00 |
| PyOTE (PyStarLight photometry) | 17.903 ± 0.31 | 29.905 ± 0.31 | 12.00 |
| PyStarLight step fit (mid-exposure) | 17.654 ± 0.58 | 30.304 ± 0.74 | 12.65 ± 0.94 |
| PyStarLight diffraction fit | 17.643 ± 0.33 | 30.283 ± 0.34 | 12.64 |

All agree within about 1 sigma once SORA is shifted.

## Observations

- PyOTE's curved grey line is its normalisation reference (ref01, smoothed over 8 readings). Its
  trend is real: all 5 references rise ~5 % in frames 54-58 (report: thin cloud, slight
  flickering). It does not move D: D = 17.903 with both photometries. The owner suspected it
  shifted the left edge; not supported.
- PyOTE snaps both edges to frame boundaries (subframe 19.0000 / 31.0000): a partial frame within
  the ~3 % noise counts as fully in or out. At R the data show a partial frame: frame 30 = 0.907,
  31 = 0.972, 32 = 1.016 (bottom ~0.90) -> R ≈ 30.18, as SORA (30.22) and ours (30.28 / 30.30).
  At D the data cannot decide (frame 18 = 0.982, 19 = 0.916 -> 17.7 vs 18.1).
- SORA's extra physics is irrelevant at 1 s frames: Fresnel 0.048 s, star 0.085 s (0.5 km set by
  hand, likely too large for G 14.6). No asteroid shape enters the light-curve fit. `loop=10000`
  samples D/R for the chi² minimum; it is not a noise Monte Carlo.
- SORA's errors are too small: chi²/dof = 3.3 because `dflux` is photon noise only (no
  scintillation). Scaled by sqrt(3.3): about ±0.53 (D), ±0.24 (R).
- Prediction check: 122 km body, 45.6 km off the centre line -> chord ~81 km (13.8 s); observed
  12.0-12.65 s (70-74 km) is plausible.

## PyStarLight items to look at

1. Step fit sigma 0.58 / 0.74 s vs diffraction fit 0.33 / 0.34 s on essentially the same model at
   this exposure: one of the two Monte Carlos is off (step pessimistic or diffraction optimistic).
2. (Withdrawn: the `event.json` note "no event: step_fit.events is empty" is a legend for the
   no-event case, not a claim; reworded 2026-11-30 to "when the step fit finds no event, ...".)
3. The diffraction fit ran although Fresnel 0.046 s is below 10 % of the 1 s frame (the
   `diffr: auto` threshold): mode set to "on", or the auto check let it through. Not checked.
4. Possibly: export a SORA-ready file (mid-exposure times) or note the convention in the PyOTE
   CSV header, so others do not repeat the 0.5 s slip.
