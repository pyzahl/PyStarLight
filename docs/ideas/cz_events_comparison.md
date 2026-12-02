# CZ-Data events: D/R times and section SNR, PyOTE vs PyStarLight vs SORA (2026-12-01)

Follow-up of [hedwig_timing_comparison.md](hedwig_timing_comparison.md). Fresh PyStarLight 1.2.1 batch
runs (`pystarlight analyze --batch`, the saved apertures; Patroclus `--auto` with `[auto] min_snr = 5`)
on scratch copies (links to the videos), never in CZ-Data. Carsten's results: his IOTA-ES reports
(PyOTE on PyMovie, as submitted) and PyOTE logs. SORA 0.3.3 `occ_lcfit` (fastchi, 20000 trials,
`sigma='auto'`: the noise from outside the event) on target / sum of the references, times
mid-exposure, distance and shadow speed from JPL Horizons, star 0.05 km, 0.65 +- 0.30 um, one fit per
step-fit event in a window clipped to keep other events' edges out. Scripts (scratchpad, not kept):
`run_all.sh`, `sora_cmp.py`, `compare.py`.

## Times: differences to the PyStarLight step fit (ms)

| event | exposure | PSL 1 sigma D / R | report (PyOTE) - PSL D / R | SORA - PSL D / R | diffraction - PSL D / R |
|---|---|---|---|---|---|
| (709) Fringilla A | 75 ms | 18 / 23 | -8 / -6 | +34 / -26 | (double star, see log) |
| (709) Fringilla B | 75 ms | 20 / 25 | 0 / -7 | -14 / -2 | |
| (617) Menoetius * | 100 ms | 14 / 13 | -7 / +8 | -12 / -72 (SORA error 0: degenerate) | |
| (201161) 2002 LF35 | 79 ms | 19 / 29 | +13 / +32 | +2 / +32 | 0 / +3 |
| (301796) 2010 OW41 ** | 30 ms | 16 / 11 | -5 / +5 | +23 / -31 | +18 / -29 |
| (33092) 1997 YR1 | 80 ms | 19 / 26 | -4 / +26 | +9 / +3 | +11 / -4 |
| (3450) Dommanget | 25 ms | 4 / 5 | 0 / 0 | +3 / -4 | +2 / -3 |
| (476) Hedwig | 1000 ms | 577 / 742 | +249 / -399 | +289 / -282 | -11 / -21 |
| (199) Byblis | 6 ms | 2 / 2 | (no report) | -2 / +5 | -6 / +6 |

\* the whole-curve step fit found no event (see bugs); a step fit on rows 1900-2300 is used.
\** the saved apertures.json had no target role (see bugs); `ap7` (UCAC4 647-030885) set as target in the
scratch copy.

- **The time conventions agree:** at 25-100 ms exposures the report (PyOTE, start-of-exposure stamps)
  and our mid-exposure step fit differ by 0-13 ms at D and 0-32 ms at R, within about 1 sigma; no
  half-exposure offset anywhere. Dommanget (25 ms, DNR 7) agrees to the millisecond.
- **Diffraction-aware fits move OW41's edges inward** by 20-30 ms: SORA and our diffraction fit agree
  with each other (D 51.596 / 51.601, R 51.889 / 51.887) and both differ from the two step fits
  (PyOTE, ours) by 2-3 sigma. Fresnel scale there ~0.05 s, longer than the 30 ms frame. But OW41 is
  also a double star (Carsten: second star d/r 51.653-51.803, a satellite point at 51.863), which a
  single-star model does not describe: to be looked at before trusting either.
- **Hedwig (1 s)** stays the only case where the methods spread by a sizeable fraction of a frame
  (0.25-0.4 s), inside their errors.
- SORA's `sigma='auto'` errors are close to ours (Fringilla, LF35, YR1) or smaller; for Menoetius
  its interval collapsed to 0 (all trials above chi2_min + 1): not usable there.
- Not found by PyStarLight: the one-frame events Carsten reported (YR1 B: d/r 19:41:50.858; OW41
  satellite G/B 21:56:51.863) and OW41's second star; the step fit keeps steps of at least 2 rows.

## SNR of the baseline per frame (B: rows within max(2 x duration, 100 frames) of the event, 2 exposures off any edge)

| event | PSL raw | PyMovie raw | PSL / ensemble smoothed 31 (viewer) | PSL / ensemble unsmoothed | PyMovie / PyOTE's reference & smoothing | PyOTE log |
|---|---|---|---|---|---|---|
| Fringilla (A) | 12.4 | 12.2 | 12.5 | 10.6 | 12.2 (ref02, 160) | 12.2 |
| Menoetius | 7.0 | 6.7 | 5.3 | 5.1 | — | 6.5 |
| 2002 LF35 | 2.7 | 3.3 | 3.4 | 3.5 | 4.5 (track, 44) | 5.0 |
| 2010 OW41 | 5.3 | 6.1 | 5.3 | 5.3 | 6.1 (track, 270) | 7.3-7.8 |
| 1997 YR1 | 5.1 | 5.4 | 5.1 | 5.0 | 5.5 (track, 120) | 5.8 |
| Dommanget | 7.5 | 7.7 | 7.6 | 7.0 | — | 7.2 |
| Hedwig | 28.0 | 27.9 | 29.0 | 33.6 | 30.5 (ref01, 18) | 32.2 |
| Byblis | 3.1 | — | 2.8 | 2.5 | — | — |

(PyOTE's own B / sigma_B uses its own D/R zones and baseline selection, so it differs from our sections.)

- **Faint targets at short exposures: PyMovie's photometry is 5-20 % better than ours** (LF35 2.7 vs 3.3,
  OW41 5.3 vs 6.1, YR1 5.1 vs 5.4); bright or long exposures are equal (Fringilla, Dommanget, Hedwig,
  Menoetius). Likely the aperture: ours is 1.5 FWHM (sky-limited targets do best near 0.85 FWHM, see
  config_template `radius_fwhm`), and `photometry = "auto"` decides on the bright references' scatter,
  not on the target's.
- **Normalisation rarely helps at short exposures** and the unsmoothed ensemble usually hurts (faint
  references add their noise): only Hedwig (1 s, thin cloud) gains from it. Under fast cloud
  (Menoetius, references scatter ~40 %) the 31-row smoothed ensemble even costs SNR (7.0 -> 5.3).
  PyOTE's choice of one bright "track" star with long smoothing gains on LF35 (3.3 -> 4.5).
- **The bottom** of LF35 comes out at -5 % of the baseline in our photometry (+15 % in PyMovie's), both
  within the error of 5 rows.

## Bugs and items found

Fixed 2026-12-01: 1 and 2 (and the reports now take the deepest event, `steps.main_event`). Rerun:
Menoetius whole curve D 22:44:02.822 / R 22:44:22.925 (report 02.820 / 22.933), plus a weak cloud
dip at 22:41 (DNR 1.5) that the reports no longer take; OW41 with the original apertures.json:
`ap7` taken as the target with a WARNING.

1. **Step fit misses a 94 % drop under clouds (Menoetius):** the change points include the event, but
   with `max_steps` 10 the cloud wander takes most steps, and the `dips_only` merge then removes the
   66-sigma D (rows 1850-2400: only R kept, at a shifted time; whole curve: nothing, or with
   `min_significance=0` one 225-s dip). `dips_only=False` finds D 201.98 s / R 222.08 s at 66 / 79
   sigma.
2. **A saved apertures.json without a target role is analysed silently** with `ref1` as the target
   (OW41, saved by PyStarLight 0.1.0: the target `ap7` has role ""): batch should stop or warn.
3. Single-frame events (satellites, second stars) are below the step fit's 2-row minimum.
4. Photometry choice and radius for faint targets (above).
5. Correction to the Hedwig notes: Carsten's PyOTE run smoothed ref01 over **18** readings (the 8 was
   the PyOTE run on PyStarLight's CSV).

## Per-event tables

## 20250116_(709) Fringilla

exposure 0.075 s, rows 799, refs 7, photometry aperture, step-fit noise 0.003624, distance 2.12135852316716 au

**Times** (UTC; PyStarLight / SORA mid-exposure; ± 1 sigma, report Acc as submitted)

| source | event | D | ± | R | ± | duration |
|---|---|---|---|---|---|---|
| report pos_A | D/R | 17:54:59.752 | 0.069 | 17:55:09.900 | 0.069 | 10.148 |
| report pos_B | D/R | 17:55:03.386 | 0.025 | 17:55:06.149 | 0.025 | 2.763 |
| PSL step fit | 0 | 17:54:59.760 | 0.018 | 17:55:09.906 | 0.023 | 10.146 |
| SORA | 0 | 17:54:59.794 | 0.011 | 17:55:09.880 | 0.008 | 10.086 |
| PSL step fit | 1 | 17:55:03.386 | 0.020 | 17:55:06.156 | 0.025 | 2.771 |
| SORA | 1 | 17:55:03.372 | 0.002 | 17:55:06.154 | 0.006 | 2.782 |

**SNR of the sections** (B baseline, A bottom; per frame)

| event | curve | SNR B | SNR A | drop % | DNR | n B / n A |
|---|---|---|---|---|---|---|
| 0 | PSL raw | 12.4 | 12.4 | 36.3 | 4.52 | 537 / 94 |
| 0 | PSL / ensemble unsmoothed | 10.6 | 9.7 | 36.1 | 3.83 | 537 / 94 |
| 0 | PSL / ensemble smoothed 31 (viewer) | 12.5 | 12.1 | 36.0 | 4.50 | 537 / 94 |
| 0 | PyMovie raw | 12.2 | 11.9 | 36.0 | 4.41 | 537 / 94 |
| 0 | PyMovie / ref02 smoothed 160 (PyOTE) | 12.2 | 11.8 | 35.4 | 4.31 | 537 / 94 |
| 1 | PSL raw | 12.9 | 7.0 | 69.3 | 8.92 | 98 / 35 |
| 1 | PSL / ensemble unsmoothed | 9.5 | 6.6 | 69.4 | 6.60 | 98 / 35 |
| 1 | PSL / ensemble smoothed 31 (viewer) | 13.0 | 7.0 | 69.4 | 9.05 | 98 / 35 |
| 1 | PyMovie raw | 12.6 | 7.7 | 69.7 | 8.75 | 98 / 35 |
| 1 | PyMovie / ref02 smoothed 160 (PyOTE) | 12.5 | 7.7 | 69.8 | 8.70 | 98 / 35 |
| PyOTE (20250116_175504_(709)_Fringilla_pyMovie.pyote_log.txt) | ref signal-ref02, smoothing 160 | 12.2 | 3.5 | 44.6 | 5.45 | |
| PyOTE (20250116_175504_(709)_Fringilla_pyMovie.pyote_log.txt) | ref signal-ref02, smoothing 160 | 12.6 | 7.8 | 53.0 | 6.69 | |

## 20260104_(617) Patroclus&Menoetius

exposure 0.1 s, rows 3601, refs 3, photometry aperture, step-fit noise 0.015831, distance 4.24150428684469 au

**Times** (UTC; PyStarLight / SORA mid-exposure; ± 1 sigma, report Acc as submitted)

| source | event | D | ± | R | ± | duration |
|---|---|---|---|---|---|---|
| report pos | D/R | 22:44:02.820 | 0.028 | 22:44:22.933 | 0.028 | 20.113 |
| PSL step fit | 0 | 22:44:02.827 | 0.014 | 22:44:22.925 | 0.013 | 20.098 |
| SORA | 0 | 22:44:02.815 | 0.000 | 22:44:22.853 | 0.000 | 20.037 |

**SNR of the sections** (B baseline, A bottom; per frame)

| event | curve | SNR B | SNR A | drop % | DNR | n B / n A |
|---|---|---|---|---|---|---|
| 0 | PSL raw | 7.0 | 0.7 | 94.2 | 6.56 | 800 / 199 |
| 0 | PSL / ensemble unsmoothed | 5.1 | 0.7 | 94.0 | 4.79 | 800 / 199 |
| 0 | PSL / ensemble smoothed 31 (viewer) | 5.3 | 0.7 | 94.0 | 4.98 | 800 / 199 |
| 0 | PyMovie raw | 6.7 | 0.8 | 94.1 | 6.34 | 800 / 199 |
| 0 | PyMovie / ref01 smoothed None (PyOTE) | 2.5 | 0.8 | 93.2 | 2.33 | 800 / 199 |
| PyOTE (20260104_(617)_Menoetius1_pyMovie.pyote_log.txt) | ref signal-ref01, smoothing None | 6.5 | 0.8 | 94.3 | 6.17 | |

## 20260203_(201161) 2002 LF35

exposure 0.079 s, rows 750, refs 5, photometry aperture, step-fit noise 0.00295, distance 2.36555257045815 au

**Times** (UTC; PyStarLight / SORA mid-exposure; ± 1 sigma, report Acc as submitted)

| source | event | D | ± | R | ± | duration |
|---|---|---|---|---|---|---|
| report pos | D/R | 18:45:16.279 | 0.041 | 18:45:16.839 | 0.041 | 0.560 |
| PSL step fit | 0 | 18:45:16.266 | 0.019 | 18:45:16.807 | 0.029 | 0.540 |
| PSL diffraction | 0 | 18:45:16.266 | 0.021 | 18:45:16.810 | 0.024 | 0.544 |
| SORA | 0 | 18:45:16.268 | 0.023 | 18:45:16.839 | 0.049 | 0.571 |

**SNR of the sections** (B baseline, A bottom; per frame)

| event | curve | SNR B | SNR A | drop % | DNR | n B / n A |
|---|---|---|---|---|---|---|
| 0 | PSL raw | 2.7 | -0.2 | 104.8 | 2.85 | 193 / 5 |
| 0 | PSL / ensemble unsmoothed | 3.5 | -0.2 | 105.8 | 3.65 | 193 / 5 |
| 0 | PSL / ensemble smoothed 31 (viewer) | 3.4 | -0.2 | 105.1 | 3.62 | 193 / 5 |
| 0 | PyMovie raw | 3.3 | 1.2 | 84.5 | 2.76 | 193 / 5 |
| 0 | PyMovie / track smoothed 44 (PyOTE) | 4.5 | 1.2 | 84.6 | 3.82 | 193 / 5 |
| PyOTE (20260203_(201161)_2002LF35_pyMovie.pyote_log.txt) | ref signal-track, smoothing 44 | 5.0 | 1.4 | 84.9 | 4.23 | |

## 20260225_(301796) 2010 OW41

exposure 0.03 s, rows 2001, refs 7, photometry aperture, step-fit noise 0.004522, distance 3.34704681866874 au

**Times** (UTC; PyStarLight / SORA mid-exposure; ± 1 sigma, report Acc as submitted)

| source | event | D | ± | R | ± | duration |
|---|---|---|---|---|---|---|
| report A-Satellite_pos | G/B | 21:56:51.863 | 0.015 | 21:56:51.863 | 0.015 | 0.000 |
| report A_pos | D/R | 21:56:51.573 | 0.010 | 21:56:51.923 | 0.015 | 0.350 |
| report B_pos | d/r | 21:56:51.653 | 0.005 | 21:56:51.803 | 0.015 | 0.150 |
| PSL step fit | 0 | 21:56:51.578 | 0.016 | 21:56:51.918 | 0.011 | 0.341 |
| PSL diffraction | 0 | 21:56:51.596 | 0.006 | 21:56:51.889 | 0.006 | 0.293 |
| SORA | 0 | 21:56:51.601 | 0.005 | 21:56:51.887 | 0.004 | 0.287 |

**SNR of the sections** (B baseline, A bottom; per frame)

| event | curve | SNR B | SNR A | drop % | DNR | n B / n A |
|---|---|---|---|---|---|---|
| 0 | PSL raw | 5.3 | 0.6 | 88.2 | 4.66 | 196 / 9 |
| 0 | PSL / ensemble unsmoothed | 5.3 | 0.6 | 87.9 | 4.64 | 196 / 9 |
| 0 | PSL / ensemble smoothed 31 (viewer) | 5.3 | 0.6 | 88.2 | 4.66 | 196 / 9 |
| 0 | PyMovie raw | 6.1 | 0.5 | 89.3 | 5.47 | 196 / 9 |
| 0 | PyMovie / track smoothed 270 (PyOTE) | 6.1 | 0.5 | 89.3 | 5.47 | 196 / 9 |
| PyOTE (pyMovie.pyote_log.txt) | ref signal-track, smoothing 270 | 17.8 | nan | 105.3 | 18.71 | |
| PyOTE (pyMovie.pyote_log.txt) | ref signal-track, smoothing 270 | 7.8 | 17.8 | 56.7 | 4.43 | |
| PyOTE (pyMovie.pyote_log.txt) | ref signal-track, smoothing 270 | 7.3 | 1.9 | 73.8 | 5.36 | |

## 20260302_(33092) 1997 YR1

exposure 0.08 s, rows 750, refs 4, photometry aperture, step-fit noise 0.001522, distance 3.00750316406776 au

**Times** (UTC; PyStarLight / SORA mid-exposure; ± 1 sigma, report Acc as submitted)

| source | event | D | ± | R | ± | duration |
|---|---|---|---|---|---|---|
| report A_pos | D/R | 19:41:51.178 | 0.035 | 19:41:51.704 | 0.035 | 0.526 |
| report B_pos | d/r | 19:41:50.858 | 0.040 | 19:41:50.858 | 0.040 | 0.000 |
| PSL step fit | 0 | 19:41:51.182 | 0.019 | 19:41:51.678 | 0.026 | 0.496 |
| PSL diffraction | 0 | 19:41:51.193 | 0.027 | 19:41:51.674 | 0.027 | 0.481 |
| SORA | 0 | 19:41:51.191 | 0.013 | 19:41:51.681 | 0.025 | 0.491 |

**SNR of the sections** (B baseline, A bottom; per frame)

| event | curve | SNR B | SNR A | drop % | DNR | n B / n A |
|---|---|---|---|---|---|---|
| 0 | PSL raw | 5.1 | 2.3 | 74.1 | 3.78 | 196 / 4 |
| 0 | PSL / ensemble unsmoothed | 5.0 | 2.3 | 73.3 | 3.64 | 196 / 4 |
| 0 | PSL / ensemble smoothed 31 (viewer) | 5.1 | 2.3 | 73.7 | 3.75 | 196 / 4 |
| 0 | PyMovie raw | 5.4 | 4.2 | 75.3 | 4.10 | 196 / 4 |
| 0 | PyMovie / track smoothed 120 (PyOTE) | 5.5 | 4.2 | 75.4 | 4.13 | 196 / 4 |
| PyOTE (20260302_(33092)_1997YR1_pyMovie.pyote_log.txt) | ref signal-track, smoothing 120 | 5.8 | 3.6 | 75.3 | 4.39 | |

## 20260312_(3450) Dommanget

exposure 0.025 s, rows 2401, refs 5, photometry aperture, step-fit noise 0.015045, distance 2.24060413563251 au

**Times** (UTC; PyStarLight / SORA mid-exposure; ± 1 sigma, report Acc as submitted)

| source | event | D | ± | R | ± | duration |
|---|---|---|---|---|---|---|
| report pos | D/R | 21:53:00.923 | 0.006 | 21:53:02.409 | 0.006 | 1.486 |
| PSL step fit | 0 | 21:53:00.923 | 0.004 | 21:53:02.409 | 0.005 | 1.486 |
| PSL diffraction | 0 | 21:53:00.925 | 0.002 | 21:53:02.406 | 0.002 | 1.481 |
| SORA | 0 | 21:53:00.926 | 0.001 | 21:53:02.405 | 0.002 | 1.479 |

**SNR of the sections** (B baseline, A bottom; per frame)

| event | curve | SNR B | SNR A | drop % | DNR | n B / n A |
|---|---|---|---|---|---|---|
| 0 | PSL raw | 7.5 | 0.3 | 98.1 | 7.36 | 234 / 58 |
| 0 | PSL / ensemble unsmoothed | 7.0 | 0.3 | 98.2 | 6.86 | 234 / 58 |
| 0 | PSL / ensemble smoothed 31 (viewer) | 7.6 | 0.3 | 98.1 | 7.44 | 234 / 58 |
| 0 | PyMovie raw | 7.7 | 0.5 | 97.1 | 7.48 | 234 / 58 |
| PyOTE (20260312_(3450)_Dommanget_pyMovie.pyote_log.txt) | ref signal-track, smoothing 988 | 7.2 | 0.5 | 97.0 | 7.01 | |

## 20260919_(476)_Hedwig

exposure 1.0 s, rows 60, refs 5, photometry aperture, step-fit noise 0.010943, distance 1.62996776204422 au

**Times** (UTC; PyStarLight / SORA mid-exposure; ± 1 sigma, report Acc as submitted)

| source | event | D | ± | R | ± | duration |
|---|---|---|---|---|---|---|
| report pos | D/R | 18:56:17.903 | 0.735 | 18:56:29.905 | 0.735 | 12.002 |
| PSL step fit | 0 | 18:56:17.654 | 0.577 | 18:56:30.304 | 0.742 | 12.651 |
| PSL diffraction | 0 | 18:56:17.643 | 0.332 | 18:56:30.283 | 0.336 | 12.640 |
| SORA | 0 | 18:56:17.943 | 0.445 | 18:56:30.022 | 0.408 | 12.080 |

**SNR of the sections** (B baseline, A bottom; per frame)

| event | curve | SNR B | SNR A | drop % | DNR | n B / n A |
|---|---|---|---|---|---|---|
| 0 | PSL raw | 28.0 | 47.6 | 11.3 | 3.16 | 44 / 10 |
| 0 | PSL / ensemble unsmoothed | 33.6 | 32.7 | 10.7 | 3.60 | 44 / 10 |
| 0 | PSL / ensemble smoothed 31 (viewer) | 29.0 | 46.6 | 10.7 | 3.09 | 44 / 10 |
| 0 | PyMovie raw | 27.9 | 44.3 | 11.3 | 3.16 | 44 / 10 |
| 0 | PyMovie / ref01 smoothed 18 (PyOTE) | 30.5 | 45.6 | 10.9 | 3.31 | 44 / 10 |
| PyOTE (20260919_(476)_Hedwig_pyMovie.pyote_log.txt) | ref signal-ref01, smoothing 18 | 32.2 | 48.7 | 10.2 | 3.29 | |

## 20260925_(199)_Byblis

exposure 0.006 s, rows 20026, refs 2, photometry aperture, step-fit noise 0.106487, distance 2.47761608706514 au

**Times** (UTC; PyStarLight / SORA mid-exposure; ± 1 sigma, report Acc as submitted)

| source | event | D | ± | R | ± | duration |
|---|---|---|---|---|---|---|
| PSL step fit | 0 | 18:22:43.856 | 0.002 | 18:22:46.682 | 0.002 | 2.826 |
| PSL diffraction | 0 | 18:22:43.850 | 0.001 | 18:22:46.688 | 0.001 | 2.838 |
| SORA | 0 | 18:22:43.854 | 0.012 | 18:22:46.687 | 0.002 | 2.834 |

**SNR of the sections** (B baseline, A bottom; per frame)

| event | curve | SNR B | SNR A | drop % | DNR | n B / n A |
|---|---|---|---|---|---|---|
| 0 | PSL raw | 3.1 | 0.4 | 99.5 | 3.09 | 1882 / 470 |
| 0 | PSL / ensemble unsmoothed | 2.5 | 0.4 | 99.5 | 2.45 | 1882 / 470 |
| 0 | PSL / ensemble smoothed 31 (viewer) | 2.8 | 0.4 | 99.5 | 2.79 | 1882 / 470 |

## Experiment: the target's own photometry (2026-12-01, `[analysis] target_photometry = "auto"`)

Same 8 events, same apertures, `--batch` with the option on (scratch config: step_min_drop_mag 0.05,
diffraction on, no stack / movie). Target noise = 1.4826 MAD of frame differences / sqrt 2 over the
75th percentile.

| event | target noise: run -> chosen | chosen | aperture corr. | baseline SNR raw: before / now (PyMovie) | D / R change (ms) |
|---|---|---|---|---|---|
| 2002 LF35 | 18.1 % -> 15.5 % | circle 0.8 FWHM | 0.69 | 2.7 / 3.3 (3.3) | +17 / +19 (both now within 13 ms of the report) |
| 2010 OW41 | 15.6 % -> 12.5 % | optimal | 0.95 | 5.3 / 6.0 (6.1) | +2 / +3, errors 16/11 -> 9/6 ms |
| 1997 YR1 | 17.7 % -> 13.8 % | circle 0.8 FWHM | 0.76 | 5.1 / 5.7 (5.4) | **step fit: no event** (below) |
| Menoetius | 9.2 % -> 8.4 % | circle 1.0 FWHM | 0.85 | 7.0 / 7.5 (6.7) | -5 / 0 |
| Fringilla | 6.4 % -> 6.3 % | circle 1.2 FWHM | 0.93 | 12.4 / 12.3 | 0 / -7 |
| Dommanget | 11.5 % -> 11.1 % | circle 1.0 FWHM | 0.83 | 7.5 / 7.0 | +1 / 0 |
| Hedwig (1 s) | 3.3 % -> 3.1 % | circle 1.5 FWHM | 1.02 | 28.0 / 27.3 | 0 / -150 (inside 0.5 s) |
| Byblis (6 ms) | 6.1 % kept | the run's | 1 | 3.1 / 3.1 | 0 / 0 |

- The gap to PyMovie on faint short-exposure targets is closed (LF35, OW41, YR1), bright / long
  exposures unchanged. Candidate noise curves are shallow around 0.8-1.2 FWHM; optimal extraction wins
  only on OW41 and is close elsewhere: it is not broken, the references' choice just never looks at
  the target.
- **YR1 regression, a step-fit item, not photometry:** the quieter curve makes row 371 deeper
  (-0.08 instead of 0.06): that frame is the one-frame "YR1 B" d/r Carsten reported (19:41:50.858).
  The change-point search then takes one wide box (rows 370-382) over it and the main event; its
  levels' scatter is large, the significance falls just below 5 and the pruning drops both edges.
  To fix: refine a box's edges (or split off a short neighbouring dip) before the significance cut.
- Keep the option experimental until that is fixed and more recordings (own ASTRID data) are checked.
