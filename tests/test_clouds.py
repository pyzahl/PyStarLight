"""Steps that look like clouds (clouds.check_steps) and the sky-aperture correction."""

import numpy as np

from pystarlight import clouds
from pystarlight import steps as st


def _scene(seed=0, n=3000, dt=0.1):
    """Four references and a target under patchy clouds: a cloud of 35 % passes each star at its own
    time (edges of about 6 s), the target's at 20-60 s while the references are clear then; the
    target with a sharp 90 % event at 200-220 s; the sky beside each star darker under its cloud."""
    rng = np.random.default_rng(seed)
    t = np.arange(n) * dt
    cloud = {}
    for k, name in enumerate(['target', 'r1', 'r2', 'r3', 'r4']):
        on, off = 20 + 45 * k, 60 + 45 * k if name != 'target' else 60
        edge = 0.5 * (np.tanh((t - on) / 1.5) - np.tanh((t - off) / 1.5))
        cloud[name] = 1 - 0.35 * edge
    bright = {'target': 2000, 'r1': 5000, 'r2': 6000, 'r3': 4000, 'r4': 5500}
    sig = {n: bright[n] * cloud[n] * (1 + 0.02 * rng.standard_normal(t.size)) for n in bright}
    sig['target'] = sig['target'] * np.where((t >= 200) & (t < 220), 0.1, 1.0)
    bk = {n: 1800 + 40 * np.log(cloud[n]) + 0.5 * rng.standard_normal(t.size) for n in bright}
    return t, sig, bk, cloud


def _ensemble_flux(sig, refs, window=31):
    from pystarlight import normalize as nz
    ens, _, _ = nz.ensemble(sig, refs, window=window)
    return np.asarray(sig['target']) / ens


def test_a_gradual_cloud_step_is_left_out_the_sharp_event_kept():
    t, sig, _, _ = _scene()
    refs = ['r1', 'r2', 'r3', 'r4']
    flux = _ensemble_flux(sig, refs)
    fit = st.fit_steps(t, flux)
    assert len(fit.transitions) > 2                     # the waves give the fit steps of their own
    checked = clouds.check_steps(fit, t, sig, refs, window=31)
    kinds = [(tr.kind, round(tr.time)) for tr in checked.transitions]
    assert kinds == [('D', 200), ('R', 220)]
    assert checked.rejected and all(r['reasons'] for r in checked.rejected)
    assert all(r['time'] < 200 or r['time'] > 225 for r in checked.rejected)
    rep = st.event_report(checked, '2026-01-04')
    assert rep['rejected_steps'][0]['utc'].startswith('2026-01-04T')
    assert len(rep['events']) == 1


def test_clear_sky_keeps_every_step():
    rng = np.random.default_rng(1)
    t = np.arange(2000) * 0.1
    sig = {n: b * (1 + 0.02 * rng.standard_normal(t.size)) for n, b in
           (('target', 2000), ('r1', 5000), ('r2', 6000), ('r3', 4000))}
    sig['target'] = sig['target'] * np.where((t >= 80) & (t < 90), 0.3, 1.0)
    refs = ['r1', 'r2', 'r3']
    fit = st.fit_steps(t, _ensemble_flux(sig, refs))
    checked = clouds.check_steps(fit, t, sig, refs, window=31)
    assert [tr.kind for tr in checked.transitions] == ['D', 'R'] and not checked.rejected


def test_ramp_tells_a_sharp_step_from_a_slow_one():
    rng = np.random.default_rng(2)
    t = np.arange(1000) * 0.1
    sharp = np.where(t < 50, 1.0, 0.5) + 0.03 * rng.standard_normal(t.size)
    slow = np.clip(1 - (t - 46) / 8, 0, 1) * 0.5 + 0.5 + 0.03 * rng.standard_normal(t.size)
    w1, d1 = st.ramp(st.fit_steps(t, sharp), 0, 1.0)
    w2, d2 = st.ramp(st.fit_steps(t, slow), 0, 1.0)
    assert w1 <= 0.2 and d1 < 1
    assert w2 >= 5 and d2 > 9


def test_refit_without_joins_the_levels():
    t = np.arange(600) * 0.1
    y = np.where((t >= 20) & (t < 30), 0.5, 1.0) + 0.01 * np.random.default_rng(3).standard_normal(t.size)
    fit = st.fit_steps(t, y)
    assert len(fit.transitions) == 2
    one = st.refit_without(fit, {1})
    assert len(one.transitions) <= 1 and len(one.levels) == len(one.transitions) + 1


class _LC(dict):
    pass


def _lc(sig, bk, sky_bk, pos):
    lc = _LC()
    for n in sig:
        lc[n] = {'signal': sig[n], 'bkavg': bk[n], 'xc': np.full(sig[n].size, pos[n][0]),
                 'yc': np.full(sig[n].size, pos[n][1])}
    lc['sky1'] = {'bkavg': sky_bk, 'xc': np.full(sky_bk.size, pos['target'][0] + 15),
                  'yc': np.full(sky_bk.size, pos['target'][1])}
    return lc


def test_sky_correction_follows_the_cloud_beside_each_star():
    t, sig, bk, cloud = _scene(4)
    pos = {'target': (200, 100), 'r1': (100, 270), 'r2': (60, 240), 'r3': (330, 250), 'r4': (80, 140)}
    lc = _lc(sig, bk, bk['target'] + 0.3 * np.random.default_rng(5).standard_normal(t.size), pos)
    refs = ['r1', 'r2', 'r3', 'r4']
    res = clouds.sky_correction(lc, ['target', *refs], refs, ['sky1'], 'target', 0.1)
    assert res['applied'], res['why']
    assert res['scatter_after'] < 0.5 * res['scatter_before']
    clear = np.asarray(sig['target']) / res['factors']['target']
    out = cloud['target'] < 0.9
    assert np.std(np.log(clear[out])) < 0.5 * np.std(np.log(np.asarray(sig['target'])[out]))


def test_sky_correction_not_applied_on_a_flat_sky():
    t, sig, bk, _ = _scene(6)
    pos = {'target': (200, 100), 'r1': (100, 270), 'r2': (60, 240), 'r3': (330, 250), 'r4': (80, 140)}
    flat = 1800 + 0.5 * np.random.default_rng(7).standard_normal(t.size)
    res = clouds.sky_correction(_lc(sig, bk, flat, pos), ['target', 'r1', 'r2', 'r3', 'r4'],
                                ['r1', 'r2', 'r3', 'r4'], ['sky1'], 'target', 0.1)
    assert not res['applied'] and 'fluctuation' in res['why']
    assert clouds.sky_correction(_lc(sig, bk, flat, pos), ['target'], ['r1', 'r2'], [], 'target', 0.1)[
        'why'].startswith('no sky aperture')


def test_cloudy_tells_clouds_from_a_clear_sky():
    """step_cloud_check = "auto" tests the steps only when the references show clouds."""
    _, sig, _, _ = _scene(4)
    refs = [r for r in sig if r != 'target']
    assert clouds.cloudy(sig, refs, 0.1, 31)
    rng = np.random.default_rng(8)
    clear = {r: 1000 * (1 + rng.normal(0, 0.2, 3000)) for r in refs}     # noisy, no clouds
    assert not clouds.cloudy(clear, refs, 0.1, 31)
    assert not clouds.cloudy(clear, [], 0.1, 31)
