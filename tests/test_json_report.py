"""Tangra JSON report (format version 1) and the analysis log from an event.json record
(json_report), and sending them to PySyzygos (report_push.push_report)."""

import copy
import email
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from pystarlight import json_report as jr
from pystarlight import report_push

EVENT = {
    'software': 'PyStarLight 9.9.9', 'movie': 'clip.adv', 'object': '(476) Hedwig occ. UCAC4 442-124351',
    'target': {'aperture': 'target', 'name': 'UCAC4 442-124351', 'gmag': 14.569},
    'references': [{'aperture': 'ref1'}, {'aperture': 'ref2'}], 'checks': [{'aperture': 'chk'}],
    'light_curve': {'pyote_csv': 'clip.csv'},
    'photometry': {'choice': {'method': 'aperture',
                              'reference_scatter': {'aperture': 0.032, 'optimal': 0.049}}},
    'recording': {
        'date': '2026-09-19', 'first_utc': '18:55:59.402', 'last_utc': '18:56:58.406', 'rows': 60,
        'metadata': {'OBJNAME': '(476) Hedwig occ. UCAC4 442-124351', 'OBSERVER': 'Carsten Ziolek'},
        'station': {'format': 'ADV', 'recorder': 'DvtiCamControl 5.9.0-87',
                    'site': {'lat': 46.9925236, 'lon': 9.6401509, 'alt_m': 969.4, 'source': 'recorder'},
                    'observers': ['Carsten Ziolek'],
                    'equipment': {'camera': 'DVTI+CAM', 'serial': '43', 'sensor': 'Sony IMX430LLJ-C'},
                    'timing': {'exposure_s': 1.0, 'camera_delay_s': 0.0}}},
    'step_fit': {
        'band': 'G', 'frame_interval_s': 1.0,
        'searched_start_utc': '2026-09-19T18:55:58.9020Z', 'searched_end_utc': '2026-09-19T18:56:58.9060Z',
        'levels': [{'flux': 0.34, 'flux_scatter': 0.011}],
        'transitions': [{'kind': 'D', 'utc': '2026-09-19T18:56:17.6535Z', 'sigma_s': 0.5766},
                        {'kind': 'R', 'utc': '2026-09-19T18:56:30.3043Z', 'sigma_s': 0.0001}],
        'events': [{'D': 0, 'R': 1, 'D_utc': '2026-09-19T18:56:17.6535Z',
                    'R_utc': '2026-09-19T18:56:30.3043Z', 'duration_s': 12.65,
                    'drop_fraction': 0.1, 'delta_mag': 0.115, 'dnr': 2.5}]},
}
INFO = {'points': 60, 'frames_from': 0, 'frames_to': 59, 'whole': True, 'comparison_stars': 3,
        'time_base_ok': True, 'from_overlay': False, 'timing_summary': '60 rows; no problems found'}


def test_report_data_from_the_recording_and_the_fit():
    r = jr.build(EVENT, INFO)
    rd, od = r['reportData'], r['optionalData']
    assert rd['formatVersion'] == 1 and rd['result'] == 'Positive' and rd['event']['date'] == '2026-09-19'
    assert rd['event']['predictedTimeAtSiteUtc'] is None                  # PySyzygos' part
    assert rd['asteroid'] == {'number': 476, 'name': 'Hedwig'}
    assert rd['star'] == {'catalogue': 'UCAC4', 'number': '442-124351'}
    assert rd['observers'] == {'names': ['Carsten Ziolek'], 'moreThanListed': False}
    assert rd['site']['latitude'] == pytest.approx(46.9925236) and rd['site']['altitudeMetres'] == 969.4
    assert rd['site']['location'] is None and rd['site']['datum'] is None   # recorder site: datum unknown
    assert rd['telescope'] is None and rd['conditions'] is None and rd['comments'] is None
    assert rd['timing'] == {'method': 'VideoFrameAnalysis', 'source': 'GpsTimeInserted', 'device': 'GPS'}
    assert 'assumed' in od['pyStarLight']['timeSource']                # not in the file: the default
    plain = jr.build(EVENT, INFO, time_source_default='')['reportData']['timing']
    assert plain == {'method': 'VideoFrameAnalysis', 'source': None, 'device': None}
    ntp = jr.build(EVENT, INFO, time_source_default='NTP')['reportData']['timing']
    assert (ntp['source'], ntp['device']) == ('Other', 'Computer NTP')
    ev = rd['events'][0]
    assert ev['secondStar'] is False and ev['snr'] == 2.5
    assert ev['d'] == {'timeUtc': '2026-09-19T18:56:17.6535Z', 'errorSeconds': 0.577}
    assert ev['r']['errorSeconds'] == 0.001                                 # at least 1 ms
    assert od['generator'] == {'application': 'PyStarLight', 'version': '9.9.9'}
    assert od['equipment'] == {'camera': 'Other - List in Comments', 'cameraModelForDelays': 'DVTI+CAM'}
    t = od['timing']
    assert (t['instrumentalDelays'], t['videoSystem'], t['videoFileFormat'], t['shutter']) == \
        ('NotRequired', 'Digital', 'ADV', 'Global')
    assert t['embeddedTimestamps'] is True and t['reliableTimeBase'] is True and t['exposureSeconds'] == 1.0
    assert od['recording'] == {'startUtc': '2026-09-19T18:55:58.902Z', 'endUtc': '2026-09-19T18:56:58.906Z'}
    assert od['lightCurve'] == {'file': 'clip.csv', 'points': 60, 'framesFrom': None, 'framesTo': None,
                                'comparisonStars': 3}
    assert 'prediction' not in od
    flat = json.dumps(od)                   # no reportData value repeated in optionalData
    assert 'Hedwig' not in flat and '442-124351' not in flat and 'Carsten' not in flat
    assert 'site.location' in jr.missing(r) and 'asteroid.name' not in jr.missing(r)


def test_delay_gps_negative_and_parts():
    ev = copy.deepcopy(EVENT)
    st = ev['recording']['station']
    st['timing'].update(camera_delay_s=0.032, source='GPS')
    st['site']['source'] = 'GPS'
    st['equipment']['aperture_mm'] = 356
    r = jr.build(ev, {**INFO, 'whole': False, 'frames_from': 100, 'frames_to': 159})
    rd, od = r['reportData'], r['optionalData']
    assert rd['events'][0]['d']['timeUtc'] == '2026-09-19T18:56:17.6215Z'     # the delay subtracted
    assert od['timing']['instrumentalDelays'] == 'AcquisitionDelayApplied'
    assert od['timing']['acquisitionDelayMs'] == 32.0
    assert rd['timing']['source'] == 'GpsTimeInserted' and rd['timing']['device'] == 'GPS'
    assert 'timeSource' not in od['pyStarLight']                       # from the recording
    assert rd['site']['datum'] == 'WGS84' and rd['telescope'] == {'apertureCm': 35.6, 'type': None}
    assert (od['lightCurve']['framesFrom'], od['lightCurve']['framesTo']) == (100, 159)
    st['timing']['delay_applied'] = True
    assert jr.build(ev)['optionalData']['timing']['instrumentalDelays'] == 'AppliedToLightCurve'
    del st['timing']['camera_delay_s']
    assert jr.build(ev)['optionalData']['timing']['instrumentalDelays'] == 'Unknown'
    ev['step_fit']['events'] = []
    miss = jr.build(ev, INFO)
    assert miss['reportData']['result'] == 'Negative' and miss['reportData']['events'] == []
    assert miss['optionalData']['lightCurve'] == {'file': None, 'points': None, 'framesFrom': None,
                                                  'framesTo': None, 'comparisonStars': 3}


def test_main_event_first():
    ev = copy.deepcopy(EVENT)
    fit = ev['step_fit']
    fit['transitions'] = [{'kind': 'D', 'sigma_s': 0.5}, {'kind': 'R', 'sigma_s': 0.1}] + fit['transitions']
    cloud = {'D': 0, 'R': 1, 'D_utc': '2026-09-19T18:56:01.0Z', 'R_utc': '2026-09-19T18:56:05.0Z',
             'drop_fraction': 0.04, 'dnr': 1.2}
    fit['events'] = [cloud, {**fit['events'][0], 'D': 2, 'R': 3}]
    rd = jr.build(ev, INFO)['reportData']
    assert [e['d']['timeUtc'][11:19] for e in rd['events']] == ['18:56:17', '18:56:01']
    assert rd['events'][0]['d']['errorSeconds'] == 0.577 and rd['events'][1]['d']['errorSeconds'] == 0.5


def test_names():
    assert jr.parse_asteroid('1999 CO5 occ. TYC 1-2-3') == {'number': None, 'name': '1999 CO5'}
    assert jr.parse_asteroid('(15094) Polymele') == {'number': 15094, 'name': 'Polymele'}
    assert jr.parse_asteroid('(2001) Einstein') == {'number': 2001, 'name': 'Einstein'}
    assert jr.parse_asteroid('Hedwig') == {'number': None, 'name': 'Hedwig'}
    assert jr.parse_star('4UC 361-172758') == {'catalogue': 'UCAC4', 'number': '361-172758'}
    assert jr.parse_star('TYC 3574-1718-1') == {'catalogue': 'TYC', 'number': '3574-1718-1'}
    assert jr.parse_star('J171354.39-281225.8') == {'catalogue': 'J-coords', 'number': '171354.39-281225.8'}
    assert jr.parse_star('Gaia DR3 2685893262099470464')['catalogue'] == 'Gaia DR3'
    assert jr.camera_names({'camera': 'WAT-910HX'})[0] == 'Other - List in Comments'
    assert jr.camera_names({'camera': 'Watec 910HX'}) == ('Watec 910HX', 'Watec 910HX')
    assert jr.shutter_of('IMX178') == 'Rolling' and jr.shutter_of('unknown') is None


def test_files_and_log(tmp_path):
    r = jr.build(EVENT, INFO)
    p = jr.write(jr.report_path(tmp_path / 'clip.adv'), r)
    raw = p.read_bytes()
    assert p.name == 'clip.report.json' and not raw.startswith(b'\xef\xbb\xbf') and json.loads(raw) == r
    text = jr.log_text(EVENT, r, [('18:54:08', 'wrote clip.csv')], INFO)
    assert jr.log_path(tmp_path / 'clip.adv').name == 'clip.analysis-log.txt'
    assert 'PyStarLight 9.9.9 analysis log' in text
    assert 'event 1 D: 2026-09-19T18:56:17.6535Z +/- 0.577 s' in text
    assert 'reference scatter: aperture 0.0320, optimal 0.0490' in text and '18:54:08  wrote clip.csv' in text
    assert 'PyOTE' not in text


# --------------------------------------------------------------------------- sending
@pytest.fixture
def server():
    got, state = [], {'report_route': True}

    class Handler(BaseHTTPRequestHandler):
        def _answer(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            if self.headers.get('Authorization') != 'Bearer good':
                return self._answer(401, {'ok': False})
            body = self.rfile.read(int(self.headers['Content-Length']))
            if self.path.endswith('/report'):
                if not state['report_route']:
                    return self._answer(404, {'ok': False})
                msg = email.message_from_bytes(b'Content-Type: ' + self.headers['Content-Type'].encode()
                                               + b'\r\n\r\n' + body)
                parts = {}
                for part in msg.get_payload():
                    name = part.get_param('name', header='content-disposition')
                    parts.setdefault(name, []).append((part.get_filename(), part.get_payload(decode=True)))
                got.append(('report', parts))
                return self._answer(200, {'ok': True, 'msg': 'report stored', 'missing': ['site.location']})
            got.append(('analysis', json.loads(body)))
            self._answer(200, {'ok': True, 'msg': 'analysis stored'})

        def log_message(self, *a):
            pass

    srv = HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f'http://127.0.0.1:{srv.server_port}', got, state
    srv.shutdown()


def test_push_report_and_fallback(tmp_path, server, monkeypatch):
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    url, got, state = server
    ev = tmp_path / 'clip.event.json'
    ev.write_text(json.dumps(EVENT))
    rep = jr.write(tmp_path / 'clip.report.json', jr.build(EVENT, INFO))
    csv = tmp_path / 'clip.csv'
    csv.write_text('# PyMovie\nFrameNum,signal-target\n0,1\n')
    log = jr.write_log(tmp_path / 'clip.analysis-log.txt', 'log\n')
    png = tmp_path / 'clip-summary.png'
    png.write_bytes(b'\x89PNG...')
    conn = {'source': 'config', 'url': url, 'token': 'good', 'inbox': '', 'send': url + report_push.API_PATH}
    msg = report_push.push_report(ev, conn, rep, csv, log, [png, tmp_path / 'absent.png'])
    assert msg.startswith('sent clip.report.json') and 'site.location' in msg
    kind, parts = got[-1]
    assert kind == 'report' and sorted(parts) == ['attachment', 'lightcurve', 'log', 'report']
    assert json.loads(parts['report'][0][1])['reportData']['result'] == 'Positive'
    assert parts['lightcurve'][0][0] == 'clip.csv'
    assert parts['attachment'] == [('clip-summary.png', b'\x89PNG...')]
    state['report_route'] = False           # a PySyzygos without the route yet: the event.json as before
    msg = report_push.push_report(ev, conn, rep, csv, log)
    assert got[-1][0] == 'analysis' and msg.startswith('sent clip.event.json')
    assert 'not sent' in report_push.push_report(ev, {**conn, 'token': 'bad'}, rep, csv, log)
