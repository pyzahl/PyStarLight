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

## SNR of the light-curve sections (2026-12-01)

Script: scratchpad `snr_sections.py` (not kept in the repo). Sections: B1 frames 0-17, bottom A 19-30,
B2 32-59 (the partial frames 18 and 31 left out). SNR = mean / std per frame; DNR = drop / sigma_B;
"drop/err" = drop / its standard error (both levels' errors of the mean).

| curve | SNR B1 | SNR A | SNR B2 | SNR B | robust B | drop % | DNR | drop/err | lag-1 B |
|---|---|---|---|---|---|---|---|---|---|
| PyMovie raw target | 29.9 | 46.4 | 27.8 | 28.2 | 25.7 | 11.15 | 3.14 | 14.7 | 0.22 |
| PyMovie / ref01 smoothed 8 (PyOTE-like) | 33.8 | 48.3 | 33.8 | 34.1 | 32.6 | 11.16 | 3.81 | 16.3 | -0.10 |
| PyMovie / ref01..03 sum | 25.9 | 28.8 | 31.7 | 29.3 | 38.7 | 11.13 | 3.26 | 10.9 | -0.07 |
| PSL raw target | 29.7 | 49.2 | 27.4 | 28.4 | 29.0 | 10.99 | 3.12 | 14.9 | 0.20 |
| PSL / ref1 smoothed 8 (PyOTE-like) | 33.1 | 43.7 | 32.2 | 32.2 | 30.7 | 9.67 | 3.11 | 12.9 | -0.02 |
| PSL / 5-ref ensemble, unsmoothed | 33.6 | 35.1 | 33.7 | 34.0 | 34.3 | 10.54 | 3.58 | 12.3 | -0.21 |
| PSL / 5-ref ensemble smoothed 31 (viewer) | 29.9 | 48.5 | 28.6 | 29.3 | 29.1 | 10.40 | 3.05 | 14.2 | 0.13 |

PyOTE itself: PyMovie sigma_B 12448 (SNR 32.2), DNR 3.29 (Carsten's run: ref01 smoothed over 18 readings, not 8;
the 8 was the PyOTE run on PyStarLight's CSV); PSL photometry sigma_B 11795 (SNR 33.2), DNR
3.13. The PyOTE-like rows imitate its normalisation with a centred 8-point running mean (PyOTE's exact
smoothing differs), so they are close to, not equal to, its numbers.

Findings:

- **Extraction is not the limit.** PyMovie and PyStarLight give the same raw SNR (28.2 / 28.4) and drop
  (11.2 / 11.0 %); PyStarLight has fewer outliers (robust 29.0 vs 25.7).
- **Excess noise, the same for every star:** the target scatters 3.5 % per frame where photon + sky
  noise predicts 1.33 %; the references reach SNR 21-30 where 21-85 is predicted. The field shares
  part of it: corr(target, 5-ref ensemble) = 0.56 on the baseline. That fits patchy thin cloud (the
  report: transparency 3, slight flickering) more than scintillation (small for 35 cm and 1 s).
- **Normalisation decides:** dividing by the unsmoothed ensemble removes the common part, baseline SNR
  28 -> 34 (+20 %). The viewer's 31-frame smoothed ensemble only removes slow trends (29.3, about the
  raw value). PyOTE's 8-reading smoothing of one reference sits between. For 1 s frames under thin
  cloud our default window throws SNR away; an automatic window (the one with the lowest reference /
  baseline scatter, like the aperture/optimal choice) would be worth a test.
- **But the unsmoothed ensemble adds its own noise to the bottom** (A 35 instead of 48), so the drop's
  significance falls (12.3 vs 14.2): the gain is only where the target follows the field.
- **The bottom was a calm stretch, not quieter because of the occultation:** in 12-frame windows the
  baseline gives SNR 25-41 (raw), the bottom 49; the ensemble itself was quiet in frames 19-30 (about
  1.5 % vs 2.4 %) and its correlation with the target vanished there (-0.18). Variance ratio
  baseline/bottom F = 3.0 (45, 11 dof), p ≈ 0.03. PyOTE's separate sigma_A (7254 vs sigma_B 11795)
  uses that calm stretch and so narrows its error bars; our step fit uses one noise level.
- Lag-1 autocorrelation of the baseline: +0.2 raw (slow trends), -0.21 with the unsmoothed ensemble
  (dividing by a noisy curve), +0.13 for the viewer's curve.

All CZ-Data events compared the same way, with SORA: [cz_events_comparison.md](cz_events_comparison.md).
