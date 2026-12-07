"""doublestar: D / R labels of double (or twice occulted) stars on step fits of simulated curves."""

import numpy as np
import pytest

from pystarlight import doublestar as ds
from pystarlight import steps


def curve(events, shares, n=400, dt=0.1, noise=0.03, seed=1):
    """Flux 1 minus each star's share while it is hidden; events (D, R) in s per star."""
    rng = np.random.default_rng(seed)
    t = np.arange(n) * dt
    y = np.ones(n)
    for (d, r), s in zip(events, shares):
        y -= s * ((t >= d) & (t < r))
    return t, y + rng.normal(0, noise, n)


def fit_of(events, shares, **kw):
    return steps.fit_steps(*curve(events, shares, **kw))


@pytest.mark.parametrize('events, order', [      # the 62 % star's (D, R) first, then the 38 % star's
    ([(5, 10), (20, 26)], 'D1 R1 D2 R2'),       # isolated
    ([(5, 15), (8, 20)], 'D1 D2 R1 R2'),        # first in, first out
    ([(5, 25), (10, 18)], 'D1 D2 R2 R1'),       # nested
    ([(8, 15), (5, 20)], 'D1 D2 R2 R1'),        # the fainter star first (star 1 in time), nested
    ([(10, 22), (5, 18)], 'D1 D2 R1 R2'),
    ([(20, 26), (5, 10)], 'D1 R1 D2 R2'),
])
def test_every_order(events, order):
    """Stars numbered in time: star 1 disappears first, whichever is brighter."""
    lab = ds.label(fit_of(events, [0.62, 0.38]))
    assert lab.order == order
    assert lab.n_stars == 2 and not lab.ambiguous and lab.consistent
    first = (0.62, 0.38) if events[0][0] < events[1][0] else (0.38, 0.62)
    assert lab.shares == pytest.approx(list(first), abs=0.03)


def test_equal_stars_are_ambiguous_until_a_lead_hint():
    fit = fit_of([(5, 15), (8, 20)], [0.5, 0.5])
    lab = ds.label(fit)
    assert lab.ambiguous and lab.alternatives
    assert {lab.order, lab.alternatives[0]['order']} == {'D1 D2 R1 R2', 'D1 D2 R2 R1'}
    assert any('equally bright' in n for n in lab.notes)
    # the catalogue's separation along the motion: the stars' mid times 4 s apart (overlapping),
    # or 1 s (nested)
    assert ds.label(fit, ds.Hints(share=0.5, lead_s=4.0, lead_sigma=0.5)).order == 'D1 D2 R1 R2'
    nested = ds.label(fit, ds.Hints(share=0.5, lead_s=1.0, lead_sigma=0.5))
    assert [lab[0] for lab in nested.labels] == ['D', 'D', 'R', 'R']
    assert nested.events()[0][2] == nested.events()[1][2] or nested.labels[0][1] == nested.labels[3][1]


def test_one_star_twice_and_a_known_double_with_one_star_hidden():
    lab = ds.label(fit_of([(5, 10), (20, 26)], [0.8, 0.8]))
    assert lab.order == 'D1 R1 D1 R1' and lab.n_stars == 1
    assert any('satellite' in n for n in lab.notes)
    hint = ds.Hints.from_pair(delta_mag=0.53)           # star 1 63 %, star 2 37 % of the light
    lab = ds.label(fit_of([(5, 10)], [0.38]), hint)
    assert lab.order == 'D1 R1' and lab.source == 'hints'
    assert any('fainter star (catalogue B)' in n for n in lab.notes)
    assert any('brighter star (catalogue A)' in n for n in ds.label(fit_of([(5, 10)], [0.62]), hint).notes)


def test_order_by_hand():
    fit = fit_of([(5, 15), (8, 20)], [0.5, 0.5])
    lab = ds.label(fit, ds.Hints(order='D1-D2-R2-R1'))
    assert lab.order == 'D1 D2 R2 R1' and lab.source == 'user' and lab.probability == 1
    assert ds.parse_order('DA DB RB RA') == [('D', 1), ('D', 2), ('R', 2), ('R', 1)]
    with pytest.raises(ValueError):
        ds.label(fit, ds.Hints(order='D1 R1 D2 R2'))     # the fit has D D R R
    with pytest.raises(ValueError):
        ds.label(fit, ds.Hints(order='D1 D2 R1 R1'))
    with pytest.raises(ValueError):
        ds.parse_order('first star in')


def test_steps_that_are_no_pair_of_stars():
    lab = ds.label(fit_of([(5, 9), (20, 26)], [0.37, 0.94]))    # a cloud dip, then the event
    assert not lab.consistent
    lab = ds.label(fit_of([(5, 9), (20, 26)], [0.3, 0.6]))      # cannot be told: said so
    assert lab.consistent and any('clouds' in n for n in lab.notes)
    assert ds.label(fit_of([(5, 10)], [0.9])) is not None       # plain D R: one star
    assert ds.label(steps.fit_steps(*curve([], []))) is None


def test_hints_from_a_pair():
    h = ds.Hints.from_pair(delta_mag=0.0, sep_mas=10, pa_deg=250, distance_au=2.0, speed_km_s=10,
                           motion_pa_deg=250)
    assert h.share == pytest.approx(0.5)
    assert h.lead_s == pytest.approx(10 * 2.0 * ds.AU_KM * ds.MAS / 10)     # along the motion: later
    side = ds.Hints.from_pair(sep_mas=10, pa_deg=340, distance_au=2.0, speed_km_s=10, motion_pa_deg=250)
    assert abs(side.lead_s) < 1e-9 and side.share is None
    d = ds.Hints.from_dict({'order': 'D1 R1', 'share': 0.3, 'source': 'WDS'})
    assert d.share == pytest.approx(0.7) and d.order == 'D1 R1' and d.double


def test_event_report_json_report_and_diffraction_use_the_labels():
    from pystarlight import diffraction as dif
    from pystarlight import json_report
    fit = fit_of([(5, 15), (8, 20)], [0.62, 0.38])
    fit.stars = ds.label(fit)
    assert fit.describe().startswith('D1 at')
    rep = steps.event_report(fit, '2026-12-06')
    assert [x['label'] for x in rep['transitions']] == ['D1', 'D2', 'R1', 'R2']
    pairs = [(e['D_label'], e['R_label'], e['star']) for e in rep['events']]
    assert pairs == [('D1', 'R1', 1), ('D2', 'R2', 2)]
    assert rep['events'][1]['star_share_of_baseline'] == pytest.approx(0.38, abs=0.03)
    assert rep['star_labels']['order'] == 'D1 D2 R1 R2'
    out = json_report.build({'step_fit': rep, 'recording': {}}, {})
    assert [e['secondStar'] for e in out['reportData']['events']] == [False, True]
    dfit = dif.from_steps(fit, distance_au=2.0, v_perp=10.0)
    for name, want in (('D1', 5), ('R1', 15), ('D2', 8), ('R2', 20)):
        assert dfit.times[name][0] == pytest.approx(want, abs=0.15)
    assert dfit.flux_ratio[0] == pytest.approx(0.62, abs=0.05)


def exposed(order, shares, section=(3, 4), noise=0.02, seed=0, n=220):
    """Frames integrating the light over their exposure (a step inside a frame: a partial frame),
    the steps `section` frames apart from a random sub-frame start."""
    rng = np.random.default_rng(seed)
    toks = order.split()
    t0 = 90 + rng.random()
    times = np.concatenate([[t0], t0 + np.cumsum(rng.integers(section[0], section[1] + 1, len(toks) - 1))])
    edges = np.arange(n + 1, dtype=float)
    y = np.ones(n)
    for star in (1, 2):
        ts = [tm for tok, tm in zip(toks, times) if tok[1] == str(star)]
        for d, r in zip(ts[::2], ts[1::2]):
            y -= shares[star - 1] * np.clip(np.minimum(edges[1:], r) - np.maximum(edges[:-1], d), 0, 1)
    return np.arange(n) + 0.5, y + rng.normal(0, noise, n), times


def in_time(order):
    """'D2 D1 R1 R2' -> 'D1 D2 R2 R1': the stars renumbered by their first D."""
    first = list(dict.fromkeys(tok[1] for tok in order.split()))
    return ' '.join(tok[0] + str(first.index(tok[1]) + 1) for tok in order.split())


@pytest.mark.parametrize('order', ['D1 R1 D2 R2', 'D1 D2 R1 R2', 'D1 D2 R2 R1', 'D2 D1 R1 R2', 'D2 R2 D1 R1'])
def test_sections_of_three_to_four_frames(order):
    """A level of 3-4 frames between two steps, partial frames at both ends, is a level of its own
    (steps._plateau, significance and timing from the levels' cores) and labelled."""
    for seed in range(5):
        t, y, times = exposed(order, (0.62, 0.38), seed=seed)
        fit = steps.fit_steps(t, y)
        assert [tr.time for tr in fit.transitions] == pytest.approx(list(times), abs=0.3)
        lab = ds.label(fit)
        assert lab.order == in_time(order) and not lab.ambiguous


def test_a_double_stars_staircase_is_no_cloud():
    """Fringilla 2025-01-16 (CZ-Data): D1 D2 R2 R1, 3.6 s / 2.8 s / 3.8 s apart at 75 ms, all four
    steps were left out as clouds: two D's in a row were judged as one staircase against a single
    sharp step, and a 6 s ramp fitted better. The staircase of their own sharp steps is the
    comparison (steps.ramp)."""
    from pystarlight import clouds
    t, y, times = exposed('D1 D2 R2 R1', (0.36, 0.34), section=(37, 51), noise=0.08, seed=3, n=900)
    rng = np.random.default_rng(9)
    signals = {'target': 1000 * y, **{f'ref{k}': 1000 + rng.normal(0, 20, t.size) for k in range(3)}}
    fit = steps.fit_steps(t, y)
    assert len(fit.transitions) == 4
    for i in range(4):
        assert steps.ramp(fit, i, 1.0)[1] < 9
    kept = clouds.check_steps(fit, t, signals, ['ref0', 'ref1', 'ref2'])
    assert len(kept.transitions) == 4 and not kept.rejected
