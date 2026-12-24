"""pystarlight tesscut without the network: a synthetic cube in TESScut's layout, frames, apertures,
the asteroid's track helpers and the choice of the data set."""

import json
import math

import astropy.units as u
import numpy as np
import pytest
from astropy.io import fits
from astropy.time import Time
from astropy.wcs import WCS

from pystarlight import tesscut as tc

RA, DEC = 89.8043, 23.4019


def make_cube(path, n=30, size=11, cadence_s=200.0, dip_at=None):
    """A TESScut-like cube: a star at the centre, background, one flagged cadence, a dip."""
    t0 = Time("2023-11-30T18:00:00", scale="utc")
    mid = t0 + np.arange(n) * cadence_s * u.s
    timecorr = np.full(n, 0.003)                                  # days, barycentric correction
    btjd = mid.tdb.jd - 2457000.0 + timecorr
    yy, xx = np.mgrid[:size, :size]
    star = 1000.0 * np.exp(-((xx - size // 2) ** 2 + (yy - size // 2) ** 2) / 2.0)
    flux = np.repeat(star[None], n, axis=0)
    if dip_at is not None:
        flux[dip_at] *= 0.9
    bkg = np.full_like(flux, 5.0)
    quality = np.zeros(n, np.int32)
    quality[3] = 128
    cols = [fits.Column("TIME", "D", array=btjd), fits.Column("TIMECORR", "E", array=timecorr),
            fits.Column("CADENCENO", "J", array=np.arange(n) + 1000),
            fits.Column("FLUX", f"{size * size}E", dim=f"({size},{size})", array=flux - bkg),
            fits.Column("FLUX_BKG", f"{size * size}E", dim=f"({size},{size})", array=bkg),
            fits.Column("QUALITY", "J", array=quality)]
    h1 = fits.BinTableHDU.from_columns(cols)
    h1.header.update({"TIMEDEL": cadence_s / 86400.0, "CRMITEN": True, "CRBLKSZ": 10, "DEADC": 0.792,
                      "INT_TIME": 1.98, "NUM_FRM": 100, "FRAMETIM": 2.0, "SECTOR": 72, "CAMERA": 1, "CCD": 3})
    w = WCS(naxis=2)
    w.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    w.wcs.crval = [RA, DEC]
    w.wcs.crpix = [size // 2 + 1, size // 2 + 1]
    w.wcs.cdelt = [-21.0 / 3600, 21.0 / 3600]
    h2 = fits.ImageHDU(np.ones((size, size), np.int32), header=w.to_header())
    fits.HDUList([fits.PrimaryHDU(header=fits.Header({"RA_OBJ": RA, "DEC_OBJ": DEC})), h1, h2]).writeto(path)
    return mid


def test_read_select_and_times(tmp_path):
    p = tmp_path / "cube.fits"
    mid = make_cube(p)
    cube = tc.read_cube(p)
    assert cube.source == "ffi" and cube.flux.shape == (30, 11, 11)
    assert cube.cadence_s == pytest.approx(200.0)
    # TIME - TIMECORR back to UTC: the mid-exposure times put in
    want = (mid.jd - 2440587.5) * 86400.0
    assert np.max(np.abs(cube.mid_unix - want)) < 1e-3
    assert cube.header["CRBLKSZ"] == 10 and cube.header["DEADC"] == pytest.approx(0.792)
    assert np.nanmax(cube.flux[0]) == pytest.approx(1000.0)       # background added back
    x, y = cube.pixel(RA, DEC)
    assert (x, y) == pytest.approx((5.0, 5.0), abs=1e-6)
    idx = tc.select(cube)
    assert 3 not in idx and len(idx) == 29
    assert len(tc.select(cube, keep_flagged=True)) == 30
    t = cube.mid_unix
    assert list(tc.select(cube, t[10] - 1, t[12] + 1)) == [10, 11, 12]


def test_frames_and_aperture(tmp_path):
    p = tmp_path / "cube.fits"
    make_cube(p, dip_at=12)
    cube = tc.read_cube(p)
    idx = tc.select(cube)
    folder = tc.write_frames(cube, idx, tmp_path / "frames", zoom=3, name="TIC 1",
                             target=(RA, DEC, "TIC 1"), log=lambda s: None)
    files = sorted(folder.glob("frame_*.fits"))
    assert len(files) == len(idx)
    with fits.open(files[0]) as h:
        assert h[0].data.shape == (33, 33) and h[0].data.dtype == np.uint16
        hd = h[0].header
        assert hd["DATE-OBS"] == tc.format_utc(cube.start_unix[idx[0]], 6)
        assert hd["CRBLKSZ"] == 10 and hd["PSLZOOM"] == 3
    ap = json.loads(folder.with_suffix(".apertures.json").read_text())[0]
    assert ap["role"] == "target" and ap["size"] == 33              # box shrunk to the 33 px frame
    assert (ap["star"]["x"], ap["star"]["y"]) == pytest.approx((16.0, 16.0))
    f = tc.aperture_curve(cube, idx, 5, 5)
    k = list(idx).index(12)
    assert f[k] / np.median(f) == pytest.approx(0.9, abs=0.01)


def test_track_helpers():
    t0 = 1_700_000_000.0
    track = [(t0 + k * 600.0, RA - 0.01 + k * 0.001, DEC + 0.0005, 12.3) for k in range(21)]
    ra, dec = tc.track_at(track, np.array([t0 + 6000.0]))
    assert float(ra[0]) == pytest.approx(RA, abs=1e-9)
    t, sep = tc.closest_approach(track, RA, DEC)
    assert t == pytest.approx(t0 + 6000.0, abs=1.0) and sep == pytest.approx(1.8, abs=0.01)
    wrap = [(t0, 359.999, 0.0, math.nan), (t0 + 100, 0.001, 0.0, math.nan)]
    assert float(tc.track_at(wrap, np.array([t0 + 50]))[0][0]) % 360 == pytest.approx(0.0, abs=1e-6)


def test_observations_pick_and_names():
    t = tc.parse_utc("2023-11-30T18:22")
    assert tc.format_utc(t, 0) == "2023-11-30T18:22:00"
    obs = [tc.Observation("ffi", 45, 600, t - 9e6, t - 7e6, 1, 1),
           tc.Observation("ffi", 72, 200, t - 1e6, t + 1e6, 1, 3),
           tc.Observation("tpf120", 72, 120, t - 1e6, t + 1e6, tic="269561393",
                          obs_id="tess2023315124025-s0072-0000000269561393-0268-s"),
           tc.Observation("tpf20", 72, 20, t - 1e6, t + 1e6, tic="269561393",
                          obs_id="tess2023315124025-s0072-0000000269561393-0268-a_fast")]
    assert obs[2].filename.endswith("-s_tp.fits") and obs[3].filename.endswith("-a_fast-tp.fits")
    assert tc.pick(obs, tc.Request(source="ffi"), t).sector == 72
    assert tc.pick(obs, tc.Request(source="tica", sector=45), t).sector == 45
    assert tc.pick(obs, tc.Request(source="tpf20"), t) is obs[3]
    with pytest.raises(LookupError):
        tc.pick(obs[:1], tc.Request(source="ffi"), t)
    assert tc.ffi_cadence_s(20) == 1800 and tc.ffi_cadence_s(40) == 600 and tc.ffi_cadence_s(72) == 200
    assert tc.folder_name("(488) Kreusa", 72, "ffi") == "488_Kreusa_s0072_ffi"
