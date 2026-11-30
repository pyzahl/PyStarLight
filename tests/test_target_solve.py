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


def _field_image(stars, ra0, dec0, scale=2.4, angle=25.0, shape=(240, 320), seed=0):
    """A synthetic frame of catalogue stars (TAN about ra0/dec0, centre pixel), Gaussian PSF."""
    xi, eta = ts._tangent(np.array([s['ra'] for s in stars]), np.array([s['dec'] for s in stars]), ra0, dec0)
    centre = (shape[1] / 2, shape[0] / 2)
    px = ts._place(np.column_stack([xi, eta]), centre, scale, math.radians(angle), False)
    yy, xx = np.mgrid[:shape[0], :shape[1]]
    img = np.random.default_rng(seed).normal(1000, 10, shape)
    for (x, y), s in zip(px, stars):
        img += 4e4 * 10 ** (-0.4 * (s['g'] - 9)) * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / (2 * 1.1 ** 2))
    return img


@pytest.mark.parametrize('known', [True, False])
def test_solve_from_target_online_only(monkeypatch, known):
    from pystarlight.wcs import localcat
    rng = np.random.default_rng(7)
    ra0, dec0 = 268.87, -30.02
    cosd = math.cos(math.radians(dec0))
    stars = [{'source_id': i, 'ra': ra0 + d[0] / 3600 / cosd, 'dec': dec0 + d[1] / 3600,
              'g': g, 'tyc': 0, 'ucac4': 0}
             for i, (d, g) in enumerate(zip(rng.uniform(-500, 500, (40, 2)), rng.uniform(8, 13, 40)))]
    stars[0].update(ra=ra0, dec=dec0, g=7.5)                   # the target in the middle
    img = _field_image(stars, ra0, dec0)
    monkeypatch.setattr(localcat, 'local_catalog', lambda cfg=None: None)       # a fresh install
    monkeypatch.setattr(ts, 'online_cone', lambda ra, dec, r, epoch, mag: [dict(s) for s in stars])
    if not known:                                              # name not found online either
        monkeypatch.setattr(ts, 'target_position', lambda *a, **k: None)
    meta = {'OBJNAME': '(1) X occ. TYC 1-2-1', 'RA': (ra0 + 0.01) / 15, 'DEC': dec0 - 0.01}
    w, info = ts.solve_from_target(img, 'TYC 1-2-1', meta, {}, scale_arcsec=2.4, epoch=2026.0,
                                   position=(ra0, dec0) if known else None, log=lambda s: None)
    assert info['anchored_on_target'] is known and info['matched'] >= 8 and info['rms_px'] < 0.5
    assert info['scale_arcsec'] == pytest.approx(2.4, rel=0.01)
    x, y = w.all_world2pix([[ra0, dec0]], 0)[0]
    assert abs(x - 160) < 0.5 and abs(y - 120) < 0.5


def test_solve_from_target_scans_the_scale_when_none_is_known(monkeypatch):
    from pystarlight.wcs import localcat
    rng = np.random.default_rng(8)
    ra0, dec0 = 268.87, -30.02
    cosd = math.cos(math.radians(dec0))
    stars = [{'source_id': i, 'ra': ra0 + d[0] / 3600 / cosd, 'dec': dec0 + d[1] / 3600, 'g': g,
              'tyc': 0, 'ucac4': 0}
             for i, (d, g) in enumerate(zip(rng.uniform(-500, 500, (40, 2)), rng.uniform(8, 13, 40)))]
    stars[0].update(ra=ra0, dec=dec0, g=7.5)
    img = _field_image(stars, ra0, dec0, scale=2.4)
    monkeypatch.setattr(localcat, 'local_catalog', lambda cfg=None: None)
    monkeypatch.setattr(ts, 'online_cone', lambda ra, dec, r, epoch, mag: [dict(s) for s in stars])
    w, info = ts.solve_from_target(img, 'TYC 1-2-1', {}, {}, scale_arcsec=None, epoch=2026.0,
                                   position=(ra0, dec0), log=lambda s: None)
    assert info['scale_arcsec'] == pytest.approx(2.4, rel=0.01) and info['rms_px'] < 0.5
