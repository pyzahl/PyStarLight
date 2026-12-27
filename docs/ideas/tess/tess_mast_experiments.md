# TESS pixels from MAST: occultations by asteroids (experiments)

Status 2026-12-26: playing. The tools work, but they are not announced (no CHANGELOG entry, no manual
chapter). Code: `src/pystarlight/tesscut.py`, `tesscut_gui.py`, `tessocc.py`, `tessprf.py`. Tests:
`tests/test_tesscut.py` and `tests/test_tessocc.py` (offline; the tessocc test is a simulated
occultation).

```bash
pystarlight tesscut "TIC 269561393" --list                                       # what TESS has there
pystarlight tesscut --asteroid "(488) Kreusa" --event 2023-11-30T18:22 --hours 10 # fetch + frames
pystarlight tesscut --gui                                                        # window (Look up, Fetch, Fit model)
pystarlight tessocc mast_data/s72/488_Kreusa_s0072_ffi.tesscut.json --diameter-km 168             # pixel model, centre time
```

Prompted by a correspondent's (488) Kreusa finding (skydex.org/tess-occ-488-kreusa-20231130, posted
2026-12-22; their script reproduce_kreusa_occ.py is MIT, in github macrogrants/skydex).

## TESS facts that matter here

- 21"/px, 10.5 cm aperture per camera. The PSF holds ~50 % of a star's light in 1 px and ~90 % in 2 x 2 px.
  It is undersampled: a pixel image of a star cannot be moved by a fraction of a pixel.
- FFI cadence by sector: 30 min (1-26), 10 min (27-55), 200 s (56 on). Target pixel files: 2 min, and
  20 s (`_fast`), only for stars on the target lists (~11 x 11 px).
- A 200 s FFI sums 100 x 2 s frames (FRAMETIM 2.0, INT_TIME 1.98). CRMITEN: in each block of CRBLKSZ = 10
  frames, the highest and lowest value of each pixel are dropped. DEADC 0.792 = 0.99 x 8/10.
  - A dip of a few seconds inside one block mostly goes with the lowest value.
  - A 15 s event in a block keeps (n_dark - 1) of 8 frames.
- Times: TIME - TIMECORR = spacecraft clock in TDB; then to UTC. TESS is up to ~375,000 km from the Earth.

## MAST access (stdlib only, no key)

- **TESScut:** `https://mast.stsci.edu/tesscut/api/v0.1/astrocut?ra=&dec=&y=&x=&units=px&sector=&product=SPOC|TICA`.
  It answers 303 to a staged zip on S3, which holds one FITS cube.
  `.../sector?ra=&dec=&radius=0m` lists sectors, camera and CCD (no dates).
- **CAOM:** `POST https://mast.stsci.edu/api/v0/invoke` with `Mast.Caom.Filtered.Position` and
  obs_collection TESS.
  - FFIs are listed as `target_name` 'TESS FFI', `obs_id` tess-sNNNN-cam-ccd, with t_min / t_max (MJD).
  - Target pixel files are `dataproduct_type` timeseries: obs_id ending `-s` (2 min) or `-a_fast`
    (20 s). Skip the multi-sector `-s0001-s0096-` products.
  - File name: `<obs_id>_tp.fits` or `<obs_id>-tp.fits`, downloaded from
    `https://mast.stsci.edu/api/v0.1/Download/file?uri=mast:TESS/product/<file>`.
  - `Mast.Caom.Products` can time out on multi-sector obsids: not needed.
- **TIC:** `Mast.Catalogs.Tic.Cone` (ra, dec, radius in degrees) and `Mast.Catalogs.Filtered.Tic`
  (by ID). Positions J2000 plus pmRA / pmDEC in mas/yr. Gaia TAP (GAVO and ESA) were both down on
  2026-12-23: the TIC is the first choice for TESS anyway.
- **PRF models:** `https://archive.stsci.edu/missions/tess/models/prf_fitsfiles/start_s0004/camC_ccdD/`
  (sectors 1-3: start_s0001).
  - A 5 x 5 grid per CCD (rows / cols 1, 513, 1025, 1536, 2048; cols 45 ... 2092).
  - Each image is 117 x 117 = 13 x 13 px x 9 samples per px. The PRF already includes the pixel's own
    response.
  - Bilinear interpolation between grid points (1-5 % accurate). PRF column = FFI column - 44.
- **CCD position of a cut-out:** the binary table header `1CRV<n>P` / `2CRV<n>P` of the FLUX column
  (FFI column / row of pixel 0, 0).
- **JPL Horizons with TESS as the observer:** location `500@-95`. For Kreusa the geocentric position is
  ~10 TESS px off. Quantities 1, 9, 20 (astrometric RA/Dec, V, delta). Epochs as JD UTC (they come
  back as such).

## tesscut

- Writes `<out>/<name>_s<sector>_<source>/frame_NNNNN.fits`, as `tests/mast_lc_cubes.py` does:
  - flux + background x cadence (e-), uint16 with PSLSCALE / PSLOFFS, each TESS pixel repeated x zoom;
  - DATE-OBS = cadence start in UTC at the spacecraft;
  - the cube's CRM and timing keys copied into each frame;
  - flagged cadences left out.
- Also writes `<folder>.apertures.json` (the target) and `<folder>.tesscut.json` (request, sector,
  timing, the asteroid track with x / y per frame, the Horizons points with delta). Cubes are cached in
  `<out>/cubes/`.
- With only an asteroid and an event time, the target is the TIC star nearest the track seen from TESS
  (`star_on_track`). Its closest approach is the "event as TESS sees it".

## tessocc: the model

```
F_k(p) = B_k + S (1 - f_k) T(p) + A(t_k) <PRF(p - x_a(t))>_k        (7 x 7 px stamp)
```

- **T:** the star's own image, the median of the quiet cadences (asteroid > 4 px away) minus
  background, at unit flux. Exact for a star that does not move, neighbours included.
- **PRF:** MAST's PRF at the star's CCD position. The analytic Gaussian core + halo is the fallback
  (`--prf gauss`).
- **<>_k:** the PRF averaged over 5 asteroid positions in the cadence (~0.07 px per 200 s).
- **x_a(t):** the Horizons track from TESS through the cut-out's WCS, plus an offset along and across
  the track and an along-track rate correction. These are fitted only on the cadences < 2.5 px from
  the star.
- **A(t):** a cubic spline with a knot every hour. **B_k:** a level per cadence. **f_k:** free in the
  5 cadences around the closest approach.
- **Fit:** the 3 position parameters are nonlinear (least squares); the rest are linear for each trial
  (variable projection). Weights from photon + read noise; errors scaled by chi^2/dof and replaced by
  a block jackknife when that is larger.

**Centre time:**
- Astrometric conjunction: when the asteroid passes the star's CATALOGUE position through the same WCS.
- Combined with the dip cadence: the Gaussian cut to the cadence. A split dip gives
  t = boundary + (f2 - f1) T / 2, weighted in.
- More than 3 sigma apart: the dip cadence alone, flagged.

**Error floors:**
- The spread when the "near" radius is 1.5 or 4 px.
- The miss floor: a significant dip proves the occultation, so the true miss (seen from TESS) is below
  the asteroid's angular radius. Whatever the fitted miss exceeds that by is systematic error, taken
  for the along-track direction too.

**Depth:**
- `crm_missing(ev_start, ev_end, cadence_start)` simulates the 2 s frames with min / max dropped
  (noise-free).
- `depth_range` gives the range of depth over the event's phase in the cadence. The chord follows by
  inverting the mean depth, with the shadow speed from Horizons' delta x the track rate.

## What was tried, in order (Kreusa)

| step | chi2/dof | result |
|---|---|---|
| Gaussian core + halo PSF for both star and asteroid | 2352 | core 0.44 px + 60 % halo (nonsense); dip 8.6 +- 7.4 %; conjunction 18:28 |
| TESS PRF for the asteroid, the star's own image as the star | 10.8 | dip 6.09 +- 0.44 % clean; conjunction 18:30 +- 150 s: the star's PRF centroid is off |
| near the star, the asteroid = the star's image + PRF difference (blend) | 50 | false ~4 % dips in all 5 free cadences. The star is red (G - T = 1.42) and TESS's PSF depends on colour; also a total-flux mismatch. Dropped |
| asteroid offsets from the near cadences only (< 2.5 px) | 3.6 | dip 6.10 +- 0.26 %; conjunction 18:30:27 against the star's PRF centroid: 5 min after the dip |
| star centroid fitted with 16 TIC neighbours | 3.6 | star moved 0.05 px; conjunction 18:28:41 +- 31 s: still 7 sigma outside the dip cadence |
| conjunction against the CATALOGUE position | 3.6 | 18:23:56, inside the dip cadence. The star's own PRF centroid is 0.04 / 0.10 px off the catalogue: PRF phase error + colour + neighbours (0.1 px = ~4.5 min at 1.34 px/h) |
| miss floor (fitted miss 0.60" vs radius 0.057") | 3.6 | +-70 s, which dominates; best 18:23:41 -55 / +54 s |

Lessons:
- For a bright star (Tmag 10.7, ~0.1 % noise per pixel), every PSF model is wrong at the few-% level.
- Use the star's own image for the star. Use the PRF only for what moves.
- Measure relative positions where both objects share the PRF phase range and the WCS.

## Kreusa result (S072, cam 1 CCD 3, 200 s FFI, ±10 h, 267 cadences)

- Star TIC 269561393 = Gaia DR2/DR3 3424757959203232512 (Tmag 10.72, G 12.14), found from the track alone.
- Asteroid / star in the TESS band 0.50; the correspondent quotes 0.59 (a different definition?).
  It moves 1.34 px/h, at 2.05 AU from TESS, shadow speed 11.6 km/s (the page: 11.54).
- Dip: 6.11 +- 0.26 % (24 sigma), only in the cadence 18:21:46-18:25:06 UTC; the 4 neighbouring
  cadences are flat. The page: -7.16 % (their 2-D fit), at 18:22:11 (which point of the cadence?).
- A 3 x 3 sum against a running median gives only -3.7 %: the window's quick look, not a measurement.
- Conjunction 18:23:56 +- 70 s. Best centre time 18:23:41 UTC -55 / +54 s (68 %), times UTC at TESS.
- Expected depth for 168 km (14.5 s) with CRM: 3.3-7.8 %. Chord from the measured depth ~151 km
  (NEOWISE diameter 168 +- 2 km).
- The data ends 85 min after the event (a gap in the sector).
- The 6.11 % is diluted by the neighbours: on the star alone 7.4 % (next section).

## Kreusa: what the model misses (2026-12-25)

Why the fit stays at chi2/dof 3.6 and why its depth (6.1 %) is below skydex's 7.16 %. Scripts:
`scripts/explore.py`, `diag.py`, `dipstar.py`, `blur.py`, `orient.py`, `astscale.py`, `jitter.py`
(run on the ±10.5 h fetch; numbers in `results/kreusa_variants.json`).

- **Neighbour dilution (the depth):** the 7×7 stamp holds 16 TIC neighbours; 4 bright ones have
  0.28 / 0.22 / 0.23 / 0.36 of the star's flux, so the star is only 64.5 % of the stamp's light.
  The dip multiplies the whole template (`c[k] = -star_img`), neighbours included, and so comes out
  too shallow. Dip on the star alone: 6.11 → 7.45 % (star PRF) or 7.43 % (template minus the
  neighbours' PRF models), chi2/dof 3.65 → 3.46.
- **Stamp size** (star-only dip): 5×5 chi2/dof 4.66, 7.38 ± 0.34 %; 7×7 3.46, 7.43 ± 0.27 %;
  9×9 2.74, 7.32 ± 0.24 %; 11×11 2.31, 7.42 ± 0.22 %. The depth is stable; 9×9 is a good default.
- **The PRF is too wide for the star:** a PRF fit to the quiet star gives chi2/dof 25,364;
  residual +0.6 % of the star in the central column, −0.3 to −0.5 % beside it. Scaling the PRF
  by 0.957 / 0.980 gives 19,448. Flips / transpose, other grid points: no better. A 0.15 px blur
  (jitter) makes the joint fit worse (3.65 → 7.44).
- **...but right for the asteroid:** joint chi2/dof with the asteroid's PRF scaled 0.96 / 0.98:
  6.52; 1.00: 3.46; 1.03: 5.54; 1.06: 12.0; 1.10: 27. A colour effect (the star is red,
  G − T 1.42; the asteroid solar). 3 % of width moves the conjunction by ~6 s.
- **No gain from:** jitter terms per cadence (dip 7.38 %), CRM noise (dark frames 6-60 sigma),
  Fresnel scale (0.35 km at 2.05 AU), star size, the 10.5 cm aperture.
- **Expected depth at the event's phase:** the centre lies 130 s into the cadence, inside one CRM
  block: 14.5 s → 7.82 %, 14 s → 7.50 %, 13 s → 6.87 %. The measured 7.45 % means a ~13.9 s ≈ 162 km
  chord (range ~162-180 km over ±54 s of centre time; NEOWISE 168 ± 2 km). The current chord
  inversion uses the mean over all phases (179 km).
- **Timing:** PySyzygos predicts 18:22:12 (chord 14.36 s, offset 24.4 s in the cadence, miss 14.2 km,
  sigma 4.4 km); skydex 18:22:11. tessocc's conjunction 18:23:56 is +104.5 s off: an astrometric
  bias of ~0.04 px along the track from the PRF / colour error.

## Eleven events: methods vs observed vs predicted (2026-12-26)

Eleven archive events in 200 s FFIs: Kreusa, Dracius (S72), Freda, Aidamina (S91), Thuringia,
Loreley, Libya, Takashimizuno, Evans, (13419) 1999 VJ10 (S92), Eugenia (S98). The candidates the
correspondent published (skydex.org Kreusa page; figure "Four additional asteroid occultation
candidates in TESS": Kreusa, Dracius, Eugenia, Freda, and Thuringia below their cut) are compared too.

- `figures/lightcurves.png`: per event the raw 3×3 aperture (star + asteroid + neighbours),
  tessocc's extracted star curve (asteroid and background removed, template7) with its free dips,
  and the simulated light curve of the PySyzygos prediction (its depth after the cosmic-ray
  mitigation, at the predicted cadence); grey: the cadences where tessocc lets the star dip.
- `figures/screen_residuals.png`: the rebuilt skydex screen ±60 min, prediction and numbers.
- `figures/tessocc/<number>_tessocc.png`: tessocc's own figure per event (stamp data / model /
  residual at the dip cadence, star curve, asteroid flux and distance, timing).

![light curves: data, extraction, simulation](figures/lightcurves.png)

![screen residuals around the predicted cadence](figures/screen_residuals.png)

### Methods

- **Prediction**: PySyzygos archive pick (`pysyzygos pick --instrument TESS --sector N`): time,
  offset in the FFI, chord, chance. `predicted` is the depth after TESS' cosmic-ray mitigation
  (`tessocc.crm_missing`: in every block of 10 two-second frames the lowest and highest are
  dropped) at `ffi_offset ± chord/2`, as a fraction of the star.
- **Quick look**: 3×3 aperture against a running median.
- **tessocc template7**: the current model (7×7 stamp, quiet-cadence template, MAST PRF for the
  asteroid along the Horizons track, the dip applied to the whole template).
- **empirical7 / empirical9**: the same, but the dip applied to the target star alone (template
  minus the TIC neighbours' PRF models), on a 7×7 or 9×9 stamp.
- **Screen**: skydex's footnote rebuilt: central 5×5 of the 7×7 stamp after subtracting its 20th
  percentile, projected on the static template; residual = value - cubic through cadences ±1, ±2;
  skydex's cut is A/MAD >= 4 and r >= 0.70. A single-cadence dip shows as − with + side lobes.

### PySyzygos predictions

From `pysyzygos pick --instrument TESS --sector N` (files in `results/picks/`; geometry as seen from
TESS). `star kind` 1 = Gaia non-single-star flag; a high RUWE (Aidamina 11.5, Eugenia 4.4) means the
star's position and so the path may be off. Eugenia has 2 known satellites.

| event | class | S / cam / CCD (col, row) | UTC (PySyzygos) | star Gaia DR3 | G | RUWE | star kind | m_ast | D km | km/s | miss km | sigma km | chance |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| (488) Kreusa | MBA | 72 / 1 / 3 (2058, 1130) | 2023-11-30 18:22:12 | 3424757959203232512 | 12.12 | 1.01 | 0 | 12.3 | 168 | 11.5 | 14.2 | 4.44863 | 1 |
| (4489) Dracius | TJN | 72 / 1 / 4 (617, 205) | 2023-11-13 03:01:59 | 3397952071876972160 | 12.24 | 1.01 | 0 | 16.0 | 77 | 12.5 | 16.4 | 5000 ¹ | 0.00611 |
| (45) Eugenia | MBA, 2 sat. | 98 / 1 / 3 (707, 581) | 2025-12-06 14:01:28 | 3389677289102279168 | 12.84 | 4.44 | 1 | 11.9 | 202 | 14.3 | 32.0 | 4.24373 | 1 |
| (1093) Freda | MBA | 91 / 3 / 1 (1899, 1805) | 2025-05-01 01:50:19 | 6260577809374165248 | 12.26 | 1.06 | 0 | 12.9 | 117 | 12.9 | 44.9 | 3.77848 | 1 |
| (934) Thuringia | MBA | 92 / 4 / 2 (577, 895) | 2025-05-26 20:13:51 | 2607766874976769792 | 11.74 | 0.95 | 0 | 15.1 | 54 | 20.4 | 13.8 | 5.06506 | 0.995 |
| (165) Loreley | MBA | 92 / 1 / 1 (435, 1166) | 2025-05-26 20:45:08 | 6736518494271694464 | 13.59 | - | 0 | 12.3 | 180 | 7.4 | 54.3 | 4.32221 | 1 |
| (978) Aidamina | OMB | 91 / 3 / 4 (1615, 1540) | 2025-04-24 05:41:46 | 4343851621628987136 | 12.71 | 11.52 | 1 | 14.8 | 92 | 13.5 | 27.7 | 5.28896 | 1 |
| (1268) Libya | OMB | 92 / 1 / 4 (1032, 1426) | 2025-05-24 02:48:33 | 4062371319254834944 | 14.24 | 1.21 | 0 | 15.5 | 97 | 13.3 | 39.2 | 7.44442 | 0.892 |
| (6392) Takashimizuno | OMB | 92 / 1 / 4 (1953, 1959) | 2025-05-09 05:11:23 | 4039365442802073856 | 13.58 | 0.96 | 0 | 16.4 | 25 | 8.4 | 5.6 | 4.50898 | 0.939 |
| (3032) Evans | MBA | 92 / 2 / 1 (1881, 1468) | 2025-05-07 22:14:46 | 6854150639094295808 | 14.73 | 0.95 | 0 | 16.8 | 14 | 11.0 | 0.1 | 5.2128 | 0.813 |
| (13419) 1999 VJ10 | MBA | 92 / 1 / 1 (2054, 1076) | 2025-05-08 13:13:11 | 4078403946748241152 | 14.39 | 0.99 | 0 | 20.0 | 10 | 3.7 | 1.1 | 6.3044 | 0.561 |

1. Jupiter Trojan without a PySyzygos sigma-table entry: 5000 km placeholder, chance meaningless.

In the FFI: `offset` = event centre after the cadence start, `chord` = the predicted central chord
across the path at the miss distance, `full duration` = the central (miss 0) duration, `dip comb.`
= PySyzygos' `dip_pct`: the dip of the combined star + asteroid light, chord x lost light
(1 - 10^(-0.4 drop)) / (200 s x 0.8 kept), no cosmic-ray rejection (so not comparable to the
columns after it, which are fractions of the star alone), `CRM depth` = `tessocc.crm_missing` at
offset ± chord / 2 (lowest and highest of every 10 two-second frames dropped), compared with the
measured values (negative = dip).

| event | FFI start (UTC) | offset s | chord s | full duration s | drop mag | dip comb. % | CRM depth % | screen % | tessocc template7 % |
|---|---|---|---|---|---|---|---|---|---|
| (488) Kreusa | 18:21:48.0 | 24.4 | 14.36 | 14.57 | 0.87 | 4.94 | -6.48 | -7.15 | -6.11 ± 0.26 |
| (4489) Dracius | 03:01:48.0 | 10.7 | 5.55 | 6.15 | 3.80 | 3.37 | -2.22 | -3.23 | +0.49 ± 0.48 |
| (45) Eugenia | 13:59:18.0 | 129.6 | 13.45 | 14.18 | 0.39 | 2.56 | -7.15 | -4.01 | -0.74 ± 1.19 |
| (1093) Freda | 01:49:27.0 | 51.7 | 5.81 | 9.08 | 1.13 | 2.35 | -2.38 | -1.83 | -1.87 ± 0.55 |
| (934) Thuringia | 20:12:46.0 | 64.8 | 2.26 | 2.64 | 3.43 | 1.35 | -0.20 | -0.98 | -0.62 ± 0.22 |
| (165) Loreley | 20:42:46.0 | 141.9 | 19.44 | 24.36 | 0.29 | 2.85 | -9.66 | -3.74 | -0.82 ± 0.74 |
| (978) Aidamina | 05:39:27.0 | 139.3 | 5.44 | 6.80 | 2.23 | 2.96 | -0.89 | +0.08 | +0.35 ± 0.25 |
| (1268) Libya | 02:46:06.0 | 147 | 4.25 | 7.25 | 1.53 | 2.01 | -1.41 | +0.51 | +0.11 ± 0.10 |
| (6392) Takashimizuno | 05:09:27.0 | 116.2 | 2.70 | 3.02 | 2.91 | 1.57 | -0.71 | +0.44 | fails |
| (3032) Evans | 22:12:47.0 | 119.1 | 1.25 | 1.25 | 2.24 | 0.68 | -0.00 | +0.49 | -0.06 ± 0.35 |
| (13419) 1999 VJ10 | 13:12:47.0 | 23.6 | 2.62 | 2.69 | 5.58 | 1.63 | -0.58 | - | fails |

### Results (depths in % of the star; negative = dip)

| event | pred. | chance | quick | template7 | empirical7 | empirical9 | screen (A/MAD) | skydex |
|---|---|---|---|---|---|---|---|---|
| (488) Kreusa | −6.48 | 1.00 | −3.72 | −6.11 ± 0.26 | −7.43 ± 0.27 | −7.28 ± 0.24 | −7.15 (23.8) | −7.16 (30.1) |
| (4489) Dracius | −2.22 | (0.006)¹ | −1.80 | +0.49 ± 0.48 | +0.13 ± 0.52 | −0.02 ± 0.60 | −3.23 (6.5) | −3.58 (11.5) |
| (45) Eugenia | −7.15 | 1.00 | +1.72 | −0.74 ± 1.19 | −3.27 ± 2.11 | fails² | −4.01 (7.6) | −3.72 (8.6) |
| (1093) Freda | −2.38 | 1.00 | +0.07 | −1.87 ± 0.55 | −2.20 ± 0.55 | −1.95 ± 0.45 | −1.83 (5.2) | −1.83 (4.7) |
| (934) Thuringia | −0.20 | 0.99 | −0.24 | −0.62 ± 0.22 | −0.62 ± 0.22 | −0.57 ± 0.19 | −0.98 (3.0) | −0.98 (3.5)³ |
| (165) Loreley | −9.66 | 1.00 | −0.88 | −0.82 ± 0.74 | −4.03 ± 1.21 | fails² | −3.74 (3.0) | — |
| (978) Aidamina | −0.89 | 1.00 | +0.28 | +0.35 ± 0.25 | +0.38 ± 0.27 | +0.39 ± 0.27 | +0.08 | — |
| (1268) Libya | −1.41 | 0.89 | −0.15 | +0.11 ± 0.10 | fails⁴ | fails⁴ | +0.51 | — |
| (6392) Takashimizuno | −0.71 | 0.94 | −0.02 | fails² | fails² | −1.90 ± 0.81 | +0.44 | — |
| (3032) Evans | 0.00 | 0.81 | −0.22 | −0.06 ± 0.35 | −4.0 ± 2.3⁴ | −6.0 ± 2.8⁴ | +0.49 | — |
| (13419) 1999 VJ10 | −0.58 | 0.56 | −0.15 | fails⁵ | fails⁵ | fails⁵ | NaN⁵ | — |

1. Jupiter Trojan: PySyzygos has no sigma-table entry and uses the 5000 km placeholder
   (`NEAR_SIGMA_KM`), so the chance is meaningless.
2. Covariance not positive (negative variance): no result.
3. Skydex: below its cut. The IOTA forum gave −0.76 %.
4. Star-only dip runs away (the star's fitted share is small next to the blended template).
5. 1999 VJ10 moves 0.3 px/h: never > 4 px from the star in ±10 h (no quiet template); the
   star sits at CCD column 2054, NaN pixels in the stamp.

Timing (tessocc's conjunction against the prediction): Kreusa +105 ± 70 s (skydex 18:22:11 vs
PySyzygos 18:22:12 agree; the offset is ours), Thuringia −71 s, Eugenia −179 s, Freda −374 ±
464 s, Loreley −521 s, Dracius +1210 ± 520 s. Only Kreusa's conjunction is well determined.

### tessocc extraction per event

tessocc's own figure (template7, ±10 h): top the stamp at the strongest free-dip cadence (data,
model, residual; + star, x asteroid), middle the extracted star with the free dips, bottom the
asteroid's flux / star and its distance, right the timing. (13419) 1999 VJ10 has none (no quiet
cadences).

**(488) Kreusa**: clean single-cadence dip; conjunction +105 s from the prediction.

![(488) Kreusa tessocc](figures/tessocc/488_tessocc.png)

**(4489) Dracius**: the dip (predicted cadence) is outside the free-dip cadences: absorbed by the model.

![(4489) Dracius tessocc](figures/tessocc/4489_tessocc.png)

**(45) Eugenia**: asteroid twice as bright as the star: chi2/dof 15.7, free dips biased.

![(45) Eugenia tessocc](figures/tessocc/45_tessocc.png)

**(1093) Freda**: dip 1.9 % at the predicted cadence (3.4 sigma).

![(1093) Freda tessocc](figures/tessocc/1093_tessocc.png)

**(934) Thuringia**: dip 0.6 % (2.9 sigma); skydex below its cut, forum −0.76 %.

![(934) Thuringia tessocc](figures/tessocc/934_tessocc.png)

**(165) Loreley**: asteroid brighter than the star: free dips biased.

![(165) Loreley tessocc](figures/tessocc/165_tessocc.png)

**(978) Aidamina**: no dip (expected 0.9 %); star RUWE 11.5.

![(978) Aidamina tessocc](figures/tessocc/978_tessocc.png)

**(1268) Libya**: no dip (expected 1.4 %, error 0.10 %).

![(1268) Libya tessocc](figures/tessocc/1268_tessocc.png)

**(6392) Takashimizuno**: no dip (expected 0.7 %); covariance failed.

![(6392) Takashimizuno tessocc](figures/tessocc/6392_tessocc.png)

**(3032) Evans**: no dip (1.3 s chord, nothing expected).

![(3032) Evans tessocc](figures/tessocc/3032_tessocc.png)

### What it shows

- **Our screen reproduces skydex** to the rounding for Kreusa, Freda and Thuringia. Dracius and
  Eugenia differ by 0.3-0.35 % (their PSF matched filter vs our plain projection; same cadence).
  Skydex's A/MAD is higher (their MAD from a longer, quieter stretch).
- **tessocc works** where the asteroid is fainter than the star and well away from it before and
  after: Kreusa, Freda, Thuringia agree with the screen within ~1.5 sigma. With the star-only dip
  Kreusa gives 7.4 %, a little above skydex's simulated b = 0 CRM depth (6.84 %, ceiling 7.85 %).
- **tessocc fails with bright asteroids**: Eugenia (asteroid 212 % of the star in the stamp,
  χ²/dof 15.7) and Loreley (143 %). The asteroid's PRF model error (MAST PRF too wide for the
  star, about right for the asteroid: see the Kreusa notes) leaves residuals larger than the dip.
  The screen still sees both, because the cubic through the neighbouring cadences takes up the
  asteroid's smooth passage.
- **Dracius: the dip is outside tessocc's dip window.** The dip is plain in the raw aperture and in
  tessocc's extracted star curve (0.973 at the predicted cadence, 1.005-1.010 around it), but
  tessocc lets the star dip only at the ephemeris' closest approach ±2 cadences (`DIP_CADENCES`).
  For this slow Trojan (0.73 px/h) that closest approach falls 8.5 min early: 0.1 px of star or
  track error. The five free dips sit on cadences −15 to −2 min and the real dip is forced into the
  asteroid / star model (the conjunction then moves 20 min late). The window must follow the timing
  uncertainty (position error / speed), or search all cadences with the asteroid within ~1 px.
- **Eugenia, Loreley: the dip is there, the dip values are not.** The extracted star shows a drop
  of ~2.3 % at the predicted cadence against its neighbours (0.993 vs 1.013-1.018), but the
  neighbouring free dips take up the asteroid model's error (−1.3 to −2 % each), so the dip at the
  cadence itself comes out positive. A local baseline (cadence against its neighbours, as the
  screen does) would see it; the asteroid model needs a better PRF for bright asteroids.
- **Observed vs predicted depth**: Kreusa and Freda match (−7.2 vs −6.5, −1.8 vs −2.4). Thuringia
  is deeper than predicted (−1.0 vs −0.2: a 2.3 s chord at offset 65 s should mostly survive the
  CRM; the dip is at the 3 MAD level, so this may be noise). Eugenia (−4.0 vs −7.2) and Loreley
  (−3.7 vs −9.7) are shallower than predicted: either a shorter chord / larger miss, or the
  screen's normalisation with an asteroid brighter than the star. Not settled.
- **Non-detections**: Aidamina, Libya, Takashimizuno show nothing in any method. Libya's
  template7 error (0.10 %) makes the predicted 1.4 % unlikely; the others are at the noise.
  Evans' 1.3 s chord was never detectable (predicted 0.00 % after the CRM).
- The screen's cadence-to-cadence alternation in S91/S92 (Freda, Aidamina, Takashimizuno, Evans)
  is the cubic residual's noise gain on uncorrelated noise, not a signal.

### Changes this suggests for tessocc (not made)

- Dip on the star alone (template minus neighbour models), with a guard: fall back to the template
  dip when the star's share is small or poorly fitted (Libya, Evans ran away).
- Stamp 9×9 (χ²/dof lower on Kreusa, same depth).
- Expected depth at the fitted conjunction phase plus a chord range, instead of the phase mean.
- Dip window from the timing uncertainty (star / track position error over the speed), not a fixed
  ±2 cadences: Dracius was lost by it.
- Bright asteroids: free PRF width for the asteroid, or fall back to a neighbour-cadence residual
  like the screen.
- Report a covariance failure as "no result" (negative variances above).

### Other findings on the way

- `tesscut` with a coordinate target names the folder `269.79400_-29.04990_s0092_ffi` but the
  json / apertures `269.79400_-29.tesscut.json` (`with_suffix` eats the decimals).
- Gaia TAP answered 503 for "Gaia DR3 n" targets: fetch by TIC instead.
- Pick CSV `star_ra` / `star_dec` are rounded to 0.001° (3.6"): for 1999 VJ10 that moved the
  closest approach by 11 min; use the star's catalogue position.
- The stored `mast_data/488_Kreusa_s0072_ffi.tesscut.json` covers only ±4 h (18 quiet cadences,
  χ²/dof 54); the ±10.5 h results above come from a refetch with the Horizons track split into 3
  queries (one long epoch list gave HTTP 502).

## Open / ideas

- The tessocc changes listed under "Changes this suggests" above.
- Validate on an event with a known ground-based time (and one on a 20 s target pixel file).
- The ±1 s formal error in the simulation is optimistic (a 4 s offset was found). The floors carry the
  real error; check them on more cases.
- PRF colour dependence: the PRF is for a mean colour. A colour term or an empirical PRF built from the
  asteroid's own passage (it samples all sub-pixel phases) could remove the star / asteroid mismatch.
- Pointing jitter (a common shift per cadence) is not modelled.
- CRM with noise: the min / max drop is noise-driven where the star's share in a pixel is small. The
  noise-free simulation is an approximation.
- Search mode: Horizons from TESS against the TIC over whole sectors (close approaches of numbered
  asteroids) -> candidate list, then tesscut + tessocc on each.
- `tests/mast_lc_cubes.py` could use `tesscut.write_frames` (duplicate code).

## Files in this folder

- `results/comparison.json`: per event the PySyzygos prediction, quick look, the three tessocc
  variants and the screen (the tables above).
- `results/lightcurves/<number>_<name>.csv`: per cadence the raw 3×3 aperture, tessocc's extracted
  star, its free dips, the simulated prediction and the screen residual (header lines explain).
- `results/picks/`: the PySyzygos TESS archive picks used (S72, S91, S92 window, S98).
- `results/kreusa_variants.json`, `kreusa_tessocc_10h.json`: the Kreusa model variants and fit.
- `scripts/`: the scripts as run (scratch quality, run from the repo root):
  - `compare.py OUT.json JSON=NUMBER ...`: quick look + tessocc template7 / empirical7 / empirical9;
  - `screen.py PICKS.csv ...`: the rebuilt skydex screen over `mast_data/s*/`;
  - `curves.py JSON NUMBER OUTDIR`: tessocc figure + curves of one event;
  - `fig_report.py`, `fig_curves.py`: the two summary figures (from those outputs);
  - `explore.py`, `diag.py`, `dipstar.py`, `blur.py`, `orient.py`, `astscale.py`, `jitter.py`:
    the Kreusa model checks (some expect older scratch inputs).
- Data (git-ignored, not here): `mast_data/s72|s91|s92|s98/` (tesscut folders, ±10 h, 360 frames;
  Kreusa's ±10.5 h fetch is `mast_data/s72/488_Kreusa_s0072_ffi.tesscut.json`, the older
  `mast_data/488_Kreusa_s0072_ffi.*` is ±4 h only), cubes in `mast_data/cubes/`.
