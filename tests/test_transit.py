"""Transit model, fit, light-curve files and the transit window (EXPERIMENTAL tool)."""

import json
import math

import numpy as np
import pytest
from scipy import integrate

from pystarlight import transit as tr

U = (0.4, 0.26)


def blocked_reference(z, p, u=U, law='quadratic'):
    """Relative flux by an independent integral: for each radius r, the covered fraction of its ring."""
    def frac(r):
        if r <= 0:
            return 1.0 if z < p else 0.0
        if z + r <= p:
            return 1.0
        if r >= z + p or r <= z - p:
            return 0.0
        return math.acos(np.clip((r * r + z * z - p * p) / (2 * r * z), -1, 1)) / math.pi
    pts = [x for x in (abs(z - p), z + p, p - z) if 0 < x < 1]
    v, _ = integrate.quad(lambda r: tr.intensity(r, u, law) * frac(r) * 2 * math.pi * r, 0, min(1, z + p),
                          points=pts or None, limit=400, epsabs=1e-13, epsrel=1e-12)
    return 1 - v / tr.total_flux(u, law)


def test_overlap_area_limits():
    assert tr.overlap_area(1.0, 0.1, 0.0) == pytest.approx(math.pi * 0.01)
    assert tr.overlap_area(1.0, 0.1, 1.2) == 0.0
    assert tr.overlap_area(0.05, 0.1, 0.0) == pytest.approx(math.pi * 0.05 ** 2)   # circle inside the disc
    assert tr.overlap_area(1.0, 1.0, 1.0) == pytest.approx(2 * math.pi / 3 - math.sqrt(3) / 2)  # lens


@pytest.mark.parametrize('law,u', [('uniform', ()), ('linear', (0.6,)), ('quadratic', U),
                                   ('nonlinear', (0.5, 0.1, 0.1, -0.1))])
def test_total_flux_matches_the_integral(law, u):
    v, _ = integrate.quad(lambda r: tr.intensity(r, u, law) * 2 * math.pi * r, 0, 1, limit=200)
    assert tr.total_flux(u, law) == pytest.approx(v, rel=1e-8)


def test_uniform_star_is_exact():
    assert tr.occulted_flux(0.0, 0.1, (), 'uniform')[0] == pytest.approx(1 - 0.01)
    assert tr.occulted_flux(2.0, 0.1, (), 'uniform')[0] == 1.0


@pytest.mark.parametrize('p', [0.01, 0.1, 0.2])
def test_limb_darkened_model_against_an_independent_integral(p):
    zs = [0.0, 0.05, 0.5, 0.9, 1 - p, 1 - p / 2, 1.0, 1 + p / 2, 1 + 0.999 * p]
    got = tr.occulted_flux(np.array(zs), p, U)
    ref = [blocked_reference(z, p) for z in zs]
    assert np.max(np.abs(got - ref)) < 3e-7


def test_contact_times_bound_the_dip():
    p = tr.TransitParams(t0=10.0, period=3.0, rp=0.1, a=8.0, b=0.5)
    c = tr.contact_times(p)
    f = tr.light_curve(np.array([c['T1'] - 1e-4, c['T1'] + 1e-4, c['T2'] + 1e-4, c['T4'] + 1e-4]), p)
    assert f[0] == 1.0 and f[1] < 1.0 and f[3] == 1.0
    assert c['T14'] > c['T23'] > 0
    assert 1 - tr.light_curve(np.array([10.0]), p)[0] > p.rp ** 2       # limb darkening deepens the centre
    grazing = tr.contact_times(tr.TransitParams(t0=0, period=3, rp=0.1, a=8, b=1.05))
    assert np.isnan(grazing['T23']) and grazing['T14'] > 0


def test_exposure_smears_the_ingress():
    p = tr.TransitParams(t0=0.0, period=3.0, rp=0.1, a=8.0, b=0.2)
    c = tr.contact_times(p)
    t = np.array([c['T1'] + 0.002])
    short = tr.light_curve(t, p)
    long = tr.light_curve(t, p, exposure=0.02, supersample=15)
    assert long[0] != pytest.approx(short[0], abs=1e-5)


TRUE = tr.TransitParams(t0=2460000.5, period=3.5, rp=0.11, a=9.0, b=0.4)


def night(rng, noise=0.003, slope=0.002):
    t = TRUE.t0 + np.arange(-0.12, 0.12, 30 / 86400)
    f = tr.light_curve(t, TRUE, 30 / 86400, 3) * (1 + slope * (t - TRUE.t0) / 0.12) * 1234.0
    return t, f * (1 + rng.normal(0, noise, t.size))


def test_fit_recovers_a_simulated_night_on_julian_dates():
    t, f = night(np.random.default_rng(3))
    fit = tr.fit(t, f, period=3.5, exposure=30 / 86400)
    assert fit.success
    for k in ('t0', 'rp'):
        assert abs(getattr(fit.params, k) - getattr(TRUE, k)) < 3 * fit.errors[k], k
    assert 15 < 86400 * fit.errors['t0'] < 80
    assert fit.depth == pytest.approx(1 - tr.light_curve(np.array([TRUE.t0]), TRUE)[0], abs=0.002)
    t14 = tr.contact_times(TRUE)['T14']
    assert fit.contacts['T14'] == pytest.approx(t14, abs=3 * fit.contacts['T14_err'])
    d = fit.as_dict()
    assert json.dumps({k: v for k, v in d.items()})          # JSON-ready
    assert d['fitted'] == ['t0', 'rp', 'a', 'b']


def test_fit_errors_match_the_scatter_of_repeated_nights():
    rng = np.random.default_rng(11)
    pulls = []
    for _ in range(12):
        t, f = night(rng)
        q = tr.fit(t, f, period=3.5, exposure=30 / 86400)
        pulls.append((q.params.t0 - TRUE.t0) / q.errors['t0'])
    assert 0.5 < np.std(pulls) < 1.8


def test_fit_several_transits_and_the_period():
    rng = np.random.default_rng(1)
    true = tr.TransitParams(t0=2001.234, period=0.9414526, rp=0.097, a=3.5, b=0.36, u=(0.3, 0.2))
    t = np.arange(2000, 2014, 2 / 1440)
    f = tr.light_curve(t, true, 2 / 1440, 2) + rng.normal(0, 0.0015, t.size) + 0.001 * np.sin(t / 3)
    q = tr.fit(t, f, period=0.9414, exposure=2 / 1440, fit_period=True, u=(0.3, 0.2))
    assert np.unique(q.groups).size >= 12
    assert abs(q.params.period - true.period) < 4 * q.errors['period']
    epoch = round((q.params.t0 - true.t0) / true.period)
    assert abs(q.params.t0 - (true.t0 + epoch * true.period)) < 4 * q.errors['t0']
    assert q.params.rp == pytest.approx(0.097, abs=0.004)


def test_red_noise_beta():
    rng = np.random.default_rng(2)
    t = np.arange(2000) / 1440
    white = rng.normal(0, 1, t.size)
    red = white + np.repeat(rng.normal(0, 1, 100), 20)
    assert tr.red_noise_beta(t, white, 5 / 1440, 30 / 1440) < 1.3
    assert tr.red_noise_beta(t, red, 5 / 1440, 30 / 1440) > 2


def test_batman_agrees_when_installed():
    batman = pytest.importorskip('batman')
    pm = batman.TransitParams()
    pm.t0, pm.per, pm.rp, pm.a, pm.ecc, pm.w = 0.0, 3.5, 0.11, 9.0, 0.0, 90.0
    pm.inc = math.degrees(math.acos(0.4 / 9))
    pm.u, pm.limb_dark = list(U), 'quadratic'
    t = np.linspace(-0.1, 0.1, 500)
    ref = batman.TransitModel(pm, t).light_curve(pm)
    ours = tr.light_curve(t, tr.TransitParams(t0=0, period=3.5, rp=0.11, a=9.0, b=0.4, u=U))
    assert np.max(np.abs(ours - ref)) < 2e-6


def test_bjd_and_airmass():
    site = {'lat': 40.87, 'lon': -72.87, 'alt_m': 20.0}
    jd = 2460000.5
    bjd = tr.bjd_tdb(jd, 300.0, 40.0, site)[0]
    assert abs(bjd - jd) * 86400 < 600                    # within the light time across Earth's orbit
    x = tr.airmass(jd + np.array([0.0, 0.1]), 300.0, 40.0, site)
    assert np.all((x >= 1) | np.isnan(x))


# --------------------------------------------------------------------------- files

def write_tess(path, t, f, e):
    from astropy.io import fits
    cols = [fits.Column('TIME', 'D', array=t), fits.Column('PDCSAP_FLUX', 'E', array=f),
            fits.Column('PDCSAP_FLUX_ERR', 'E', array=e), fits.Column('SAP_FLUX', 'E', array=f),
            fits.Column('QUALITY', 'J', array=np.zeros(t.size, int))]
    tab = fits.BinTableHDU.from_columns(cols)
    tab.header.update({'TUNIT1': 'BJD - 2457000, days', 'BJDREFI': 2457000, 'BJDREFF': 0.0,
                       'TIMEDEL': 2 / 1440})
    prim = fits.PrimaryHDU()
    prim.header.update({'TELESCOP': 'TESS', 'OBJECT': 'TIC 100100827', 'RA_OBJ': 24.354, 'DEC_OBJ': -45.678,
                        'SECTOR': 2})
    fits.HDUList([prim, tab]).writeto(path)


def test_tess_file_is_read_and_fitted(tmp_path):
    from pystarlight import lcfile, transit_viewer
    rng = np.random.default_rng(4)
    true = tr.TransitParams(t0=1355.0, period=0.9414526, rp=0.097, a=3.5, b=0.36)
    t = np.arange(1354.0, 1357.0, 2 / 1440)
    f = 5e4 * (tr.light_curve(t, true, 2 / 1440, 2) + rng.normal(0, 0.001, t.size))
    path = tmp_path / 'tess2018_s0002-0000000100100827-0121-s_lc.fits'
    write_tess(path, t, f, np.full(t.size, 50.0))
    assert lcfile.is_light_curve_fits(path)
    lcf = lcfile.read_light_curve(path)
    assert lcf.time_offset == 2457000 and lcf.time_system == 'BJD_TDB' and lcf.name == 'TIC 100100827'
    assert lcf.exposure == pytest.approx(2 / 1440)
    fit, rec = transit_viewer.fit_file(path, {}, period=0.9414526)
    epoch = round((fit.params.t0 - true.t0) / true.period)
    assert abs(fit.params.t0 - (true.t0 + epoch * true.period)) < 0.002
    assert rec['times']['mid_bjd_tdb'] == pytest.approx(fit.params.t0 + 2457000)
    assert (tmp_path / (path.stem + '-transit.png')).exists()
    saved = json.loads((tmp_path / (path.stem + '.transit.json')).read_text())
    assert saved['fit']['rp'] == pytest.approx(fit.params.rp)


def test_csv_table_is_read(tmp_path):
    from pystarlight import lcfile
    p = tmp_path / 'lc.csv'
    p.write_text('# my transit\nBJD_TDB,rel_flux,rel_flux_err\n2460000.1,1.0,0.002\n2460000.2,0.99,0.002\n'
                 '2460000.3,nan,0.002\n')
    lcf = lcfile.read_light_curve(p, time_system='BJD_TDB')
    assert list(lcf.time) == [2460000.1, 2460000.2] and lcf.err is not None
    assert lcf.meta['columns'] == ['bjd_tdb', 'rel_flux', 'rel_flux_err']


def test_cli_fits_a_file_without_a_window(tmp_path, capsys):
    from pystarlight import cli
    rng = np.random.default_rng(5)
    t, f = night(rng)
    p = tmp_path / 'night.csv'
    p.write_text('time,flux\n' + ''.join(f'{a:.6f},{b:.4f}\n' for a, b in zip(t, f)))
    assert cli.main(['transit', str(p), '--period', '3.5']) == 0
    assert 'mid-transit' in capsys.readouterr().out
    assert (tmp_path / 'night.transit.json').exists()


# --------------------------------------------------------------------------- the window

def test_transit_window_fits_a_movie(tmp_path, monkeypatch):
    mpl = pytest.importorskip('matplotlib')
    mpl.use('Agg')
    from pystarlight.movie import SER_HEADER_SIZE
    from pystarlight.transit_viewer import TransitViewer
    from pystarlight.wcs import solve
    from test_pipeline import STARS, H, W
    monkeypatch.setattr(solve, 'local_solver_available', lambda: False)
    n, step = 160, 45.0                          # 2 h at 45 s
    true = tr.TransitParams(t0=0.0, period=3.0, rp=0.12, a=8.0, b=0.3)
    flux = tr.light_curve((np.arange(n) - n / 2) * step / 86400, true)
    rng = np.random.default_rng(0)
    y, x = np.indices((H, W))
    frames = []
    for i in range(n):
        img = rng.normal(300, 4, (H, W))
        for k, (r, c, a) in enumerate(STARS):
            amp = a * 4 * (flux[i] if k == 0 else 1.0)
            img += amp * np.exp(-((y - r) ** 2 + (x - c) ** 2) / (2 * 1.6 ** 2))
        frames.append(img)
    p = tmp_path / 'wasp.ser'
    hdr = bytearray(SER_HEADER_SIZE)
    hdr[0:14] = b'LUCAM-RECORDER'
    hdr[14:42] = np.array([0, 0, 0, W, H, 16, n], '<i4').tobytes()
    with open(p, 'wb') as f:
        f.write(bytes(hdr))
        for fr in frames:
            f.write(np.clip(fr, 0, 65535).astype('<u2').tobytes())
        f.write((638000000000000000 + int(step * 1e7) * np.arange(n)).astype('<i8').tobytes())
    from pystarlight import config as config_mod
    cfg = config_mod.load()
    cfg['transit']['airmass'] = False
    v = TransitViewer(str(p), cfg)
    assert v.fig.canvas.manager.get_window_title().startswith('PyStarLight transit')
    for (r, c, _), role in zip(STARS, ('t', 'r', 'r')):
        v.on_click(type('E', (), {'inaxes': v.ax, 'xdata': c, 'ydata': r, 'button': 1})())
        v.on_key(type('E', (), {'key': role, 'inaxes': v.ax, 'xdata': c, 'ydata': r})())
    v.run()
    v._job.join()
    v.poll()
    assert 'transit: mid' in v.status.get_text(), v.status.get_text()
    rec = json.loads(p.with_name('wasp.transit.json').read_text())
    assert rec['fit']['rp'] == pytest.approx(0.12, abs=0.02)
    assert rec['times']['mid_utc'].endswith('UTC') and rec['references']
    assert p.with_name('wasp-transit.pdf').exists()
    assert not p.with_name('wasp.event.json').exists()          # no occultation outputs
    v._ld_button.eventson = True
    v.cycle_baseline()                                       # refits the shown result
    assert json.loads(p.with_name('wasp.transit.json').read_text())['settings']['baseline_order'] == 2


def test_levels_never_collapse_on_a_flat_sky():
    """A frame whose sky is one value (clipped to 0): the two level knobs must not sit on each other."""
    from types import SimpleNamespace

    from pystarlight.fieldview import FieldViewer
    img = np.zeros((100, 100), np.uint16)
    img[40:46, 40:46] = 4000                         # one star on a sky of exact zeros
    lo, hi = FieldViewer._zscale(SimpleNamespace(_field=(slice(None), slice(None))), img)
    assert hi > lo
    sky = np.random.default_rng(0).normal(300, 8, (100, 100))
    lo2, hi2 = FieldViewer._zscale(SimpleNamespace(_field=(slice(None), slice(None))), sky)
    from pystarlight import plot
    assert (lo2, hi2) == tuple(float(v) for v in plot.zscale(sky))      # normal frames: unchanged
