# TESS pixels from MAST: occultations by asteroids (experiments)

Status 2026-12-24: playing. The tools work, but they are not announced (no CHANGELOG entry, no manual
chapter). Code: `src/pystarlight/tesscut.py`, `tesscut_gui.py`, `tessocc.py`, `tessprf.py`. Tests:
`tests/test_tesscut.py` and `tests/test_tessocc.py` (offline; the tessocc test is a simulated
occultation).

```bash
pystarlight tesscut "TIC 269561393" --list                                       # what TESS has there
pystarlight tesscut --asteroid "(488) Kreusa" --event 2023-11-30T18:22 --hours 10 # fetch + frames
pystarlight tesscut --gui                                                        # window (Look up, Fetch, Fit model)
pystarlight tessocc mast_data/488_Kreusa_s0072_ffi --diameter-km 168             # pixel model, centre time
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

## Open / ideas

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
