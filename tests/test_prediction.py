"""PySyzygos prediction of a recording: favorites.csv / API layout, matching, observed vs predicted."""

import csv
import json
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from pystarlight import plot, prediction, steps
from test_viewer import movie, no_local_solver  # noqa: F401  (fixtures)

DT = 0.1
T = 9000.0 + np.arange(400) * DT                # seconds since midnight: 02:30:00 on


def event(d, r, depth, noise=0.01, seed=0):
    rng = np.random.default_rng(seed)
    frac = np.clip((np.minimum(T + DT / 2, r) - np.maximum(T - DT / 2, d)) / DT, 0, 1)
    return 1.0 - depth * frac + rng.normal(0, noise, T.size)


def row(**kw):
    r = {'key': '476_20261130T0230', 'status': 'planned', 'target_id': '476', 'target_name': '476 Hedwig',
         'best_utc': '2026-11-30T02:30:15.000', 'mag': '11.0', 'm_ast': '', 'm_combined': '',
         'mag_drop': '1.5', 'mag_drop_blended': '', 'duration_s': '3.0', 'max_duration_s': '3.4',
         'star': '123456789', 'star_ucac4': '442-124351', 'star_tyc': '', 'star_hip': '', 'p_site': '0.6',
         'site': 'Home-Deck'}
    r.update(kw)
    return r


def write_csv(path, rows):
    with open(path, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def utc(s):
    return datetime(2026, 11, 30, tzinfo=timezone.utc) + timedelta(seconds=s)


def test_depth_gives_drop_in_percent_and_mag():
    fit = steps.fit_steps(T, event(T[100] + 0.04, T[130] + 0.05, 0.75))
    dp = steps.depth(fit, 0, 1, m0=11.0)
    assert dp['drop_fraction'] == pytest.approx(0.75, abs=0.01)
    assert dp['delta_mag'] == pytest.approx(2.5 * np.log10(4), abs=0.03) and not dp['limit']
    assert dp['baseline_mag'] == pytest.approx(11.0, abs=0.01) and 0 < dp['delta_mag_error'] < 0.02
    gone = steps.fit_steps(T, event(T[100], T[130], 1.0))
    dp = steps.depth(gone, 0, 1, m0=11.0)
    assert dp['limit'] and dp['drop_fraction'] > 0.95 and dp['delta_mag'] > 4      # lower bounds
    rep = steps.event_report(gone, '2026-11-30', 11.0, 'G')
    ev = rep['events'][0]
    assert ev['depth_is_limit'] and ev['mid_utc'].startswith('2026-11-30T02:30:11.')
    assert rep['transitions'][0]['delta_mag_is_limit'] and rep['transitions'][0]['mag_after'] > 15
    text = plot._event_text(gone, 0, 11.0, 'G')
    assert text.startswith('D 02:30:10.0') and 'drop ≥99 %' in text and 'to G >1' in text
    assert ev['dnr'] == pytest.approx(1 / 0.01, rel=0.2) and rep['transitions'][0]['dnr'] > 50
    assert text.endswith(f'DNR {steps.dnr(gone, 0):.1f}')
    assert 'rise' in plot._event_text(gone, 1, 11.0, 'G')


def test_rows_fill_the_magnitudes_and_match_asteroid_star_time():
    p = prediction.from_csv_row(row())
    assert p['drop_fraction'] == pytest.approx(1 - 10 ** -0.6)
    assert p['asteroid_mag'] == pytest.approx(11 + 2.5 * np.log10(10 ** 0.6 - 1))
    assert p['combined_mag'] == pytest.approx(-2.5 * np.log10(10 ** -4.4 + 10 ** (-0.4 * p['asteroid_mag'])))
    assert p['combined_mag'] + p['mag_drop'] == pytest.approx(p['asteroid_mag'])
    api = prediction.from_api({'key': 'k', 'utc': '2026-11-30T02:30:15', 'mag_drop': 1.5,
                               'target': {'id': '476', 'name': '476 Hedwig'},
                               'star': {'name': 'UCAC4 442-124351', 'mag_g': 11.0, 'gaia_dr3': '123'}})
    assert api['combined_mag'] == pytest.approx(p['combined_mag'])
    other = prediction.from_csv_row(row(key='o', target_id='1', target_name='1 Ceres', star_ucac4='1-1',
                                        star='9', best_utc='2026-11-30T02:31:00'))
    first, last = utc(9000), utc(9040)
    assert prediction.match([other, p], '(476) Hedwig', (), first, last)['key'] == p['key']
    hit = prediction.match([other, p], '', ['UCAC4 442-124351'], first, last)
    assert hit['key'] == p['key'] and hit['matched_by'] == 'star'
    assert prediction.match([other, p], '', (), first, last)['matched_by'] == 'time'
    assert prediction.match([other], '(476) Hedwig', (), first, last) is None


def test_lookup_reads_the_local_csv_and_compare(tmp_path):
    path = tmp_path / 'favorites.csv'
    write_csv(path, [row(), row(key='late', best_utc='2026-12-01T02:30:15')])
    cfg = {'prediction': {'favorites_csv': str(path)}}
    p = prediction.lookup(cfg, '(476) Hedwig', (), utc(9000), utc(9040))
    assert p['key'] == '476_20261130T0230' and p['source'] == str(path)
    fit = steps.fit_steps(T, event(T[100] + 0.04, T[130] + 0.05, 0.75))
    cmp = prediction.compare(p, steps.event_report(fit, '2026-11-30', 11.0, 'G'))
    oc = cmp['observed_minus_predicted']
    assert oc['time_s'] == pytest.approx((T[100] + T[130]) / 2 + 0.045 - 9015, abs=0.05)
    assert oc['duration_s'] == pytest.approx(0, abs=0.05)
    assert oc['mag_drop'] == pytest.approx(2.5 * np.log10(4) - 1.5, abs=0.03)
    assert oc['baseline_mag'] == pytest.approx(11.0 - p['combined_mag'], abs=0.02)
    lines = prediction.describe(cmp)
    assert lines[0].startswith('PySyzygos 476_20261130T0230: 02:30:15.00 UTC, 3.00 s (max 3.40)')
    assert 'drop 1.50 mag (75 %)' in lines[0]
    assert 'O-C -3.4' in lines[1] and 'drop 1.51 mag (75 %)' in lines[1]
    json.dumps(cmp)
    miss = prediction.compare(p, steps.event_report(steps.fit_steps(T, event(0, 0, 0)), '2026-11-30'))
    assert miss['observed'] is None and prediction.describe(miss)[1] == 'observed: no event'
    assert prediction.lookup({}, '(476) Hedwig', (), utc(9000), utc(9040)) is None     # nothing here


def test_viewer_shows_and_writes_the_prediction(movie, tmp_path):  # noqa: F811
    from test_viewer import _viewer_with_event
    v = _viewer_with_event(movie, [(10.03, 12.37, 1.0)])
    lc = v._lc
    date = next(d for d in lc.date if d)
    mid = float(np.nanmin(plot.seconds(lc))) + 11.2
    day = datetime.fromisoformat(date).replace(tzinfo=timezone.utc)
    when = (day + timedelta(seconds=mid)).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3]
    path = tmp_path / 'favorites.csv'
    write_csv(path, [row(best_utc=when, duration_s='2.3', mag_drop='3.0')])
    v.cfg['prediction'] = {'enabled': True, 'favorites_csv': str(path)}
    v.cfg['analysis']['step_min_drop_predicted'] = 0.0     # keep the synthetic step fit (no refit)
    v._prediction_state = ''
    v.start_prediction()
    v.finish_jobs()
    assert v._prediction['matched_by'] == 'time'
    assert 'PySyzygos 476_20261130T0230' in v.job_status.get_text()
    ev = json.loads(movie.with_suffix('.event.json').read_text())
    oc = ev['prediction']['observed_minus_predicted']
    assert abs(oc['time_s']) < 0.1 and abs(oc['duration_s']) < 0.1
    assert ev['step_fit']['events'][0]['depth_is_limit'] is not None
    assert ev['prediction']['observed']['dnr'] > 10
    v.cfg['diffraction'].update(mode='on', distance_au=2.33, shadow_speed_km_s=5.0, mc_trials=0)
    v.start_diffraction()
    v.finish_jobs()
    table = '\n'.join(t.get_text() for ax in v._diffraction_fig.axes for t in ax.texts)
    assert 'DNR' in table and 'level' in table and 'PySyzygos 476_20261130T0230' in table


def test_step_min_drop_from_config_and_prediction():
    from types import SimpleNamespace

    from pystarlight.viewer import Viewer
    v = SimpleNamespace(cfg={'analysis': {'step_min_drop_mag': 0.5, 'step_min_drop_predicted': 0.5}},
                        _prediction=None)
    assert Viewer.step_min_drop(v) == pytest.approx(steps.min_drop_fraction(0.5))
    v._prediction = prediction.from_csv_row(row(mag_drop='13.0'))     # a bright star: 13 mag predicted
    assert Viewer.step_min_drop(v) == pytest.approx(0.5, abs=1e-4)    # half the flux, not 6.5 mag
    v._prediction = prediction.from_csv_row(row(mag_drop='0.3'))
    assert Viewer.step_min_drop(v) == pytest.approx(steps.min_drop_fraction(0.5))   # config wins
