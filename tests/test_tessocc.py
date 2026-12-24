"""pystarlight tessocc on a simulated TESS occultation (no network): a star, an asteroid moving past it
off its 'ephemeris' by a known offset, a 15 s event sampled through the 2 s frames with the cosmic-ray
removal; the fit must find the conjunction time and the depth."""

import math

import numpy as np
import pytest
from astropy.wcs import WCS

from pystarlight import tesscut as tc
from pystarlight import tessocc as to

T = 200.0
T0 = 1_701_368_531.0             # 2023-11-30T18:22:11 UTC


def wcs():
    w = WCS(naxis=2)
    w.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    w.wcs.crval = [89.8, 23.4]
    w.wcs.crpix = [11, 11]
    w.wcs.cdelt = [-21.0 / 3600, 21.0 / 3600]
    return w


def simulate(t_c=T0 + 37.0, duration=15.0, along_err=0.08, seed=3):
    rng = np.random.default_rng(seed)
    n, K = 21, 220
    w = wcs()
    star = (10.3, 10.6)
    psf = to.Psf(0.85, 0.75, 0.1, 0.15, 2.2)
    speed = 1.3 / 3600.0                                        # px / s
    u = np.array([math.cos(0.5), math.sin(0.5)])
    nrm = np.array([-u[1], u[0]])
    miss = 0.002                                                # px: an occultation
    mid = T0 + (np.arange(K) - K // 2) * T + 41.0               # cadence grid not centred on the event
    def true_pos(t):
        return np.array(star) + np.outer(t - t_c, u * speed) + miss * nrm
    S, A, B = 9000.0, 4500.0, 230.0
    flux = np.zeros((K, n, n))
    sub = (np.arange(5) + 0.5) / 5 - 0.5
    for k, m in enumerate(mid):
        pa = true_pos(m + sub * T)
        ast = psf.stamps(pa[:, 0], pa[:, 1], 0, 0, n).mean(axis=0)
        f = to.crm_missing(t_c - duration / 2, t_c + duration / 2, m - T / 2)
        img = B + 3 * math.sin(k / 9) + S * (1 - f) * psf.stamps(*star, 0, 0, n)[0] + A * ast
        e = img * T * 0.792
        flux[k] = (e + rng.normal(0, np.sqrt(e + 80 * 100))) / (T * 0.792)
    # the 'ephemeris': the true track moved back along the motion by along_err px
    tt = np.linspace(mid[0] - T, mid[-1] + T, 61)
    ep = true_pos(tt) - along_err * u
    ra, dec = w.pixel_to_world_values(ep[:, 0], ep[:, 1])
    track = [(float(t), float(a), float(d)) for t, a, d in zip(tt, ra, dec)]
    sra, sdec = w.pixel_to_world_values(*star)
    cube = tc.Cube(None, "ffi", flux, np.zeros(K), mid, np.zeros(K, int), T, w,
                   {"NUM_FRM": 100, "FRAMETIM": 2.0, "INT_TIME": 1.98, "CRBLKSZ": 10, "CRMITEN": True,
                    "DEADC": 0.792})
    return cube, track, (float(sra), float(sdec)), t_c, duration


def test_crm_missing():
    # a 15 s event inside one 20 s block: 7.5 frames dark, the darkest dropped: 6.5 / 8 of one block
    f = to.crm_missing(100.0, 115.0, 0.0)
    assert f == pytest.approx(6.5 / 8 / 10, abs=0.002)
    assert to.crm_missing(0.0, 0.0, 0.0) == 0.0
    lo, mean, hi = to.depth_range(15.0, T, {"NUM_FRM": 100, "FRAMETIM": 2.0, "INT_TIME": 1.98,
                                            "CRBLKSZ": 10, "CRMITEN": True})
    assert lo < mean < hi and lo > 0.03 and hi < 0.085


def test_fit_recovers_time_and_depth():
    cube, track, star, t_c, dur = simulate()
    idx = np.arange(len(cube.mid_unix))
    f = to.fit(cube, idx, star, track, stamp=7, log=lambda s: None, prf="gauss", jackknife=4,
               systematics=False)
    # astrometry alone: the 0.08 px ephemeris error (~220 s) is removed
    assert abs(f.t_conj - t_c) < max(4 * f.t_conj_sigma, 10.0)
    assert f.offset_along == pytest.approx(0.08, abs=0.02)
    dip = max(f.dips, key=lambda d: d["z"])
    k = dip["index"]
    assert cube.mid_unix[k] - T / 2 <= t_c < cube.mid_unix[k] + T / 2
    want = to.crm_missing(t_c - dur / 2, t_c + dur / 2, cube.mid_unix[k] - T / 2)
    assert dip["f"] == pytest.approx(want, abs=4 * dip["sigma"] + 0.003)
    assert all(abs(d["z"]) < 4 for d in f.dips if d is not dip)
    b = f.best                  # ~4 s off with a formal +-1 s: real data get the jackknife and the miss floor
    assert b["consistent"] and abs(b["t"] - t_c) < 10.0
