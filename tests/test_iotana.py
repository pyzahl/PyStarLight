"""IOTA North America submission package (iotana.py) after the IOTA-NA instructions rev. 20260717c."""

import json

import numpy as np
import pytest

from pystarlight import iotana
from pystarlight.pipeline import LightCurves


def test_object_and_names():
    assert iotana.parse_object('(140521) 2001 TS170 occ. UCAC4 355-198133') == \
        ('140521', '2001 TS170', 'UCAC4 355-198133')
    assert iotana.parse_object('(3200) Phaethon') == ('3200', 'Phaethon', '')
    assert iotana.parse_object('98765 2000YP70') == ('98765', '2000 YP70', '')
    assert iotana.parse_object('Deneb field') == ('', '', '')
    assert iotana.base_name('2025-08-04', '3200', 'Phaethon', 'David Dunham', True) == \
        '20250804_3200_Phaethon_Dunham_POS'
    assert iotana.base_name('2025-12-31', '98765', '2000 YP70', 'D Dunham', False) == \
        '20251231_98765_2000_YP70_Dunham_NEG'
    assert iotana.base_name('2025-08-04', '3200', 'Phaethon', 'Dunham', True, station=2) == \
        '20250804_3200_Phaethon_Dunham_POS-2'


def test_observers_and_star_conventions():
    assert iotana.observers_text(['David Dunham']) == 'David Dunham'
    assert iotana.observers_text(['Joan Dunham', 'David Dunham']) == 'J Dunham/D Dunham'
    assert iotana.star_entry('UCAC4 355-198133') == ('UCAC4', '355-198133')
    assert iotana.star_entry('TYC 3574-01718-1') == ('TYC', '3574-01718-1')
    assert iotana.star_entry('J123456.7+123456') == ('G-coords hhmmss.s?ddmmss', '123456.7+123456')
    assert iotana.star_entry('G123456.7-123456')[1] == 'G123456.7-123456'      # a G prefix stays
    assert iotana.star_entry('', {'TYC': '1-2-1'}) == ('TYC', '1-2-1')


def _event(positive=True, observers=('Percy Zahl',), site=True):
    ev = {'D_utc': '2026-12-01T03:04:05.123', 'R_utc': '2026-12-01T03:04:07.623',
          'mid_utc': '2026-12-01T03:04:06.373', 'D': 0, 'R': 1, 'duration_s': 2.5, 'dnr': 8.2}
    station = {'format': 'RAVF', 'observers': list(observers),
               'site': {'lat': 40.9, 'lon': -72.9, 'alt_m': 30.0, 'source': 'gps'} if site else
               {'source': 'none'},
               'equipment': {'aperture_mm': 107, 'focal_length_mm': 343, 'telescope_type': 'Refractor',
                             'camera': 'ASTRID', 'sensor': 'IMX296'},
               'timing': {'source': 'GPS', 'exposure_s': 0.1, 'timestamp_reference': 'start'}}
    return {'object': '(140521) 2001 TS170 occ. UCAC4 355-198133',
            'recording': {'date': '2026-12-01', 'station': station,
                          'metadata': {'INSTRUMENT': 'ASTRID', 'INSTRUMENT-GAIN': 16.0,
                                       'FRAME-TIMING-ACCURACY': 4}},
            'step_fit': {'events': [ev] if positive else [], 'frame_interval_s': 0.1,
                         'transitions': [{'sigma_s': 0.01}, {'sigma_s': 0.02}]},
            'prediction': {'prediction': {'mag_drop': 1.4}}}


def test_form_entries_and_checks():
    rows, warn = iotana.form_entries(_event(), {'name': 'Percy Zahl', 'nearest_town': 'Shoreham, NY'})
    f = {name: value for name, value, _ in rows}
    assert f['Positive / Negative / Unsure'] == 'Positive'
    assert f['Asteroid name'] == '2001 TS170' and f['Asteroid number'] == '140521'
    assert f['Star: catalog - format'] == 'UCAC4' and f['Star: number'] == '355-198133'
    assert f['Observing location'] == 'Shoreham, NY'
    assert f['Latitude'].startswith('40 54 00.0 N') and ' W ' in f['Longitude'] + ' '
    assert f['Video format'] == 'ADVS'
    assert f['Timing device'] == 'ASTRID' and f['Timing'] == 'GPS-other linking'
    assert f['Disappearance time'] == '03:04:05.123'
    assert f['Event time'] == '03:04:06'
    assert f['Disappearance accuracy 95.0 %'] == '0.020'
    assert f['Corrected disappearance time'] == f['Disappearance time']
    assert f['Other detector related info'] == 'ASTRID IMX296 Gain 16.0 Exp 0.100s'
    assert 'Predicted mag drop 1.4' in f['Additional comments']
    assert any('PyOTE' in w for w in warn)                  # a positive needs the PyOTE log
    assert not any('location' in w for w in warn)


def test_checks_for_missing_and_special_cases():
    e = _event(observers=('A Smith', 'B Jones'), site=False)
    e['step_fit']['events'][0]['duration_s'] = 0.1          # one frame
    rows, warn = iotana.form_entries(e, {'name': 'Percy Zahl'})
    text = ' '.join(warn)
    assert 'single' in text and 'location' in text and 'latitude' in text
    assert dict((n, v) for n, v, _ in rows)['Observer(s)'] == 'A Smith/B Jones'
    _, warn = iotana.form_entries(e, {'nearest_town': 'Shoreham NY'})
    assert any('", ST"' in w for w in warn) or any('location' in w for w in warn)


def _lc(n=50, refs=5):
    names = ['tgt'] + [f'ref{i}' for i in range(refs)]
    rng = np.random.default_rng(0)
    cols = {}
    for k, nm in enumerate(names):
        sig = 1000.0 + 100 * k + rng.normal(0, 5, n)
        cols[nm] = {'frame': np.arange(n, dtype=float), 'signal': sig, 'sum': sig + 50,
                    'bkavg': np.full(n, 10.0), 'bkstd': np.full(n, 2.0), 'area': np.full(n, 30.0),
                    'maxpx': np.full(n, 900.0), 'xc': np.full(n, 10.0 * k), 'yc': np.full(n, 5.0),
                    'hit_defect': np.zeros(n)}
    times = [f'03:04:{i // 10:02d}.{(i % 10) * 100:03d}0' for i in range(n)]
    return LightCurves(cols, date=['2026-12-01'] * n, time=times,
                       roles={'tgt': 'target', **{f'ref{i}': 'reference' for i in range(refs)}},
                       source='x.ravf', mode='global', frame_info={'radius': np.full(n, 3.0)})


def test_package(tmp_path):
    movie = tmp_path / 'rec.ravf'
    movie.write_bytes(b'')
    fig = tmp_path / 'rec-summary-mag.png'
    fig.write_bytes(b'png')
    log = tmp_path / 'rec.analysis-log.txt'
    log.write_text('log')
    (tmp_path / 'rec.ppsflash.json').write_text(json.dumps({
        'source': 'rec.avi', 'summary': {'flashes_used': 2, 'flashes_found': 2, 'mode': 'stamps',
                                         'offset_median_s': 0.054, 'pulse_s': 0.1},
        'flashes': [{'frames': [3, 5], 'utc_second': '2026-12-01 03:04:01', 'offset_s': 0.054,
                     'edge_error_s': 0.0003, 'used': True, 'note': ''}]}))
    lc = _lc()
    refs = [f'ref{i}' for i in range(5)]
    report = tmp_path / 'rec.report.json'
    report.write_text('{"version": 1}')
    res = iotana.write_package(movie, _event(), lc, 'tgt', refs, [], {'name': 'Percy Zahl'},
                               normalized=np.ones(50), figure=fig, log=log, report=report)
    base = '20261201_140521_2001_TS170_Zahl_POS'
    assert res['base'] == base
    folder = tmp_path / base
    names = set(p.name for p in folder.iterdir())
    for suffix in ('.json', '.csv', '_normalized.csv', '_Light-curve-Target-and-Composite.png', '_Notes.txt',
                   '_flash-tag.txt', '_PyStarLight_log.txt', '_form-entries.txt'):
        assert base + suffix in names
    text = (folder / f'{base}.csv').read_text().splitlines()
    assert 'PyMovie' in text[0]
    header = next(ln for ln in text if ln.startswith('FrameNum')).split(',')
    signals = [h for h in header if h.startswith('signal-')]
    assert signals == ['signal-Target', 'signal-Comparison1', 'signal-Comparison2', 'signal-Comparison3']
    rows = text[text.index(next(ln for ln in text if ln.startswith('FrameNum'))) + 1:]
    assert len(rows) == 50 and all(r.split(',')[1].startswith('[03:04:') for r in rows)
    norm = (folder / f'{base}_normalized.csv').read_text().splitlines()
    first = norm[norm.index(next(ln for ln in norm if ln.startswith('FrameNum'))) + 1].split(',')
    assert float(first[2]) == pytest.approx(np.median(lc['tgt']['signal']), abs=0.01)
    entries = (folder / f'{base}_form-entries.txt').read_text()
    assert 'not for upload' in entries and f'{base}.json   the report' in entries
    assert f'{base}_pyote_log.txt' in entries
    assert '5 reference stars' in (folder / f'{base}_Notes.txt').read_text()
    assert '2026-12-01 03:04:01' in (folder / f'{base}_flash-tag.txt').read_text()
