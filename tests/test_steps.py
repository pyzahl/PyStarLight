"""Step fit of a light curve: event times and their errors on synthetic occultations."""

import math

import numpy as np
import pytest

from pystarlight import steps

DT = 1 / 6.0                                    # 6 fps
T = 40000.0 + np.arange(600) * DT              # seconds since midnight


def event(d, r, depth=1.0, noise=0.05, seed=0):
    """Flux 1 with a drop of `depth` from d to r; rows are exposures of DT centred on T."""
    rng = np.random.default_rng(seed)
    frac = np.clip((np.minimum(T + DT / 2, r) - np.maximum(T - DT / 2, d)) / DT, 0, 1)
    return 1.0 - depth * frac + rng.normal(0, noise, T.size)


def test_no_event_in_noise():
    for seed in range(20):
        fit = steps.fit_steps(T, event(0, 0, depth=0.0, seed=seed))
        assert fit.transitions == [] and len(fit.levels) == 1
    assert fit.describe() == 'no transition'
    assert fit.levels[0].value == pytest.approx(1.0, abs=0.01)


def test_disappearance_and_reappearance_to_a_fraction_of_a_frame():
    d, r = T[150] + 0.37 * DT, T[260] + 0.81 * DT
    fit = steps.fit_steps(T, event(d, r, noise=0.03))
    D, R = fit.transitions
    assert (D.kind, R.kind) == ('D', 'R')
    assert abs(D.time - d) < 3 * D.sigma and abs(R.time - r) < 3 * R.sigma
    assert D.sigma < 0.2 * DT and D.lo < D.time < D.hi
    assert len(fit.levels) == 3 and fit.levels[1].value == pytest.approx(0.0, abs=0.02)
    assert D.drop == pytest.approx(1.0, abs=0.03) and D.significance > 20
    assert fit.model()[200] == fit.levels[1].value
    assert fit.describe().startswith('D at 40025.')


def test_short_and_partial_events():
    d, r = T[300] + 0.2 * DT, T[302] + 0.6 * DT        # 2.4 frames: a box, no single split finds it
    fit = steps.fit_steps(T, event(d, r, noise=0.05, seed=3))
    assert [tr.kind for tr in fit.transitions] == ['D', 'R']
    fit = steps.fit_steps(T, event(T[100], T[400], depth=0.3, noise=0.05, seed=4))
    assert [tr.kind for tr in fit.transitions] == ['D', 'R']
    assert fit.transitions[0].drop == pytest.approx(0.3, abs=0.03)


def test_sigma_is_calibrated():
    pulls = []
    for seed in range(30):
        rng = np.random.default_rng(50 + seed)
        d, r = T[200] + rng.uniform(0, 1), T[350] + rng.uniform(0, 1)
        fit = steps.fit_steps(T, event(d, r, depth=0.3, noise=0.064, seed=seed))
        assert len(fit.transitions) == 2
        pulls += [(fit.transitions[0].time - d) / fit.transitions[0].sigma,
                  (fit.transitions[1].time - r) / fit.transitions[1].sigma]
    assert 0.6 < np.sqrt(np.mean(np.square(pulls))) < 1.5


def test_nan_rows_and_to_mag():
    y = event(T[100], T[200], seed=5)
    y[150:160] = np.nan                                 # rows without a measurement
    fit = steps.fit_steps(T, y)
    assert len(fit.transitions) == 2 and fit.t.size == T.size - 10
    assert fit.levels[-1].stop == T.size
    assert np.allclose(steps.to_mag([1.0, 0.1, 0.0, -1.0], 10.0), [10.0, 12.5, np.nan, np.nan],
                       equal_nan=True)


def test_event_report_nests_pairs_and_gives_mags():
    d1, d2, r1, r2 = T[100] + 0.3 * DT, T[150], T[200] + 0.5 * DT, T[260]
    rng = np.random.default_rng(9)
    y = 1.0 + rng.normal(0, 0.02, T.size)
    for a, b in ((d1, r2), (d2, r1)):                   # two stars, 40 % each
        y -= 0.4 * np.clip((np.minimum(T + DT / 2, b) - np.maximum(T - DT / 2, a)) / DT, 0, 1)
    fit = steps.fit_steps(T, y)
    rep = steps.event_report(fit, '2026-10-11', m0=10.0, band='G')
    assert [tr['kind'] for tr in rep['transitions']] == ['D', 'D', 'R', 'R']
    assert [(p['D'], p['R']) for p in rep['events']] == [(0, 3), (1, 2)]       # outer, inner
    assert rep['events'][0]['duration_s'] == pytest.approx(r2 - d1, abs=0.1)
    assert rep['transitions'][0]['utc'].startswith('2026-10-11T11:06:')        # 40000 s + 16.7 s
    lv = rep['levels']
    assert lv[0]['mag'] == pytest.approx(10.0, abs=0.01) and lv[2]['mag'] == pytest.approx(11.75, abs=0.1)
    assert 0 < lv[0]['mag_error'] < lv[0]['mag_scatter_per_frame']
    gone = steps.event_report(steps.fit_steps(T, event(T[100], T[200], noise=0.02)), '', 10.0)
    assert gone['levels'][1]['mag'] is None and gone['levels'][1]['fainter_than_mag_3sigma'] > 14
    assert gone['transitions'][0]['utc'] is None


def test_object_name():
    from pystarlight.movie import object_name
    assert object_name({'OBJNAME': '(4337) Arecibo'}) == '(4337) Arecibo'
    assert object_name({'OBJECT': 'Juno'}) == 'Juno'
    assert object_name({'OBJNAME': ''}, 'Arecibo_20261011_042339_1.ravf') == 'Arecibo'
    assert object_name({'OBJNAME': ''}, 'None_20261011_042339_1.ravf') == ''


def test_min_drop_removes_shallow_but_significant_steps():
    y = event(T[100], T[130], depth=0.99, noise=0.01, seed=3)
    y -= 0.3 * np.clip((np.minimum(T + DT / 2, T[400]) - np.maximum(T - DT / 2, T[380])) / DT, 0, 1)
    assert len(steps.fit_steps(T, y).transitions) == 4             # the 30 % dip is 30 sigma
    fit = steps.fit_steps(T, y, min_drop=steps.min_drop_fraction(0.5))   # 0.5 mag = 37 %
    assert [tr.kind for tr in fit.transitions] == ['D', 'R']
    assert fit.transitions[0].time == pytest.approx(T[100], abs=DT)
    assert steps.min_drop_fraction(0) == 0 and steps.min_drop_fraction(2.5) == pytest.approx(0.9)


def test_flashes_are_not_steps_but_the_baseline_between_two_events_is():
    y = event(T[100], T[130], depth=0.99, noise=0.02, seed=4)
    y[300:303] += 0.6                                          # a 3-frame scintillation flash
    fit = steps.fit_steps(T, y)
    assert [tr.kind for tr in fit.transitions] == ['D', 'R']
    assert len(steps.fit_steps(T, y, dips_only=False).transitions) == 4
    two = event(T[100], T[130], depth=0.99, noise=0.02, seed=5) - 0.99 * (
        event(T[300], T[340], depth=1.0, noise=0.0) < 0.5)     # two events, baseline between
    assert [tr.kind for tr in steps.fit_steps(T, two).transitions] == ['D', 'R', 'D', 'R']


def test_a_clear_stretch_before_an_occultation_under_clouds_is_no_flash():
    """Menoetius 2026-01-04 under clouds: the clear baseline before D sits above the typical flux
    (cloud levels pull the median down) and above both neighbours (a cloud level and the bottom).
    The flash rule joined it away and with it the D of a 94 % drop; a flash returns to where it
    came from, this stretch does not."""
    rng = np.random.default_rng(11)
    y = np.full(T.size, 0.8)                                   # under a cloud
    y[150:300] = 1.0                                           # clear
    y[300:360] = 0.05                                          # the occultation
    y[360:] = 0.85                                             # thinner cloud
    y += rng.normal(0, 0.02, T.size)
    kinds = [(tr.kind, tr.index) for tr in steps.fit_steps(T, y).transitions]
    assert ('D', 300) in kinds and ('R', 360) in kinds, kinds


def test_flash_rule_keeps_the_occultation_under_drifting_clouds():
    """Menoetius 2026-01-04 again (2026-12-16): the cloud wander's highest stretch before D rose a
    little more above its neighbours (a cloud level, the bottom) than these differed: taken for a
    flash, and the 95 % drop's D and R were lost."""
    rng = np.random.default_rng(12)
    y = np.full(T.size, 0.17)
    y[:100] = 0.142                                            # cloud
    y[100:250] = 0.276                                         # clearest stretch, up to D
    y[250:290] = 0.012                                         # the occultation
    y[290:] = 0.177
    y += rng.normal(0, 0.02, T.size)
    kinds = [(tr.kind, tr.index) for tr in steps.fit_steps(T, y).transitions]
    assert ('D', 250) in kinds and ('R', 290) in kinds, kinds


def test_flash_right_before_an_occultation_leaves_its_step():
    y = event(T[100], T[130], depth=0.95, noise=0.02, seed=6)
    y[95:100] += 1.5                                           # rises more than the drop is deep
    fit = steps.fit_steps(T, y)
    assert [tr.kind for tr in fit.transitions] == ['D', 'R']
    assert abs(fit.transitions[0].index - 100) <= 1 and abs(fit.transitions[1].index - 130) <= 1


def test_main_event_is_the_deepest():
    ev = [{'drop_fraction': 0.37, 'dnr': 1.5}, {'drop_fraction': 0.94, 'dnr': 5.8}, {'drop_fraction': 0.5}]
    assert steps.main_event(ev) == 1 and steps.main_event([]) == -1
    assert steps.main_event([{'drop_fraction': 0.9, 'dnr': 2}, {'drop_fraction': 0.9, 'dnr': 4}]) == 1


def test_red_noise_rarely_makes_steps():
    rng = np.random.default_rng(6)
    false = 0
    for _ in range(20):
        e = np.zeros(T.size)
        for i in range(1, T.size):                             # AR(1), phi 0.9: slow wander, 11 % rms
            e[i] = 0.9 * e[i - 1] + rng.normal(0, 0.05)
        false += bool(steps.fit_steps(T, 1.0 + e).transitions)
    assert false <= 2                                          # was most curves without the AR(1) errors
    found = sum(len(steps.fit_steps(T, event(T[200], T[215], depth=0.5, noise=0.05, seed=s)).transitions) == 2
                for s in range(10))
    assert found == 10                                         # short real events in white noise stay


def test_single_event_finds_a_short_drop_the_whole_curve_fit_cannot_afford():
    """2001 TS170 (2026-12-01) as a synthetic curve: 3 rows of a total drop at 20 % noise in 2200 rows
    (on the real curve fit_steps' whole-curve threshold missed it); single_event compares the
    strongest dip with simulated noise of the curve (AR(1)) and keeps it."""
    rng = np.random.default_rng(21)
    n, dt = 2200, 0.04
    t = np.arange(n) * dt
    e = np.empty(n)
    e[0] = rng.normal()
    for i in range(1, n):                                       # lag-1 correlation 0.3 as observed
        e[i] = 0.3 * e[i - 1] + math.sqrt(1 - 0.09) * rng.normal()
    y = 1 + 0.2 * e
    y[1500:1503] = 0.2 * e[1500:1503]                            # the star gone for 3 frames
    one = steps.single_event(t, y)
    assert one is not None and [tr.kind for tr in one.transitions] == ['D', 'R']
    assert one.transitions[0].time == pytest.approx(t[1500] - dt / 2, abs=dt)
    assert one.transitions[1].time == pytest.approx(t[1503] - dt / 2, abs=dt)
    assert one.single['fap'] < 0.01 and one.single['width'] == 3
    assert [lv.start for lv in one.levels] == [0, 1500, 1503] and one.levels[-1].stop == n
    rep = steps.event_report(one, date='2026-12-01')
    assert rep['single_event']['width'] == 3 and len(rep['events']) == 1


def test_single_event_keeps_quiet_on_noise():
    rng = np.random.default_rng(22)
    false = 0
    for _ in range(10):
        y = 1 + 0.2 * rng.normal(size=1500)
        false += steps.single_event(np.arange(1500) * 0.04, y, n_sim=100) is not None
    assert false <= 1
