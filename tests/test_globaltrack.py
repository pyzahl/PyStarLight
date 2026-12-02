"""Global tracking with roles, peak fits and sub-pixel photometry."""

import math

import numpy as np
import pytest

from pystarlight import Aperture, open_movie
from pystarlight.globaltrack import (
    analyze_global,
    aperture_weights,
    auto_radius,
    circle_sum,
    fit_peak,
    fit_peak_savgol,
    fit_rigid,
    optimal_stats,
    pixel_gaussian,
    reference_scatter,
    savgol_2d,
)
from test_pipeline import write_ser

H, W = 240, 320
CY, CX = 120, 160
# (row, col, amplitude): target first
STARS = [(110, 150, 900), (50, 60, 3000), (60, 260, 2500), (190, 80, 2000), (200, 270, 3500),
         (150, 220, 1500)]
EVENT = range(40, 55)
SIGMA = 1.4


def truth(i, k, rotate):
    jy, jx = 6 * math.sin(i / 2.5), 6 * math.cos(i / 3.3)
    th = math.radians(0.15 * i) if rotate else 0.0
    r, c = STARS[k][0], STARS[k][1]
    rr = CY + (r - CY) * math.cos(th) + (c - CX) * math.sin(th)
    cc = CX - (r - CY) * math.sin(th) + (c - CX) * math.cos(th)
    return cc + jx, rr + jy


def render(i, rng, rotate):
    y, x = np.indices((H, W))
    img = rng.normal(300, 8, (H, W))
    cloud = 0.7 + 0.3 * math.cos(i / 15)
    for k, (_, _, a) in enumerate(STARS):
        if k == 0 and i in EVENT:
            continue                                   # target fully occulted
        cx, cy = truth(i, k, rotate)
        img += a * cloud * np.exp(-((y - cy) ** 2 + (x - cx) ** 2) / (2 * SIGMA ** 2))
    if i == 20:
        img[60, 64] = 60000                            # cosmic ray next to a reference star
    return img


@pytest.fixture(scope='module', params=[False, True], ids=['shake', 'shake+rotation'])
def movie(request, tmp_path_factory):
    rng = np.random.default_rng(5)
    p = tmp_path_factory.mktemp('g') / 'm.ser'
    write_ser(p, [render(i, rng, request.param) for i in range(90)])
    return str(p), request.param


def apertures():
    aps = [Aperture.centered_at('target', 150, 110, role='target')]
    aps += [Aperture.centered_at(f'ref{k}', c, r, role='reference')
            for k, (r, c, _) in enumerate(STARS[1:], 1)]
    aps.append(Aperture.centered_at('sky', 280, 130, role='sky'))
    return aps


def test_tracks_through_occultation(movie):
    path, rotate = movie
    with open_movie(path) as mv:
        lc = analyze_global(mv, apertures())
    t = lc['target']
    xy = np.array([truth(i, 0, rotate) for i in range(90)])
    err = np.hypot(t['xc'] - xy[:, 0], t['yc'] - xy[:, 1])
    assert err.max() < 0.3, err.max()                  # aperture stays on the (invisible) target
    ev = np.array(list(EVENT))
    assert np.all(t['used'][ev] == 0)                  # target dropped out of the tracking fit
    assert np.all(lc.frame_info['n_stars'] >= 5)
    if rotate:
        assert lc.frame_info['rot_deg'][-1] == pytest.approx(0.15 * 89, abs=0.05)  # +: x->y, y down

    flux = lc.normalized(window=9)
    base = np.r_[0:38, 57:90]
    assert np.abs(flux[ev]).max() < 0.05               # occulted: zero flux
    assert np.std(flux[base]) < 0.03                   # clouds removed by references


def test_sky_background(movie):
    path, _ = movie
    with open_movie(path) as mv:
        lc = analyze_global(mv, apertures(), background='sky')
    assert np.allclose(lc['target']['bkavg'], lc['sky']['bkavg'], atol=2)
    assert lc['sky']['bkavg'].mean() == pytest.approx(300, abs=2)


def test_peak_fit_subpixel():
    rng = np.random.default_rng(1)
    y, x = np.indices((40, 40))
    for x0, y0 in [(20.0, 20.0), (19.3, 21.7), (22.5, 18.25)]:
        star = 2000 * np.exp(-((y - y0) ** 2 + (x - x0) ** 2) / (2 * 1.6 ** 2))
        img = 100 + star + rng.normal(0, 5, (40, 40))
        f = fit_peak(img, 20, 20)
        assert f.ok and abs(f.x - x0) < 0.05 and abs(f.y - y0) < 0.05
        assert f.fwhm == pytest.approx(2.3548 * 1.6, rel=0.05)


def test_peak_fit_ignores_hot_pixel():
    img = np.full((40, 40), 100.0)
    y, x = np.indices((40, 40))
    img += 800 * np.exp(-((y - 25) ** 2 + (x - 15) ** 2) / (2 * 1.5 ** 2))
    img[10, 30] = 30000
    f = fit_peak(img, 20, 20)
    assert abs(f.x - 15) < 0.1 and abs(f.y - 25) < 0.1


def test_rigid_fit():
    rng = np.random.default_rng(2)
    ref = rng.uniform(0, 300, (6, 2))
    th, dx, dy = math.radians(3), 4.2, -1.7
    cur = np.c_[math.cos(th) * ref[:, 0] - math.sin(th) * ref[:, 1] + dx,
                math.sin(th) * ref[:, 0] + math.cos(th) * ref[:, 1] + dy]
    t = fit_rigid(ref, cur, np.ones(6))
    assert (t.dx, t.dy, t.theta) == pytest.approx((dx, dy, th))


def test_subpixel_aperture_area():
    for r in (2.0, 3.3, 5.0):
        w = aperture_weights(10.37, 9.81, r, 0, 0, (21, 21), ss=10)
        assert w.sum() == pytest.approx(math.pi * r * r, rel=0.01)
    img = np.ones((30, 30))
    s, area = circle_sum(img, 14.6, 15.2, 4.0)
    assert s == pytest.approx(area)


def render_drift(i, rng, depth):
    """Target drifts 0.03 px/frame relative to the field and dims to `depth` in EVENT."""
    y, x = np.indices((H, W))
    img = rng.normal(300, 8, (H, W))
    cloud = 0.7 + 0.3 * math.cos(i / 15)
    for k, (_, _, a) in enumerate(STARS):
        cx, cy = truth(i, k, False)
        if k == 0:
            cx += 0.03 * i
            if i in EVENT:
                a = a * depth
        img += a * cloud * np.exp(-((y - cy) ** 2 + (x - cx) ** 2) / (2 * SIGMA ** 2))
    return img


@pytest.mark.parametrize('photometry', ['aperture', 'optimal'])
@pytest.mark.parametrize('depth', [0.15, 0.0])
def test_partial_occultation_and_drift(tmp_path, depth, photometry):
    rng = np.random.default_rng(9)
    p = tmp_path / 'drift.ser'
    write_ser(p, [render_drift(i, rng, depth) for i in range(90)])
    with open_movie(str(p)) as mv:
        lc = analyze_global(mv, apertures(), photometry=photometry)
    t = lc['target']
    ev = np.array(list(EVENT))
    assert np.all((t['dimmed'][ev] == 1) | (t['used'][ev] == 0))   # never steered tracking in the event
    xy = np.array([truth(i, 0, False) for i in range(90)])
    true_x = xy[:, 0] + 0.03 * np.arange(90)
    err = np.hypot(t['xc'] - true_x, t['yc'] - xy[:, 1])
    assert err.max() < 0.25, err.max()                              # drift followed, also across the gap
    flux = lc.normalized(window=9)
    assert np.median(flux[ev]) == pytest.approx(depth, abs=0.05)


def test_explicit_event_window(movie):
    path, _ = movie
    with open_movie(path) as mv:
        lc = analyze_global(mv, apertures(), event=(38, 56))
    assert np.all(lc['target']['used'][38:57] == 0)


def test_savgol_peak_fit_subpixel():
    rng = np.random.default_rng(1)
    y, x = np.indices((40, 40))
    for x0, y0, sx, sy in [(20.0, 20.0, 1.6, 1.6), (19.3, 21.7, 1.4, 2.0), (22.5, 18.25, 2.2, 1.7)]:
        star = 2000 * np.exp(-(((y - y0) / sy) ** 2 + ((x - x0) / sx) ** 2) / 2)
        img = 100 + star + rng.normal(0, 5, (40, 40))
        f = fit_peak_savgol(img, 20, 20)
        assert f.ok and abs(f.x - x0) < 0.05 and abs(f.y - y0) < 0.05
        assert f.snr > 100                              # noise from the unsmoothed residuals


def test_savgol_peak_fit_ignores_hot_pixel():
    img = np.full((40, 40), 100.0)
    y, x = np.indices((40, 40))
    img += 800 * np.exp(-((y - 25) ** 2 + (x - 15) ** 2) / (2 * 1.5 ** 2))
    img[10, 30] = 30000
    f = fit_peak_savgol(img, 20, 20)
    assert abs(f.x - 15) < 0.1 and abs(f.y - 25) < 0.1


def test_savgol_2d_keeps_quadratic_and_small_images():
    y, x = np.indices((15, 15), dtype=float)
    q = 3 + 0.5 * x - 0.2 * y + 0.1 * x * x - 0.05 * y * y
    assert np.allclose(savgol_2d(q, 5, 2), q)          # exact for polynomials up to the order
    tiny = np.arange(4.0).reshape(2, 2)
    assert np.array_equal(savgol_2d(tiny, 5, 2), tiny)  # too small to filter: unchanged


def test_savgol_fit_centres_on_fit(movie):
    path, rotate = movie
    with open_movie(path) as mv:
        lc = analyze_global(mv, apertures(), savgol_fit=True)
    t = lc['target']
    ev = np.array(list(EVENT))
    base = np.r_[0:38, 57:90]
    on_fit = (t['xc'] == t['x_fit']) & (t['yc'] == t['y_fit'])
    assert on_fit[base].mean() > 0.9                   # circle on the target's own fit when seen
    assert not on_fit[ev].any()                        # global solution while occulted
    xy = np.array([truth(i, 0, rotate) for i in range(90)])
    assert np.hypot(t['xc'] - xy[:, 0], t['yc'] - xy[:, 1]).max() < 0.4
    flux = lc.normalized(window=9)
    assert np.abs(flux[ev]).max() < 0.05
    assert np.std(flux[base]) < 0.03


def test_savgol_fit_follows_drift_across_event(tmp_path):
    rng = np.random.default_rng(9)
    p = tmp_path / 'drift.ser'
    write_ser(p, [render_drift(i, rng, 0.0) for i in range(90)])
    with open_movie(str(p)) as mv:
        lc = analyze_global(mv, apertures(), savgol_fit=True)
    t = lc['target']
    xy = np.array([truth(i, 0, False) for i in range(90)])
    true_x = xy[:, 0] + 0.03 * np.arange(90)
    assert np.hypot(t['xc'] - true_x, t['yc'] - xy[:, 1]).max() < 0.3


@pytest.mark.parametrize('savgol', [False, True])
def test_aperture_without_role_is_measured(movie, savgol):
    path, _ = movie
    aps = apertures() + [Aperture.centered_at('ap1', 100, 170)]       # no role: measured, not tracking
    with open_movie(path) as mv:
        lc = analyze_global(mv, aps, savgol_fit=savgol)
    assert len(lc['ap1']['signal']) == 90


def test_radius_follows_fwhm_factor(movie):
    assert auto_radius([2.0, 2.4, 2.2], 1.5) == pytest.approx(3.3)
    assert auto_radius([2.0, np.nan], 0.5) == 1.5                    # floor
    assert auto_radius([], 1.0) == 4.0
    path, _ = movie
    with open_movie(path) as mv:
        r15 = analyze_global(mv, apertures(), 0, 5).frame_info['radius'][0]
        r085 = analyze_global(mv, apertures(), 0, 5, radius_fwhm=0.85).frame_info['radius'][0]
    assert r085 == pytest.approx(r15 * 0.85 / 1.5)
    assert r15 == pytest.approx(1.5 * 2.3548 * SIGMA, rel=0.05)


# --------------------------------------------------------------------------- optimal extraction

def test_pixel_gaussian_has_unit_flux_and_its_centre():
    P = pixel_gaussian(20.3, 19.6, 3.3, 0, 0, (41, 41))
    yy, xx = np.indices(P.shape)
    assert P.sum() == pytest.approx(1.0, abs=1e-6)
    assert (P * xx).sum() == pytest.approx(20.3, abs=1e-6) and (P * yy).sum() == pytest.approx(19.6, abs=1e-6)


def faint_star(rng, cx=20.3, cy=19.6, amp=40.0, sigma=1.4, sky=300.0, noise=8.0):
    y, x = np.indices((41, 41))
    img = rng.normal(sky, noise, (41, 41))
    return img + amp * np.exp(-((y - cy) ** 2 + (x - cx) ** 2) / (2 * sigma ** 2))


def test_optimal_is_unbiased_and_beats_the_aperture_on_a_faint_star():
    rng = np.random.default_rng(3)
    flux = 2 * math.pi * 40.0 * 1.4 ** 2
    fwhm = 2.3548 * 1.4
    opt, ap, pred = [], [], []
    for _ in range(400):
        img = faint_star(rng)
        s, area, _, _ = optimal_stats(img, 20.3, 19.6, fwhm)
        opt.append(s - area * 300.0)
        pred.append(8.0 * math.sqrt(area))
        s, area = circle_sum(img, 20.3, 19.6, 1.5 * fwhm)
        ap.append(s - area * 300.0)
    opt, ap = np.array(opt), np.array(ap)
    assert opt.mean() == pytest.approx(flux, rel=0.03)                 # total flux, unbiased
    assert opt.std() < 0.8 * ap.std()                                   # sky-limited: much less noise
    assert opt.std() == pytest.approx(pred[0], rel=0.15)                # noise column predicts it


def test_optimal_gives_defect_pixels_no_weight():
    class Cal:
        defects = np.zeros((41, 41), bool)

        def apply_roi(self, cut, x0, y0):
            return cut
    cal = Cal()
    cal.defects[20, 21] = True
    rng = np.random.default_rng(4)
    clean = faint_star(rng, amp=2000.0)
    hot = clean.copy()
    hot[20, 21] = 60000.0
    s0, a0, _, _ = optimal_stats(clean, 20.3, 19.6, 3.3)
    s1, a1, _, hits = optimal_stats(hot, 20.3, 19.6, 3.3, calibration=cal)
    assert hits == 1
    assert s1 - a1 * 300 == pytest.approx(s0 - a0 * 300, rel=0.02)


def test_global_optimal_tracks_seeing_and_occultation(movie):
    path, _ = movie
    with open_movie(path) as mv:
        lc = analyze_global(mv, apertures(), photometry='optimal')
    fi = lc.frame_info
    assert np.all(fi['optimal'] == 1)
    assert np.median(fi['psf_fwhm']) == pytest.approx(2.3548 * SIGMA, rel=0.1)
    flux = lc.normalized(window=9)
    ev = np.array(list(EVENT))
    assert abs(np.median(flux[ev])) < 0.05
    out = np.setdiff1d(np.arange(10, 80), np.arange(36, 60))
    assert np.median(flux[out]) == pytest.approx(1.0, abs=0.03)
    with open_movie(path) as mv:
        with pytest.raises(ValueError):
            analyze_global(mv, apertures(), photometry='psf')


def test_auto_photometry_keeps_the_method_with_quieter_references(movie):
    """'auto' measures both in one pass and keeps the one whose references scatter less against
    each other: the same columns as a run with that method alone."""
    path, _ = movie
    runs = {}
    for m in ('aperture', 'optimal', 'auto'):
        with open_movie(path) as mv:
            runs[m] = analyze_global(mv, apertures(), photometry=m)
    p = runs['auto'].photometry
    sc = p['reference_scatter']
    assert p['requested'] == 'auto' and set(sc) == {'aperture', 'optimal'}
    assert p['method'] == min(sc, key=sc.get) and p['why'] == 'lower reference scatter'
    assert p['stars_compared'] == [f'ref{k}' for k in range(1, len(STARS))]
    best = runs[p['method']]
    for name in ('target', 'ref1'):
        np.testing.assert_allclose(runs['auto'][name]['signal'], best[name]['signal'])
    assert sc[p['method']] == pytest.approx(reference_scatter(best.columns, p['stars_compared']))
    assert runs['optimal'].photometry == {'method': 'optimal', 'requested': 'optimal',
                                          'radius_px': runs['optimal'].photometry['radius_px'],
                                          'reference_scatter': {'optimal': sc['optimal']},
                                          'stars_compared': p['stars_compared']}


def test_reference_scatter_is_the_references_against_each_other():
    rng = np.random.default_rng(3)
    clouds = 1 + 0.3 * np.sin(np.arange(200) / 20)              # common: cancels
    quiet = {f'r{k}': {'signal': 1000 * (k + 1) * clouds * (1 + 0.01 * rng.standard_normal(200))}
             for k in range(4)}
    noisy = {n: {'signal': c['signal'] * (1 + 0.05 * rng.standard_normal(200))} for n, c in quiet.items()}
    q, n = reference_scatter(quiet, list(quiet)), reference_scatter(noisy, list(noisy))
    assert 0.008 < q < 0.02 and 0.04 < n < 0.07
    assert reference_scatter(quiet, ['r0']) is None


def render_faint(i, rng):
    """A faint, sky-limited target (peak 40 over sky noise 8) with a half-depth event, bright references."""
    y, x = np.indices((H, W))
    img = rng.normal(300, 8, (H, W))
    for k, (_, _, a) in enumerate(STARS):
        if k == 0:
            a = 40 * (0.5 if i in EVENT else 1.0)
        cx, cy = truth(i, k, False)
        img += a * np.exp(-((y - cy) ** 2 + (x - cx) ** 2) / (2 * SIGMA ** 2))
    return img


def test_target_photometry_auto_takes_a_small_circle_for_a_faint_target(tmp_path):
    """EXPERIMENTAL target_photometry='auto': a sky-limited target is measured best by a circle of
    about 0.7 FWHM (or the optimal extraction); its flux is put back on the full-light scale by
    the aperture correction from the references, so the depth and the level stay."""
    from pystarlight.globaltrack import target_noise
    rng = np.random.default_rng(12)
    p = tmp_path / 'faint.ser'
    write_ser(p, [render_faint(i, rng) for i in range(90)])
    with open_movie(str(p)) as mv:
        off = analyze_global(mv, apertures())
        auto = analyze_global(mv, apertures(), target_photometry='auto')
    assert 'target' not in off.photometry
    t = auto.photometry['target']
    assert t['chosen'] != 'run' and (t['chosen'] == 'optimal' or float(t['chosen'].split()[1]) <= 1.0), t
    assert t['noise'][t['chosen']] < 0.8 * t['run_noise']               # clearly quieter
    assert 0.3 < t['aperture_correction'] < 1.1                  # optimal: about 1 (total flux)
    a, o = auto['target']['signal'], off['target']['signal']
    base = np.r_[0:38, 57:90]
    ev = np.array(list(EVENT))
    assert np.median(a[base]) == pytest.approx(np.median(o[base]), rel=0.08)   # same light scale
    assert np.median(a[ev]) / np.median(a[base]) == pytest.approx(0.5, abs=0.1)
    assert target_noise(a) < target_noise(o)
    with pytest.raises(ValueError):
        with open_movie(str(p)) as mv:
            analyze_global(mv, apertures(), target_photometry='yes')
