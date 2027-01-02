"""The asteroid occultation report as Tangra's JSON report (format version 1) and the analysis log.

NEW CODE. `<movie>.report.json` follows H. Pavlov's spec
(http://www.hristopavlov.net/json-report-format.html, for programs `json-report-format.md`), the
file Tangra 4 writes and IOTA Hub takes as an observation's report. PySyzygos' Observation
Manager receives it (its docs/observation_interface.md, sections 2c and 3), completes what the
recording does not know (observers, site name, telescope type, conditions, comments, submission,
prediction) and checks it before any upload. `<movie>.analysis-log.txt` is PyStarLight's own
log of the analysis, sent with it (IOTA Hub needs the light curve and a log for a positive).

Filled here, from `<movie>.event.json` (the viewer's record) and a few facts of the light curve
(`lc_info`: points, frames, comparison stars, timing check):

    reportData   formatVersion, result, event.date, events[] (d / r timeUtc final: mid-exposure,
                 a known camera delay subtracted unless the time stamps contain it; errorSeconds
                 the step fit's 1 sigma, at least 0.001; snr = DNR; secondStar: the event is
                 star 2's in the step fit's star labelling (doublestar: stars numbered in
                 time, star 1's event first), else false), timing (method
                 VideoFrameAnalysis, source / device from the recording's time source), and
                 only when the recording's metadata has them:
                 asteroid, star (OBJNAME / TARGET-STAR), observers, site, telescope.apertureCm
    optionalData generator (always), equipment, timing, recording, lightCurve, pyStarLight (own)

Everything else is null. A reportData value is never repeated in optionalData (the spec's rule);
optionalData.prediction is PySyzygos' part. Standard library only.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

FORMAT_VERSION = 1
DATUMS = {'WGS84': 'WGS84', 'WGS 84': 'WGS84', 'NAD1927': 'NAD1927', 'NAD27': 'NAD1927', 'ED1950': 'EP1950',
          'EP1950': 'EP1950', 'ED50': 'EP1950', 'TOKYO': 'Tokyo', 'GB1936': 'GBSN80', 'GBSN80': 'GBSN80'}
# equipment.camera: OccultWatcher's list (the spec); anything else is 'Other - List in Comments'
CAMERAS = ['PC165-DNR', 'PC164C-EX', 'PC164C', 'Watec 120N+', 'Watec 120N', 'Watec 910HX', 'Watec 910BD',
           'Watec 902H', 'Mintron 12v1C-EX', 'Mallincam', 'Samsung SBC-2000', 'KPC-350BH', 'LN-300-11673',
           'Flea 3-03S1 with ADVS', 'Flea 3-03S3 with ADVS', 'Flea 3-28S4M with ADVS',
           'Grasshopper Express with ADVS', 'G-Star']
OTHER_CAMERA = 'Other - List in Comments'
# Sony sensors by shutter (timing.shutter, only written when known): Pregius global shutter
GLOBAL_SHUTTER = {'IMX174', 'IMX249', 'IMX250', 'IMX252', 'IMX253', 'IMX264', 'IMX265', 'IMX273', 'IMX287',
                  'IMX296', 'IMX297', 'IMX304', 'IMX420', 'IMX421', 'IMX425', 'IMX426', 'IMX428', 'IMX429',
                  'IMX430', 'IMX432', 'IMX530', 'IMX531', 'IMX532', 'IMX535', 'IMX536', 'IMX537', 'IMX568'}
ROLLING_SHUTTER = {'IMX178', 'IMX183', 'IMX185', 'IMX224', 'IMX290', 'IMX291', 'IMX294', 'IMX327', 'IMX385',
                   'IMX462', 'IMX464', 'IMX482', 'IMX485', 'IMX533', 'IMX571', 'IMX585', 'IMX662', 'IMX678',
                   'IMX715'}
DIGITAL = {'ADV', 'RAVF', 'SER', 'FITS'}


def report_path(movie: str | Path) -> Path:
    """Where the JSON report of a movie is written.

    Args:
        movie (str | pathlib.Path): the movie.

    Returns:
        pathlib.Path: <movie>.report.json.
    """
    movie = Path(movie)
    return movie.with_name(movie.stem + '.report.json')


def log_path(movie: str | Path) -> Path:
    """Where the analysis log of a movie is written.

    Args:
        movie (str | pathlib.Path): the movie.

    Returns:
        pathlib.Path: <movie>.analysis-log.txt.
    """
    movie = Path(movie)
    return movie.with_name(movie.stem + '.analysis-log.txt')


# ------------------------------------------------------------------------------------- helpers
def _utc(text) -> datetime | None:
    if not text:
        return None
    s = str(text).strip().rstrip('Z')
    for fmt in ('%Y-%m-%dT%H:%M:%S.%f', '%Y-%m-%dT%H:%M:%S'):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def iso(t: datetime | None, digits: int = 4) -> str | None:
    """UTC time as ISO 8601 with Z, e.g. '2026-09-19T18:56:17.6535Z' (rounded to `digits`).

    Args:
        t (datetime.datetime | None): the time (UTC).
        digits (int): fraction digits, 0-6.

    Returns:
        str | None: the text; None for None.
    """
    if t is None:
        return None
    t = t + timedelta(microseconds=5 * 10 ** (5 - digits)) if digits < 6 else t
    return t.strftime('%Y-%m-%dT%H:%M:%S.%f')[:20 + digits] + 'Z'


def _num(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def parse_asteroid(text: str) -> dict | None:
    """Number and name of the asteroid in an object name.

    Args:
        text (str): '(476) Hedwig occ. ...', '476 Hedwig', '(2001) Einstein', '1999 CO5'.

    Returns:
        dict | None: {'number' (None for a provisional designation), 'name'}; None without a name.
    """
    head = re.split(r'\s+occ\b\.?', str(text or ''), maxsplit=1, flags=re.I)[0].strip()
    if not head or head.lower() == 'none':
        return None
    if re.fullmatch(r'\d{4}\s+[A-Z]{2}\d*', head):            # a provisional designation: '1999 CO5'
        return {'number': None, 'name': head}
    m = re.match(r'^\((\d+)\)\s*(.+)$', head)
    if m:
        return {'number': int(m.group(1)), 'name': m.group(2).strip()}
    m = re.match(r'^(\d+)\s+([A-Za-z].*)$', head)
    if m:
        return {'number': int(m.group(1)), 'name': m.group(2).strip()}
    return {'number': None, 'name': head}


def parse_star(text: str) -> dict | None:
    """Catalogue and number of a star name.

    UCAC4 (also Occult's 4UC), TYC, HIP, Gaia DR3, J-coords, else '<catalogue> <number>'.

    Args:
        text (str): the star's name.

    Returns:
        dict | None: {'catalogue', 'number'}; None when not recognised.
    """
    s = str(text or '').strip()
    if not s:
        return None
    pats = ((r'(?:UCAC4|4UC)\s*(\d{3}-\d{6})', 'UCAC4'), (r'TYC\s*(\d+-\d+-\d+)', 'TYC'),
            (r'HIP\s*(\d+)', 'HIP'), (r'Gaia\s*DR3\s*(\d+)', 'Gaia DR3'),
            (r'\bJ(\d{6}\.\d+[+-]\d{6}\.\d+)', 'J-coords'))
    for pat, cat in pats:
        m = re.search(pat, s, re.I)
        if m:
            return {'catalogue': cat, 'number': m.group(1)}
    m = re.match(r'^([A-Za-z][A-Za-z0-9]*(?: DR\d)?)\s+(\d[\d+\-.]*)$', s)
    return {'catalogue': m.group(1), 'number': m.group(2)} if m else None


def _star_of(meta: dict) -> dict | None:
    target = str(meta.get('TARGET-STAR') or '').strip()
    if target:
        return parse_star(target)
    obj = str(meta.get('OBJNAME') or meta.get('OBJECT') or '')
    parts = re.split(r'\s+occ\b\.?\s*', obj, maxsplit=1, flags=re.I)
    return parse_star(parts[1]) if len(parts) == 2 else None


def timing_source(timing: dict, recorder: str = '') -> tuple[str | None, str | None]:
    """reportData.timing source and device from the recording's time source.

    Args:
        timing (dict): station timing (station_of()['timing']).
        recorder (str): the recorder's name (ADVS for an ADV recorder).

    Returns:
        tuple[str | None, str | None]: ('GpsTimeInserted' / 'Other', 'GPS' / 'ADVS' / 'Computer NTP');
        (None, None) when unknown.
    """
    src = str(timing.get('source') or '').upper()
    if src == 'GPS':
        return 'GpsTimeInserted', ('ADVS' if 'ADVS' in str(recorder).upper() else 'GPS')
    if src == 'NTP':
        return 'Other', 'Computer NTP'
    return None, None


def camera_names(equipment: dict) -> tuple[str | None, str | None]:
    """The camera for the report.

    Args:
        equipment (dict): station equipment ('camera').

    Returns:
        tuple[str | None, str | None]: (equipment.camera from OccultWatcher's list, else 'Other';
        cameraModelForDelays: the recording's name); (None, None) without a camera.
    """
    model = str(equipment.get('camera') or '').strip()
    if not model:
        return None, None
    low = model.lower().replace(' ', '')
    hit = next((c for c in CAMERAS if c.lower().replace(' ', '') in low), None)
    return hit or OTHER_CAMERA, model


def shutter_of(sensor: str) -> str | None:
    """Shutter type of a Sony sensor named in the text.

    Args:
        sensor (str): sensor name containing 'IMXnnn'.

    Returns:
        str | None: 'Global' or 'Rolling'; None when not named or not in the tables.
    """
    m = re.search(r'IMX\s*(\d{3})', str(sensor or ''), re.I)
    if not m:
        return None
    name = 'IMX' + m.group(1)
    return 'Global' if name in GLOBAL_SHUTTER else 'Rolling' if name in ROLLING_SHUTTER else None


def delay_handling(timing: dict) -> tuple[str, float]:
    """How the camera delay is handled in the report.

    Args:
        timing (dict): station timing ('camera_delay_s', 'delay_applied').

    Returns:
        tuple[str, float]: (timing.instrumentalDelays: 'Unknown', 'NotRequired', 'AppliedToLightCurve'
        or 'AcquisitionDelayApplied'; seconds to subtract from the times).
    """
    delay = _num(timing.get('camera_delay_s'))
    if delay is None:
        return 'Unknown', 0.0
    if delay == 0:
        return 'NotRequired', 0.0
    if timing.get('delay_applied'):
        return 'AppliedToLightCurve', 0.0
    return 'AcquisitionDelayApplied', delay


# ------------------------------------------------------------------------------------- report
def build(event: dict, lc_info: dict | None = None, time_source_default: str = 'GPS') -> dict:
    """The JSON report (format version 1) of an event.json record.

    The main event (the deepest) comes first. D / R: step fit mid-exposure minus a known camera delay
    not in the stamps; errorSeconds 1 sigma, at least 0.001.

    Args:
        event (dict): the event.json record.
        lc_info (dict | None): {'points', 'frames_from', 'frames_to', 'whole', 'comparison_stars',
            'time_base_ok', 'from_overlay'} (all optional).
        time_source_default (str): 'GPS', 'NTP' or '': the time source when the recording names none
            (optionalData.pyStarLight.timeSource says it was assumed).

    Returns:
        dict: the report ('reportData', 'optionalData', ...).
    """
    lc_info = lc_info or {}
    rec = event.get('recording') or {}
    meta = {str(k).upper(): v for k, v in (rec.get('metadata') or {}).items()}
    st = rec.get('station') or {}
    site, eq, tm = st.get('site') or {}, st.get('equipment') or {}, st.get('timing') or {}
    fit = event.get('step_fit') or {}
    events, trans = fit.get('events') or [], fit.get('transitions') or []
    if len(events) > 1:                     # the main event (the deepest) first, the others in time order
        from .steps import main_event
        k = main_event(events)
        events = [events[k], *events[:k], *events[k + 1:]]
    delays, delay_s = delay_handling(tm)
    shift = timedelta(seconds=delay_s)

    def sigma(i):
        s = trans[i].get('sigma_s') if isinstance(i, int) and 0 <= i < len(trans) else None
        return None if s is None else max(round(float(s), 3), 0.001)

    def edge(t, i):
        t = _utc(t)
        return None if t is None else {'timeUtc': iso(t - shift), 'errorSeconds': sigma(i)}
    out_events = [{'secondStar': e.get('star') == 2, 'd': edge(e.get('D_utc'), e.get('D')),
                   'r': edge(e.get('R_utc'), e.get('R')), 'snr': _num(e.get('dnr'))} for e in events]
    first_d = _utc(events[0].get('D_utc')) - shift if events and _utc(events[0].get('D_utc')) else None
    date = first_d.strftime('%Y-%m-%d') if first_d else (rec.get('date') or None)

    obj = str(meta.get('OBJNAME') or meta.get('OBJECT') or '')
    observers = [o for o in st.get('observers') or [] if str(o or '').strip()]
    lat, lon = _num(site.get('lat')), _num(site.get('lon'))
    datum = DATUMS.get(str(site.get('datum') or '').upper().strip()) or \
        ('WGS84' if str(site.get('source') or '').upper() == 'GPS' else None)
    aperture = _num(eq.get('aperture_mm'))
    source, device = timing_source(tm, st.get('recorder') or '')
    assumed = source is None and str(time_source_default or '').upper() in ('GPS', 'NTP')
    if assumed:
        source, device = timing_source({'source': str(time_source_default).upper()})
    fmt = str(st.get('format') or '').upper() or None
    camera, model = camera_names(eq)
    exposure = _num(tm.get('exposure_s')) or _num(fit.get('frame_interval_s'))
    native = str(meta.get('NATIVE-VIDEO-STANDARD') or '').upper()
    system = native if fmt == 'AAV' and native in ('PAL', 'NTSC') else 'Digital' if fmt in DIGITAL else None
    positive = bool(events)
    version = str(event.get('software') or '').replace('PyStarLight', '').strip() or None
    part = not lc_info.get('whole', True) and positive
    n_comp = lc_info.get('comparison_stars',
                         len(event.get('references') or []) + len(event.get('checks') or []))

    report = {
        'reportData': {
            'formatVersion': FORMAT_VERSION,
            'result': 'Positive' if positive else 'Negative',
            'event': {'date': date, 'predictedTimeAtSiteUtc': None},
            'asteroid': parse_asteroid(obj) if obj else None,
            'star': _star_of(meta),
            'observers': {'names': observers, 'moreThanListed': False} if observers else None,
            'site': ({'location': None, 'longitude': lon, 'latitude': lat,
                      'altitudeMetres': _num(site.get('alt_m')), 'datum': datum}
                     if lat is not None and lon is not None else None),
            'telescope': {'apertureCm': round(aperture / 10, 1), 'type': None} if aperture else None,
            'timing': {'method': 'VideoFrameAnalysis', 'source': source, 'device': device},
            'conditions': None,
            'comments': None,
            'events': out_events,
        },
        'optionalData': {
            'generator': {'application': 'PyStarLight', 'version': version},
            'equipment': {'camera': camera, 'cameraModelForDelays': model} if model else None,
            'timing': {
                'instrumentalDelays': delays,
                'exposureSeconds': exposure,
                'videoSystem': system,
                'videoFileFormat': fmt,
                'embeddedTimestamps': (not lc_info['from_overlay']) if 'from_overlay' in lc_info else None,
                'reliableTimeBase': lc_info.get('time_base_ok'),
                'fittedInTime': True,
                'acquisitionDelayMs': round(delay_s * 1000, 3) if delay_s else None,
                **({'shutter': shutter_of(eq.get('sensor'))} if shutter_of(eq.get('sensor')) else {}),
            },
            'recording': {'startUtc': iso(_utc(fit.get('searched_start_utc')), 3),
                          'endUtc': iso(_utc(fit.get('searched_end_utc')), 3)},
            'lightCurve': {
                'file': ((event.get('light_curve') or {}).get('pyote_csv')) if positive else None,
                'points': lc_info.get('points') if positive else None,
                'framesFrom': lc_info.get('frames_from') if part else None,
                'framesTo': lc_info.get('frames_to') if part else None,
                'comparisonStars': n_comp,
            },
            'pyStarLight': {
                'eventJson': Path(str(event.get('movie') or 'movie')).stem + '.event.json',
                'analysisLog': Path(str(event.get('movie') or 'movie')).stem + '.analysis-log.txt',
                'times': 'step fit (box exposure), mid-exposure'
                         + (f', camera delay {delay_s} s subtracted' if delay_s else ''),
                'errors': '1 sigma: the larger of the chi^2 + 1 half width and the Monte Carlo scatter',
                'stepFitEvents': len(events),
                **({'timeSource': f'{str(time_source_default).upper()}: assumed '
                                  '([output] time_source_default), not in the recording'} if assumed else {}),
            },
        },
    }
    return report


def write(path: str | Path, report: dict) -> Path:
    """Write the report: UTF-8 without a byte order mark, numbers as numbers.

    Args:
        path (str | pathlib.Path): the file.
        report (dict): from build().

    Returns:
        pathlib.Path: the file written.
    """
    path = Path(path)
    path.write_text(json.dumps(report, indent=1, ensure_ascii=False) + '\n', encoding='utf-8')
    return path


def missing(report: dict) -> list[str]:
    """The required reportData members still null or empty (what the Observation Manager completes).

    Args:
        report (dict): from build().

    Returns:
        list[str]: dotted member names, e.g. 'site.datum'.
    """
    rd = report.get('reportData') or {}
    need = ['result', 'event.date', 'asteroid.name', 'star.catalogue', 'star.number', 'observers.names',
            'site.location', 'site.longitude', 'site.latitude', 'site.altitudeMetres', 'site.datum',
            'telescope.apertureCm', 'telescope.type', 'timing.method', 'timing.source', 'timing.device',
            'comments']
    out = []
    for key in need:
        v = rd
        for part in key.split('.'):
            v = v.get(part) if isinstance(v, dict) else None
        if v in (None, []) or (v == '' and key != 'comments'):
            out.append(key)
    return out


# ------------------------------------------------------------------------------------- the log
def _fmt(v, nd=3):
    x = _num(v)
    return '?' if x is None else f'{x:.{nd}f}'


def log_text(event: dict, report: dict, messages=(), lc_info: dict | None = None) -> str:
    """PyStarLight's own analysis log.

    The recording, the stars, the photometry, the timing, the step fit with every level and
    transition, the reported times and how they were made, the diffraction fit and prediction when
    there are, and the session's messages since Run.

    Args:
        event (dict): the event.json record.
        report (dict): from build().
        messages (Sequence[str]): the session's messages since Run.
        lc_info (dict | None): as for build() (plus 'timing_summary').

    Returns:
        str: the log.
    """
    lc_info = lc_info or {}
    rec, fit = event.get('recording') or {}, event.get('step_fit') or {}
    st = rec.get('station') or {}
    tm, phot = st.get('timing') or {}, event.get('photometry') or {}
    rd, od = report['reportData'], report['optionalData']
    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    L = [f"{event.get('software', 'PyStarLight')} analysis log, written {now} UTC", '',
         f"movie:      {event.get('movie', '?')}",
         f"object:     {event.get('object') or '?'}",
         f"format:     {st.get('format') or '?'}, recorder {st.get('recorder') or '?'}",
         f"recording:  {rec.get('date', '?')} {rec.get('first_utc', '?')} .. {rec.get('last_utc', '?')} "
         f"(mid-exposure), {rec.get('rows', '?')} rows",
         f"exposure:   {_fmt(tm.get('exposure_s') or fit.get('frame_interval_s'), 4)} s",
         f"time base:  {(fit.get('time_base') or {}).get('time_shift') or '?'}; time source "
         f"{tm.get('source_text') or tm.get('source') or 'not in the recording'}",
         f"timing check: {lc_info.get('timing_summary') or 'not run'}"]
    for w in st.get('warnings') or []:
        L.append(f'warning:    {w}')
    t = event.get('target') or {}
    L += ['', 'STARS',
          f"target  {t.get('aperture', '?')}: {t.get('name') or '?'}  G {_fmt(t.get('gmag'), 2)}  "
          f"({t.get('source') or 'not identified'})"]
    for role, stars in (('ref', event.get('references') or []), ('check', event.get('checks') or [])):
        for s in stars:
            L.append(f"{role:7s} {s.get('aperture', '?')}: {s.get('name') or '?'}  "
                     f"G {_fmt(s.get('gmag'), 2)}")
    choice = phot.get('choice') or {}
    tp = choice.get('target') or {}
    sat = phot.get('saturation') or {}
    L += ['', 'PHOTOMETRY',
          f"method: {choice.get('method', '?')} (requested {choice.get('requested', '?')}; "
          f"{choice.get('why', '')})"
          + (f", radius {_fmt(choice.get('radius_px'), 2)} px" if choice.get('radius_px') else ''),
          'reference scatter: ' + (', '.join(f'{k} {_fmt(v, 4)}' for k, v in
                                           (choice.get('reference_scatter') or {}).items()) or '?'),
          f"magnitudes: {phot.get('magnitudes', '?')}; normalised over "
          f"{phot.get('normalize_window', '?')} rows",
          *([f"target photometry (EXPERIMENTAL): {tp.get('chosen')} ({tp.get('why', '')}), aperture "
             f"correction {_fmt(tp.get('aperture_correction'), 4)}; noise per candidate "
             + ', '.join(f'{k} {_fmt(v, 4)}' for k, v in (tp.get('noise') or {}).items())] if tp else []),
          f"saturation: level {sat.get('level', '?')} ({sat.get('level_from', '?')}); excluded references "
          f"{sat.get('excluded_references') or 'none'}"]
    cc = phot.get('cloud_correction')
    if cc:
        L.append(f"cloud correction from the sky aperture {cc.get('sky_aperture', '?')}: "
                 f"{'applied' if cc.get('applied') else 'not applied'}, {cc.get('why', '')}"
                 + (f"; flux x exp(-{_fmt(cc.get('beta'), 5)} x background change in ADU)"
                    if cc.get('applied') else ''))
    L += ['', f"STEP FIT (band {fit.get('band') or '?'}, m0 {_fmt(fit.get('m0'), 4)}, noise "
              f"{_fmt(fit.get('noise_flux'), 5)} per row, {fit.get('rows_fitted', '?')} rows, searched "
              f"{fit.get('searched_start_utc', '?')} .. {fit.get('searched_end_utc', '?')})"]
    for i, lev in enumerate(fit.get('levels') or []):
        L.append(f"level {i}: {lev.get('start_utc')} .. {lev.get('end_utc')}  rows {lev.get('first_row')}-"
                 f"{lev.get('last_row')}  flux {_fmt(lev.get('flux'), 5)} "
                 f"+/- {_fmt(lev.get('flux_error'), 5)}"
                 f" (scatter {_fmt(lev.get('flux_scatter'), 5)})  mag {_fmt(lev.get('mag'), 3)}")
    for tr in fit.get('transitions') or []:
        L.append(f"{tr.get('kind')}  {tr.get('utc')}  sigma {_fmt(tr.get('sigma_s'))} s (chi2+1 "
                 f"{tr.get('chi2_plus_1_interval_s')}, MC {_fmt(tr.get('sigma_mc_s'))})  change "
                 f"{_fmt(100 * (_num(tr.get('change_fraction')) or 0), 1)} %  "
                 f"{_fmt(tr.get('delta_mag'), 3)} mag  DNR {_fmt(tr.get('dnr'), 1)}  "
                 f"significance {_fmt(tr.get('significance_sigma'), 1)} sigma")
    for e in fit.get('events') or []:
        L.append(f"event: D {e.get('D_utc')}  R {e.get('R_utc')}  duration {_fmt(e.get('duration_s'))} +/- "
                 f"{_fmt(e.get('duration_sigma_s'), 2)} s  "
                 f"drop {_fmt(100 * (_num(e.get('drop_fraction')) or 0), 1)} %"
                 f"  {_fmt(e.get('delta_mag'), 3)} mag  DNR {_fmt(e.get('dnr'), 1)}")
    one = fit.get('single_event')
    if one:
        L.append(f"found by the single-event search (EXPERIMENTAL): z {_fmt(one.get('z'), 2)}, false-alarm "
                 f"probability {_fmt(one.get('fap'), 4)} ({one.get('simulations')} AR(1) simulations), "
                 f"{one.get('width')} rows, fitted on rows {one.get('window_rows')}")
    for r in fit.get('rejected_steps') or []:
        L.append(f"left out (looks like clouds): {r.get('kind')}  {r.get('utc')}  change "
                 f"{_fmt(100 * (_num(r.get('change_fraction')) or 0), 1)} %  DNR {_fmt(r.get('dnr'), 1)}  "
                 f"ramp {_fmt(r.get('ramp_s'), 1)} s  transmission {_fmt(r.get('transmission'), 2)}: "
                 + '; '.join(r.get('reasons') or []))
    if not fit.get('events'):
        L.append('no event found by the step fit')
    L += ['', 'REPORTED (report.json)', f"result: {rd['result']}",
          f"instrumental delays: {od['timing']['instrumentalDelays']}"
          + (f", {od['timing']['acquisitionDelayMs']} ms subtracted" if od['timing'].get('acquisitionDelayMs')
             else '')]
    for i, e in enumerate(rd['events'], 1):
        for side in ('d', 'r'):
            if e.get(side):
                L.append(f"event {i} {side.upper()}: {e[side]['timeUtc']} "
                         f"+/- {e[side]['errorSeconds']} s (1 sigma)")
    left = missing(report)
    if left:
        L.append(f"left for the Observation Manager: {', '.join(left)}")
    dfit = event.get('diffraction_fit') or {}
    if dfit.get('events'):
        g = dfit.get('geometry') or {}
        L += ['', f"DIFFRACTION FIT ({_fmt(g.get('distance_au'), 3)} au, "
                  f"{_fmt(g.get('shadow_speed_km_s'), 2)} km/s, "
                  f"chi2/dof {_fmt(dfit.get('chi2_per_dof'), 2)})"]
        for d in dfit['events']:
            L.append(f"{d.get('kind')}  {d.get('utc')}  sigma {_fmt(d.get('sigma_s'))} s  (step fit "
                     f"{d.get('step_fit_utc')}, difference {_fmt(d.get('difference_s'))} s)")
    pred = event.get('prediction') or {}
    if pred:
        p, oc = pred.get('prediction') or {}, pred.get('observed_minus_predicted') or {}
        L += ['', 'PREDICTION (PySyzygos)', f"{p.get('key') or ''} {p.get('utc') or '?'}  duration "
              f"{p.get('duration_s')}  drop {p.get('mag_drop')} mag;  O-C {oc}"]
    msgs = list(messages)
    if msgs:
        L += ['', 'MESSAGES (this session, since Run)'] + [f'{t}  {m}' for t, m in msgs]
    return '\n'.join(L) + '\n'


def write_log(path: str | Path, text: str) -> Path:
    """Write the analysis log (UTF-8).

    Args:
        path (str | pathlib.Path): the file.
        text (str): from log_text().

    Returns:
        pathlib.Path: the file written.
    """
    path = Path(path)
    path.write_text(text, encoding='utf-8')
    return path
