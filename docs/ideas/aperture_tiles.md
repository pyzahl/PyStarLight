# Idea: aperture tile movie, the essential original data for review and re-analysis

Status: idea, nothing built (owner, 2026-11-28: "keep the idea, coming back to this").

Context (owner): this is about future data submission and preserving as much of the original
data as possible, in a reasonably compact format: a reviewer or the observer can redo the
analysis later from original pixel values and original time stamps.

## The idea (owner)

Keep and submit a reduced copy of a recording that holds the essential original data, so that the
analysis can be reviewed or redone at any time, without keeping the whole movie:

a) the whole movie compressed to mp4 (as the light-curve preview movie already is, `tangra.write_movie`);
b) a new SER or RAVF that holds only star tiles: one tile per star (all apertures and every
   detected and labelled star, so other aperture choices stay possible later), large enough for the drift,
   at a fixed pixel position relative to the original frame's origin, packed in an n x m grid,
   plus a JSON file describing the mapping of tile pixels to original pixels.

The tile movie carries exactly the same time information as the original, in the original's
format (ADV, RAVF, SER, ...). No new file format: PyStarLight only needs an export and an import.

Why it works well: a tile movie is still an ordinary movie, so PyMovie, Tangra and PyOTE's video
tools can open it and re-measure any star without our code (each tile is a piece of the original
image). Our import only adds the mapping back to the original pixels.

## Numbers from czfringilla.adv (measured 2026-11-28, read only)

- DVTI camera (IMX430), 816 x 620 px, uint16, 799 frames, exposure 0.075 s (13.3 fps), 60 s.
- ADV file 427 MB = 534 KB per frame (raw 988 KB per frame), about 26 GB per hour.
- The 24 dB gain spreads ADC counts over 16 bit in steps of about 4-16; pixel noise is about
  100 in 16-bit units (about 6 ADC counts). Lossless floor (left-neighbour predictor entropy):
  5.35 bit/px, about 330 KB per frame. A better lossless coder alone gains only about 1.6x over ADV.
- Rounding to a step of half the noise (50) adds 1 % noise: 230 KB per frame; a step of 32
  adds 0.4 %: 269 KB per frame.
- Star drift over the whole run: about 2.5 px (x and y), max step per frame under 1 px.
  Apertures are 21 px boxes, so 32-48 px tiles are enough.
- A 48 x 48 tile compresses losslessly to about 1.5 KB per frame (6 apertures: 9 KB per frame).
- Existing preview `czfringilla.mp4` (2x2 binned, asinh, 8-bit): 16 MB = 20 KB per frame.

Estimate for Fringilla with tiles (union of the tiles, overlaps merged; median of 10 frames,
`autopick.candidates`; "compressed" = the 5.35 bit/px lossless floor, e.g. the bundle zipped or a
lossless-compressed SER/RAVF variant):

| tiles | px per frame | raw per frame | compressed | raw for the clip |
|---|---|---|---|---|
| 6 apertures, 48 px | about 14 000 (2.7 %) | 28 KB | 9 KB | 22 MB |
| 64 stars (5 sigma), 32 px | 60 760 (12 %) | 119 KB | 40 KB | 93 MB |
| 64 stars (5 sigma), 48 px | 128 000 (25 %) | 250 KB | 84 KB | 195 MB |
| 203 stars (3 sigma), 32 px | 170 779 (34 %) | 334 KB | 112 KB | 260 MB |
| 203 stars (3 sigma), 48 px | 305 476 (60 %) | 597 KB | 199 KB | 466 MB |

Original ADV: 427 MB (534 KB per frame). Plus the mp4 (16 MB) and the median stack FITS (about 1 MB).

With the selection rule (apertures + saturated + N brightest; Fringilla: no saturated star, the 6
apertures are among the brightest, so N tiles in total):

| tiles | share of frame | raw for the clip | compressed |
|---|---|---|---|
| 16 brightest, 32 px | 3.2 % | 25 MB | about 8 MB |
| 16 brightest, 48 px | 7.2 % | 56 MB | about 19 MB |
| 20 brightest, 32 px | 4.0 % | 31 MB | about 10 MB |
| 20 brightest, 48 px | 9.0 % | 69 MB | about 23 MB |

So with 20 stars at 48 px: about 69 MB raw (+ 16 MB mp4 + 1 MB stack) instead of 427 MB, about
6x without any compression, about 17x zipped.

What followed from the first table (all detections; why the rule was narrowed):
- With all detected stars the tiles are no longer a small part of the frame: tile size per star
  (small for faint stars) and merging of overlaps decide the size.
- Uncompressed RAVF / SER: about 2-5x smaller than the ADV for 5 sigma stars, none at 3 sigma with
  48 px tiles. The real saving comes with compression: zip the bundle for submission (or a
  compressed variant if a format allows it), about 3x on top.
- A detection limit (e.g. 5 sigma) plus all labelled stars is probably the sensible default;
  a 3 sigma setting for crowded / very faint fields as an option.
- 203 detections at 3 sigma also contain hot pixels and noise: they need the star-shape check
  of `autopick` (not star-shaped, PSF width), else they waste tiles.

## Format of the tile movie

What our writers can do (checked):
- `capture/ravf_writer.py`: per frame a 101-byte header with the start timestamp and exposure in
  ns, any header entries (`header_entries`, `_set`), an index at the end, crash safe.
- `capture/ser_writer.py`: one 100 ns tick per frame (SER trailer) + `<name>.ser.times`
  sidecar + `.ser.meta.json` station sidecar.
- We cannot write ADV.

Choice:
- Input RAVF: write RAVF, time stamps and all header entries copied 1:1.
- Input SER: write SER with the same ticks and the same `.ser.meta.json`.
- Input ADV / AVI / FITS folder: write RAVF (ADV's start / end stamps fit losslessly into
  start + exposure in ns). The original time fields (also ADV's own) also go verbatim into the
  JSON, so nothing depends on a conversion.
- Each tile frame keeps its original frame number (JSON, or a RAVF frame entry): dropped or
  missing frames stay visible as gaps.
- Pixel values bit for bit, original dtype (uint16 stays uint16, no scaling).

## Tiles

- **Requirement (owner, 2026-11-28): more tiles than the apertures used so far, so that other
  aperture and reference choices stay possible later.** First wish: every detected and labelled
  star; on the numbers (64 stars at 5 sigma in Fringilla) the owner narrowed it:
  **selection rule (owner): the apertures used (target, references, check stars, sky) + all
  saturated stars + the 16-20 brightest of the remaining stars.**
  - Brightness = the fitted flux of `autopick.candidates` on the median stack (never its `snr`:
    it saturates near 20-30 for bright stars).
  - Saturated = peak >= 90 % of the recording's full scale (`saturation.py`), measured on the
    max over frames, **outside the burnt-in timestamp rows** (`wcs.solve.stamp_rows`): in
    Fringilla all 131 saturated blobs (about 2400 px per frame) are the timestamp strip at
    y about 610 of 620, and no star is saturated. Saturated stars are kept although they are
    useless for photometry: they show the field, the seeing, and are what a reviewer looks at.
  - Labelled / identified stars outside this set: optional (a setting), e.g. those with a
    catalogue name in the plate solution.
  - Not star-shaped detections (hot pixels, noise, the stamp) never get a tile (autopick's checks).
  - Each tile records why it is there (aperture / saturated / bright / labelled / sky), its fitted
    flux and catalogue magnitude.
- **Burnt-in timestamp (analog / VTI recordings, AVI):** keep the timestamp strip as its own tile
  (full width, original rows), so the OCR timing can be reviewed and redone from the tile movie.
- Overlapping tiles (crowded fields) are merged into one larger rectangle, never stored twice.
- Tile size per star, not one size for all: the analysis box for the brightest (its PSF wings,
  the background ring), smaller for faint stars (a few FWHM + drift + ring).
- Tile size per star: the analysis box + the drift range over the whole recording (from the
  tracking, e.g. `xc-*` / `yc-*` of `<movie>.pystarlight.csv`) + a background margin
  (PyMovie's and our background rings must fit). One fixed origin `(x0, y0)` in the original
  frame per tile for the whole recording, as the owner proposed.
- Grid n x m with a border of 2-4 px of a constant value between tiles, so other programs'
  background rings never pick up a neighbouring tile.
- Large drift (unguided, hundreds of px): a fixed tile becomes too big. Later option: an origin
  per frame in the JSON (moving tile). For now: warn above a threshold (e.g. tile > 128 px).
- Calibration: the master dark and flat (`calibrate`) cropped to the same tiles, as two
  extra frames or a small FITS, so calibrated photometry can be redone.

## The JSON (`<movie>.tiles.json`)

- Source: the original file's name, size, SHA-256, dimensions, format, its whole header / metadata.
- Per tile: name, role, catalogue id(s) and magnitude, original origin `(x0, y0)`, origin in the
  grid, width, height. Original pixel = tile pixel - grid origin + (x0, y0).
- Apertures (as `apertures.json`), WCS of the plate solution (`.wcs.json` / `.wcs.fit`), plate
  scale, time base (where the stamps sit in the exposure, mid-exposure shift: `station.py`).
- Per frame: original frame number and the original time fields.
- Software and version that made it; tile layout version (a `format` key, e.g. `pystarlight-tiles 1`).

## Add-ons in the bundle

- The mp4 preview (`write_movie`) to look at the whole field; lossy, frame numbers through the JSON.
- One lossless full-frame median stack as FITS with WCS (about 1 MB): without it, re-solving the
  plate and choosing new references later is not possible, since the mp4 is lossy.
- `event.json`, the CSVs, figures: the analysis itself.
- Optionally a zip of everything as the submission unit.

## Import into PyStarLight

`open_movie` recognises `*.tiles.json` (or the tile movie next to it) and returns a virtual
full-size frame: the exact tiles pasted at their original positions, the rest empty (or the mp4,
upscaled and flagged as a preview only). Then the existing `apertures.json`, WCS, tracking and
analysis work unchanged. A check rejects apertures that reach outside their tile. The viewer
could also show the bare grid.

## Pieces to build (when picked up)

- `pystarlight tiles MOVIE` (export) and/or viewer button / config `[output] tiles` after Run.
- Reader in `movie.py` (virtual full frame from tiles + JSON).
- Tests on a synthetic movie (as `tests/test_viewer.py`'s `movie` fixture): round trip of pixel
  values and timestamps bit for bit, per input format.
- Never write into the owner's data folders: next to a scratch copy only.

## Points to watch

- Re-analysis is limited to the stars in the tiles; a different sky region or a star that wasn't
  picked is only in the lossy mp4.
- `STATION-DIGEST` (signature over the recording's station header) won't match the new file:
  copy it as `SOURCE-STATION-DIGEST`, mark the file as derived (source file, SHA-256, software).
- PyOTE reads CSVs, not video; whether IOTA / others accept such a bundle is open.

## Alternative: zipped numpy file (`.npz`) of the star boxes (measured 2026-11-28)

Measured on the real Fringilla data (not estimated): the 16 brightest stars of the field
(`autopick.candidates` on a median stack, fitted flux), one fixed box per star, all 799 frames,
original uint16 values, array shape (stars, frames, h, w):

| box | raw | `.npz` (`np.savez_compressed`, zip deflate) | xz (lzma preset 6) |
|---|---|---|---|
| 32 x 32 px | 25.0 MB | 14.4 MB | 10.7 MB |
| 48 x 48 px | 56.2 MB | 31.8 MB | 23.3 MB |

- Time stamps add nothing measurable: 2 x int64 per frame (start, exposure) = about 13 KB.
- Splitting the values into high / low bytes before deflate did not help (14.6 vs 14.4 MB).
- xz reaches about the noise floor estimated above (5.35 bit/px): no lossless method gets much lower.
- xz is slow: 23 s for the 32 px boxes, 54 s for 48 px (deflate a few seconds).

So 16 stars as `.npz`: about 15 MB (32 px) or 32 MB (48 px), 13-30x smaller than the 427 MB ADV;
with the mp4 preview (16 MB) about 30-50 MB.

Same content as the tile movie, different wrapper. Layout would be: `boxes` (stars, frames, h, w)
uint16 as recorded, `origin` (stars, 2) in the original frame, `frame` (original frame numbers),
`time_ns` / `exposure_ns` (or the original time fields verbatim), and the JSON of the tile movie
as a string entry (`meta`).

Comparison:
- `.npz`: about half the size of an unzipped tile movie; simplest to write and read (numpy only,
  no grid, no borders); random access per star. Only Python (our code or a few lines of numpy)
  reads it; no viewer shows it as a movie.
- Tile movie (SER / RAVF): PyMovie, Tangra and PyOTE's video tools still open it directly;
  zipped for submission it reaches about the same size as the `.npz`.
- Both could come from one export (same selection, same JSON): the tile movie for tools, the
  `.npz` as the compact archive copy. Decide when picking this up.

## Alternatives discussed before (for reference)

Lossless full frame in FFV1 (Matroska), FITS with tile compression (fpack Rice), Zarr / HDF5
with JPEG-XL or zstd + bitshuffle, a custom format; all about 1.3-1.6x over ADV losslessly
(noise-limited). The tile idea above beats them by keeping only what an analysis needs, in
formats that already exist.
