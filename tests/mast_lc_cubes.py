# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "lightkurve",
#     "matplotlib",
#     "astroquery",
# ]
# ///
"""TESS image series from MAST as a test movie: a folder of FITS frames PyStarLight opens.

    uv run tests/mast_lc_cubes.py                         # WASP-18, TESScut 41x41 px, last sector
    uv run tests/mast_lc_cubes.py WASP-121 --days 1.5     # another star, a longer stretch
    uv run tests/mast_lc_cubes.py WASP-18 --tpf           # the SPOC 2-minute target pixel file
    pystarlight transit mast_data/WASP-18_s0069_frames    # then: t on the star, r on others, Run

Not a pytest test (needs the network and lightkurve).

Source: by default a TESScut cut-out of the full-frame images (200 s, 10 or 30 min cadence by
sector): it holds neighbouring stars to normalise with. --tpf takes the SPOC target pixel file
instead (2 min, but only ~11 x 11 px around the target: no reference stars, so only for a look).

Reference stars (TESScut): the TESS Input Catalog around the target is searched first and the
candidates listed: TESS magnitude from 1.5 brighter (not brighter than Tmag 6.8: saturated) to 2
fainter than the target, at least 4 px from it, no other star less than 3 mag fainter within 2 px
(blended). The --refs best (closest in magnitude, then nearest) that fit into --max-size set the
cut-out's centre and size (--size: a fixed size around the target instead). After the frames,
<folder>.apertures.json is written next to the folder: the target and the references placed from
the cut-out's WCS, with roles and their TIC / Gaia identification, so pystarlight transit opens
with them and Run is all that is left.

Each kept cadence becomes one FITS file frame_NNNNN.fits:
  * pixels: calibrated flux + background (TESS's pipeline removes the background; a camera sees
    it), times the exposure, in electrons; then one scale and offset for the whole series so the
    brightest pixel sits at ~40000 and nothing is below 0, as uint16 (PSLSCALE, PSLOFFS say how:
    electrons = (value - PSLOFFS) / PSLSCALE). Photometry is linear, so ratios are unchanged;
  * each TESS pixel repeated --zoom x --zoom times (21"/px is small for the viewer's 51 px boxes):
    every output pixel holds its TESS pixel's value, so sums are zoom^2 x the TESS flux (ratios and
    depths are unchanged);
  * DATE-OBS: start of the exposure in UTC at the spacecraft (TIME - TIMECORR is the spacecraft
    clock in TDB, minus half a cadence), EXPTIME, OBJECT, TELESCOP;
  * cadences flagged by the pipeline or without data are left out.
The transit tool converts its UTC times to BJD_TDB at the geocentre (TESS is up to ~1.3 light
seconds away: fine for a test).
"""

import argparse
from pathlib import Path

import lightkurve as lk
import matplotlib.pyplot as plt
import numpy as np
from astropy.io import fits
from astropy.time import Time

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("target", nargs="?", default="WASP-18")
ap.add_argument("--sector-index", type=int, default=-1, help="which search result (default: the last)")
ap.add_argument("--tpf", action="store_true", help="SPOC 2-minute target pixel file instead of TESScut")
ap.add_argument("--size", type=int, help="fixed TESScut cut-out size (TESS px) around the target")
ap.add_argument("--refs", type=int, default=2, help="reference stars to fit into the cut-out")
ap.add_argument("--max-size", type=int, default=81, help="largest cut-out (TESS px) for --refs")
ap.add_argument("--zoom", type=int, default=3, help="output pixels per TESS pixel (each axis)")
ap.add_argument("--start", type=float,
                help="first time (BTJD); default: the stretch of --days with the least background")
ap.add_argument("--days", type=float, default=2.0, help="length of the series in days")
ap.add_argument("--show", action="store_true", help="show the first frame and the raw light curve")
a = ap.parse_args()

PIXEL = 21.0                     # TESS arcsec per pixel
BOX = 51                         # PyStarLight's aperture box (output px): references keep it inside


def tic_around(name, radius_px):
    """The TIC around a star: (target row, table with offsets in TESS px and a blend flag)."""
    import astropy.units as u
    from astroquery.mast import Catalogs
    t = Catalogs.query_object(name, radius=radius_px * PIXEL * u.arcsec, catalog="TIC")
    t = t[np.isfinite(np.asarray(t["Tmag"], float))]
    t.sort("dstArcSec")
    tgt = t[0]
    cosd = np.cos(np.radians(float(tgt["dec"])))
    t["dx"] = (np.asarray(t["ra"], float) - float(tgt["ra"])) * cosd * 3600 / PIXEL
    t["dy"] = (np.asarray(t["dec"], float) - float(tgt["dec"])) * 3600 / PIXEL
    t["sep"] = np.hypot(t["dx"], t["dy"])
    tm = np.asarray(t["Tmag"], float)
    d = np.hypot(t["dx"][:, None] - t["dx"][None, :], t["dy"][:, None] - t["dy"][None, :])
    t["blend"] = ((d > 0) & (d < 2.0) & (tm[None, :] < tm[:, None] + 3)).sum(axis=1)
    return tgt, t


def candidates(tgt, t):
    """Reference candidates, best first: magnitude close to the target's, then near it."""
    tt = float(tgt["Tmag"])
    ok = ((t["sep"] >= 4) & (t["blend"] == 0) & (t["Tmag"] >= max(6.8, tt - 1.5))
          & (t["Tmag"] <= tt + 2.0) & (t["ID"] != tgt["ID"]))
    c = t[ok]
    c["score"] = np.abs(np.asarray(c["Tmag"], float) - tt) + np.asarray(c["sep"], float) / 40
    c.sort("score")
    return c


def cutout_for(stars, margin):
    """(centre offset dx, dy in TESS px, odd size) covering the stars plus margin, at any rotation."""
    xs, ys = [s[0] for s in stars], [s[1] for s in stars]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    r = max(np.hypot(x - cx, y - cy) for x, y in zip(xs, ys))
    return cx, cy, int(2 * (r + margin)) | 1


refs = []
centre = a.target
if not a.tpf:
    margin = BOX / a.zoom / 2 + 2
    tgt, tic = tic_around(a.target, a.max_size)
    cand = candidates(tgt, tic)
    print(f"target TIC {tgt['ID']}  Tmag {float(tgt['Tmag']):.2f}; reference candidates (TESS px):")
    print(f"{'sep':>6} {'Tmag':>6} {'dRA':>6} {'dDec':>6}  TIC")
    for c in cand[:15]:
        print(f"{c['sep']:6.1f} {c['Tmag']:6.2f} {c['dx']:6.1f} {c['dy']:6.1f}  {c['ID']}")
    if a.size:
        size, cdx, cdy = a.size | 1, 0.0, 0.0
        refs = [c for c in cand if c["sep"] + margin <= size / 2]
    else:
        stars = [(0.0, 0.0)]
        for c in cand:
            if len(refs) >= a.refs:
                break
            cdx, cdy, size = cutout_for(stars + [(float(c["dx"]), float(c["dy"]))], margin)
            if size <= a.max_size:
                stars.append((float(c["dx"]), float(c["dy"])))
                refs.append(c)
        cdx, cdy, size = cutout_for(stars, margin)
        size = max(size, 31)
    if not refs:
        print("WARNING no reference star fits: the transit window needs at least one (--max-size?)")
    from astropy.coordinates import SkyCoord
    dec = float(tgt["dec"]) + cdy * PIXEL / 3600
    ra = float(tgt["ra"]) + cdx * PIXEL / 3600 / np.cos(np.radians(float(tgt["dec"])))
    centre = SkyCoord(ra, dec, unit="deg")
    print(f"cut-out {size} x {size} px centred {cdx:+.1f}, {cdy:+.1f} px from the target; references: "
          + (", ".join(f"TIC {c['ID']} (Tmag {float(c['Tmag']):.2f})" for c in refs) or "none"))

if a.tpf:
    # Search MAST for TESS Target Pixel Files (2D image time series)
    search_result = lk.search_targetpixelfile(a.target, mission="TESS", exptime=120)
else:
    search_result = lk.search_tesscut(centre)
print(search_result)
if not len(search_result):
    raise SystemExit(f"nothing on MAST for {a.target}")
row = search_result[a.sector_index]
tpf = (row.download(download_dir="./mast_data") if a.tpf
       else row.download(cutout_size=size, download_dir="./mast_data"))

# Inspect the 3D cube shape: (number_of_frames, height_px, width_px)
print(f"Data cube shape (frames, y, x): {tpf.flux.shape}")

hdu = tpf.hdu[1]
data = hdu.data
cadence = float(hdu.header.get("TIMEDEL") or np.median(np.diff(tpf.time.value)))      # days
exptime_s = float(hdu.header.get("EXPOSURE") or cadence) * 86400 if "EXPOSURE" in hdu.header \
    else cadence * 86400
btjd = np.asarray(data["TIME"], dtype=float)
timecorr = np.asarray(data["TIMECORR"], dtype=float) if "TIMECORR" in data.names else np.zeros_like(btjd)
quality = np.asarray(data["QUALITY"]) if "QUALITY" in data.names else np.zeros(btjd.size, int)
flux = np.asarray(data["FLUX"], dtype=float)
bkg = np.asarray(data["FLUX_BKG"], dtype=float) if "FLUX_BKG" in data.names else 0.0
cube = (flux + np.nan_to_num(bkg)) * cadence * 86400                                    # e- per cadence

good = np.isfinite(btjd) & (quality == 0) & np.array([np.isfinite(f).any() for f in cube])
if a.start is not None:
    start = a.start
else:
    # the stretch of --days with the least background (TESS's scattered light near perigee swamps
    # the stars), at least 80 % covered by good cadences
    level = (np.array([np.nanmedian(b) for b in bkg]) if np.ndim(bkg) == 3
             else np.array([np.nanmedian(f) for f in cube]))
    need = 0.8 * a.days / cadence
    best = None
    for t0 in btjd[good][:: max(1, int(0.1 / cadence))]:          # candidate starts every ~0.1 d
        m = good & (btjd >= t0) & (btjd < t0 + a.days)
        if m.sum() >= need:
            med = float(np.nanmedian(level[m]))
            if best is None or med < best[0]:
                best = (med, float(t0))
    start = best[1] if best else float(btjd[good].min())
good &= (btjd >= start) & (btjd < start + a.days)
idx = np.flatnonzero(good)
if not idx.size:
    raise SystemExit("no good cadences in that time span")

# one scale for the whole series: the median frame's brightest pixel at ~40000, the darkest above 0
sel = cube[idx]
lo, hi = np.nanpercentile(sel, 0.01), np.nanmax(np.nanmedian(sel, axis=0))
scale = 40000.0 / (hi - lo) if hi > lo else 1.0
offset = 100.0 - lo * scale

sector = tpf.meta.get("SECTOR")
kind = "tpf" if a.tpf else "ffi"
folder = Path("./mast_data") / f"{a.target.replace(' ', '_')}_s{int(sector):04d}_{kind}_frames"
folder.mkdir(parents=True, exist_ok=True)
for old in folder.glob("frame_*.fits"):
    old.unlink()

# spacecraft clock (TDB) -> UTC; DATE-OBS = start of the exposure
mid_utc = Time(btjd[idx] - timecorr[idx] + 2457000.0, format="jd", scale="tdb").utc
start_utc = mid_utc - cadence / 2
for k, (i, t0) in enumerate(zip(idx, start_utc)):
    img = np.nan_to_num(cube[i], nan=float(np.nanmedian(cube[i])))
    img = np.clip(np.round(img * scale + offset), 0, 65535)                 # scaled on the TESS pixels,
    out = np.kron(img, np.ones((a.zoom, a.zoom))).astype(np.uint16)         # then each one repeated
    h = fits.Header()
    h["DATE-OBS"] = (t0.isot, "UTC, start of exposure (spacecraft)")
    h["EXPTIME"] = (cadence * 86400, "s, cadence (TESS integrates ~80 % of it)")
    h["OBJECT"] = a.target
    h["TELESCOP"] = "TESS"
    h["SECTOR"] = sector
    h["BTJD"] = (float(btjd[i]), "mid-exposure, BJD_TDB - 2457000 (barycentric)")
    h["CADENCEN"] = int(data["CADENCENO"][i]) if "CADENCENO" in data.names else int(i)
    h["PSLSCALE"] = (scale, "value = e- per TESS pixel x this + PSLOFFS")
    h["PSLOFFS"] = (offset, "pedestal added")
    h["PSLZOOM"] = (a.zoom, "output pixels per TESS pixel (each axis)")
    h["ORIGIN"] = "tests/mast_lc_cubes.py (TESS via MAST, lightkurve)"
    fits.PrimaryHDU(out, h).writeto(folder / f"frame_{k + 1:05d}.fits", overwrite=True)
print(f"wrote {idx.size} frames to {folder} ({out.shape[1]} x {out.shape[0]} px, "
      f"{cadence * 1440:.1f} min cadence, BTJD {btjd[idx[0]]:.3f} - {btjd[idx[-1]]:.3f})")

# <folder>.apertures.json: target and references from the cut-out's WCS (pystarlight opens with them)
if not a.tpf:
    import json
    h_out, w_out = out.shape

    def aperture(name, role, color, star):
        """One aperture entry with its TIC identification, or None when it is off the frames."""
        x, y = tpf.wcs.world_to_pixel_values(float(star["ra"]), float(star["dec"]))
        xo, yo = (float(x) + 0.5) * a.zoom - 0.5, (float(y) + 0.5) * a.zoom - 0.5
        c = BOX // 2
        x0, y0 = int(round(xo)) - c, int(round(yo)) - c
        if x0 < 0 or y0 < 0 or x0 + BOX > w_out or y0 + BOX > h_out:
            print(f"{name} (TIC {star['ID']}) is too near the edge: left out")
            return None
        gaia = star["GAIA"]
        ids = {"TIC": f"TIC {star['ID']}", **({"Gaia DR2": f"Gaia DR2 {gaia}"} if gaia else {})}
        num = lambda v: float(v) if v is not None and np.isfinite(float(v)) else None  # noqa: E731
        return {"name": name, "x0": x0, "y0": y0, "size": BOX, "color": color, "thresh": 99999,
                "default_mask_radius": 3.2, "role": role,
                "ra": round(float(star["ra"]), 6), "dec": round(float(star["dec"]), 6),
                "star": {"x": xo, "y": yo, "flux": 0.0, "fwhm": 0.0, "saturated": False,
                         "ra": float(star["ra"]), "dec": float(star["dec"]), "name": f"TIC {star['ID']}",
                         "ids": ids, "vmag": num(star["Vmag"]), "source": "TIC (MAST)",
                         "sep_arcsec": 0.0, "gmag": num(star["GAIAmag"])}}
    aps = [aperture("target", "target", "red", tgt)]
    aps += [aperture(f"ref{k + 1}", "reference", "green", c) for k, c in enumerate(refs)]
    aps = [x for x in aps if x is not None]
    ap_file = folder.with_suffix(".apertures.json")
    ap_file.write_text(json.dumps(aps, indent=1))
    print(f"wrote {ap_file}: " + ", ".join(f"{x['name']} TIC {x['star']['name'][4:]}" for x in aps))

if a.show:
    # Plot a single frame with the default pipeline aperture mask
    tpf.plot(frame=int(idx[0]), aperture_mask=tpf.pipeline_mask if a.tpf else "threshold")
    # Extract a raw aperture light curve from the pixel frames
    lc = tpf.to_lightcurve(aperture_mask=tpf.pipeline_mask if a.tpf else "threshold")
    lc.plot()
    plt.show()
