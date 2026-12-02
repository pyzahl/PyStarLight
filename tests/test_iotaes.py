"""IOTA-ES report form from an event.json record (iotaes.report_text)."""

import pytest

from pystarlight import iotaes


def record(observers=('Carsten Ziolek',), events=True, prediction=False):
    """An event.json record shaped as the viewer writes it (the Hedwig values, trimmed)."""
    rec = {
        'software': 'PyStarLight 9.9.9',
        'object': '(476) Hedwig occ. UCAC4 442-124351',
        'target': {'name': 'UCAC4 442-124351', 'gmag': 14.569,
                   'ids': {'UCAC4': 'UCAC4 442-124351', 'Gaia DR3': 'Gaia DR3 2685893262099470464'}},
        'references': [{}, {}, {}],
        'photometry': {'choice': {'method': 'aperture'}},
        'recording': {
            'date': '2026-09-19',
            'metadata': {'WIDTH': '816', 'HEIGHT': '620', 'BINNING-X': '2', 'BINNING-Y': '2'},
            'station': {'format': 'ADV', 'recorder': 'DvtiCamControl 5.9.0-87',
                        'site': {'lat': 46.9925236, 'lon': 9.6401509, 'alt_m': 969.4},
                        'observers': list(observers),
                        'equipment': {'camera': 'DVTI+CAM', 'serial': '43', 'sensor': 'IMX430'},
                        'timing': {'exposure_s': 1.0, 'camera_delay_s': 0.0, 'source': 'GPS',
                                   'timestamp_reference': 'start'}}},
        'step_fit': {
            'band': 'G', 'frame_interval_s': 1.0,
            'searched_start_utc': '2026-09-19T18:55:58.9020Z',
            'searched_end_utc': '2026-09-19T18:56:58.9060Z',
            'levels': [{'flux': 0.340075, 'flux_scatter': 0.011256}],
            'transitions': [{'kind': 'D', 'sigma_s': 0.5766}, {'kind': 'R', 'sigma_s': 0.7423}],
            'events': [{'D': 0, 'R': 1, 'D_utc': '2026-09-19T18:56:17.6535Z',
                        'R_utc': '2026-09-19T18:56:30.3043Z', 'mid_utc': '2026-09-19T18:56:23.9789Z',
                        'duration_s': 12.6507, 'duration_sigma_s': 0.94,
                        'drop_fraction': 0.1002, 'delta_mag': 0.115, 'baseline_mag': 12.013,
                        'bottom_mag': 12.128, 'dnr': 2.5}] if events else []},
    }
    if prediction:
        rec['prediction'] = {'prediction': {'utc': '2026-09-19T18:56:29Z', 'duration_s': 21.8, 'chance': 1.0,
                                            'mag_drop': 0.2, 'combined_mag': 12.4, 'source': 'favorites'}}
    return rec


def fields(text):
    out = {}
    for line in text.splitlines():
        if ': ' in line and line.startswith('#'):
            k, v = line[1:].split(': ', 1)
            out.setdefault(k, v)
    return out


def test_layout_and_event():
    f = fields(iotaes.report_text(record()))
    assert iotaes.report_text(record()).startswith('#IOTA-ES ASTEROIDAL OCCULTATION - REPORT FORM 2.04 - '
                                                   'PyStarLight')
    assert f['Occultation'] == 'POSITIVE'
    assert (f['STAR'], f['ASTEROID'], f['Nr']) == ('UCAC4 442-124351', 'Hedwig', '476')
    assert f['D'] == 'D18:56:17.654' and f['R'] == 'R18:56:30.304'      # rounded, not cut
    assert f['Acc_D'] == '1.130' and f['Acc_R'] == '1.455'              # 0.95: 1.96 sigma
    assert f['Duration'] == '12.651' and f['Exp_Time'] == '1.000'
    assert (f['StartObs'], f['EndObs']) == ('18:55:58.902', '18:56:58.906')
    assert f['Latitude'] == '+46 59 33.085' and f['Longitude'] == '+009 38 24.543'
    assert f['Timesource'] == 'a' and f['Camera'] == 'DVTI+CAM, serial 43'
    assert f['Comments'] == 'Baseline SNR: 30.2' and f['Signal/Noise'] == '2.5'
    assert f['CameraWidthHeight'] == '816x620' and f['CameraBinning'] == '2x2'
    assert f['ErrorInTime'].strip() == '+/- 1.455 s'
    assert 'start of exposure' in f['ExtraComments'] and '1 sigma: D 0.577 s' in f['ExtraComments']
    assert f['Prediction'] == 'no' and f['DATE'] == '19 Sep 2026, 18:56:23'


def test_one_sigma_on_request():
    f = fields(iotaes.report_text(record(), acc_ci=0.6827))
    assert float(f['Acc_D']) == pytest.approx(0.577, abs=0.001)


def test_config_station_only_for_own_recordings():
    me = {'name': 'Carsten Ziolek', 'email': 'c@example.org', 'station': 'SWD', 'telescope_type': 'SCT',
          'aperture_mm': 356, 'focal_length_mm': 1564, 'observing_method': 'a'}
    f = fields(iotaes.report_text(record(), me))
    assert (f['E-mail'], f['Observatory'], f['Telescope'], f['Aperture'], f['FocalLength']) == \
        ('c@example.org', 'SWD', '3', '35.6', '156.4')
    assert f['ObservingMethod'] == 'a' and f['TelescopeType'] == 'SCT'
    other = fields(iotaes.report_text(record(), {**me, 'name': 'Somebody Else'}))
    assert other['E-mail'] == '' and other['Observatory'] == '' and other['Observer1'] == 'Carsten Ziolek'
    assert other['ObservingMethod'] == 'a'                             # the default: video
    unnamed = fields(iotaes.report_text(record(observers=()), me))     # the recording names nobody: ours
    assert unnamed['Observer1'] == 'Carsten Ziolek' and unnamed['E-mail'] == 'c@example.org'


def test_negative_and_prediction():
    f = fields(iotaes.report_text(record(events=False, prediction=True)))
    assert f['Occultation'] == 'NEGATIVE' and f['D'] == '' and f['Acc_D'] == ''
    assert f['PREDICTTIME'] == '19 Sep 2026, 18:56:29' and f['DATE'] == '19 Sep 2026, 18:56:29'
    assert f['Prediction'] == 'yes' and f['ProbabilityPercent'] == '100.0'   # a fraction -> percent
    assert f['PredictedDurationSec'] == '21.8' and f['DeltaMag'] == '0.2'


def test_time_source_default():
    rec = record()
    del rec['recording']['station']['timing']['source']                # a DVTI file: none recorded
    f = fields(iotaes.report_text(rec))
    assert f['Timesource'] == 'a' and f['TimeSource'] == 'GPS' and 'GPS: assumed' in f['ExtraComments']
    f = fields(iotaes.report_text(rec, time_source_default=''))
    assert f['Timesource'] == '' and 'assumed' not in f['ExtraComments']
    assert fields(iotaes.report_text(record()))['ExtraComments'].count('assumed') == 0


def test_the_main_event_is_reported():
    rec = record()
    fit = rec['step_fit']
    fit['transitions'] = [{'kind': 'D', 'sigma_s': 0.5}, {'kind': 'R', 'sigma_s': 0.1}] + fit['transitions']
    cloud = {'D': 0, 'R': 1, 'D_utc': '2026-09-19T18:56:01.0Z', 'R_utc': '2026-09-19T18:56:05.0Z',
             'duration_s': 4.0, 'drop_fraction': 0.04, 'dnr': 1.2}          # a shallow dip first
    fit['events'] = [cloud, {**fit['events'][0], 'D': 2, 'R': 3}]
    f = fields(iotaes.report_text(rec))
    assert f['D'] == 'D18:56:17.654' and f['Acc_D'] == '1.130' and 'the deepest' in f['ExtraComments']


def test_write(tmp_path):
    p = iotaes.write_report(iotaes.report_path(tmp_path / 'clip.adv'), record())
    assert p.name == 'clip.report.txt' and p.read_text(encoding='utf-8').count('\n#') > 90
