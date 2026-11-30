"""Solve from the target star: scale / rotation / mirror from pairs anchored on the target."""

import math

import numpy as np
import pytest

from pystarlight.wcs import target_solve as ts


def field(n=40, seed=0):
    """Catalogue offsets from the target (arcsec, xi east, eta north); the target at row 0."""
    rng = np.random.default_rng(seed)
    sky = rng.uniform(-900, 900, (n, 2))
    sky[0] = 0
    return sky


@pytest.mark.parametrize('mirror', [False, True])
def test_match_finds_target_scale_rotation(mirror):
    sky = field()
    scale, angle, target = 2.4, math.radians(37.0), (180.0, 140.0)
    px = ts._place(sky, target, scale, angle, mirror)
    inside = (px[:, 0] > 0) & (px[:, 0] < 400) & (px[:, 1] > 0) & (px[:, 1] < 300)
    det = px[inside][:8] + np.random.default_rng(1).normal(0, 0.3, (min(8, inside.sum()), 2))
    det = np.vstack([det[1:3], det[:1], det[3:], [[20.0, 20.0], [390.0, 10.0]]])   # target 3rd, 2 junk
    n, (k, s, a, m), hit, idx, other = ts.match(det, sky, range(5), scale=2.4)
    assert k == 2 and m == mirror and s == pytest.approx(2.4, rel=0.01)
    assert math.degrees(a) % 360 == pytest.approx(37.0, abs=0.5)
    assert n == len(det) - 2 and other <= n - 2
    unscaled = ts.match(det, sky, range(5))
    assert unscaled[1][1] == pytest.approx(2.4, rel=0.01)


def test_fit_recovers_the_wcs():
    sky = field(30, 3)
    ra0, dec0 = 268.87, -30.02
    dec = dec0 + sky[:, 1] / 3600
    ra = ra0 + sky[:, 0] / 3600 / np.cos(np.radians(dec0))
    xi, eta = ts._tangent(ra, dec, ra0, dec0)
    px = ts._place(np.column_stack([xi, eta]), (200.0, 150.0), 2.4, math.radians(10), False)
    keep = (px[:, 0] > 0) & (px[:, 0] < 400) & (px[:, 1] > 0) & (px[:, 1] < 300)
    det = px[keep]
    hit = np.ones(len(det), bool)
    w = ts.fit(det, ra, dec, hit, np.flatnonzero(keep), (ra0, dec0))
    back = np.column_stack(w.all_world2pix(ra[keep], dec[keep], 0))
    assert np.abs(back - det).max() < 0.05


def test_target_name_from_the_header():
    assert ts.target_name({'TARGET-STAR': 'UCAC4 442-124351'}) == 'UCAC4 442-124351'
    assert ts.target_name({'OBJNAME': '(199) Byblis occ. TYC 7378-00213-1'}) == 'TYC 7378-00213-1'
    assert ts.target_name({'OBJNAME': '(199) Byblis'}) == ''
