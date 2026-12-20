"""IOTA North America submission package (IOTA-NA Instructions for Data Submission, rev. 20260717c;
the rules and how they are met: docs/iota_na_submission.md).

From the viewer's event record (`<movie>.event.json`) and the run, `write_package` puts the files the
IOTA Hub takes into one folder named after the observation, as the instructions name them:

    YYYYMMDD_<asteroid number>_<asteroid name>_<observer's last name>_POS|NEG[-X]

    <base>.json                                the report: Tangra's JSON report (json_report), which the Hub
                                               takes in place of the NA Report Form .xlsx
    <base>.csv                                 the light curve for PyOTE / AOTA / Occult: PyMovie layout,
                                               at most 4 curves (Target first, then Comparison1..3: the
                                               references, raw signals), every row with its time
    <base>_normalized.csv                      the same, Target as the step fit saw it (cloud corrected,
                                               divided by the reference ensemble, in target counts)
    <base>_Light-curve-Target-and-Composite.png   the result figure (-summary-mag)
    <base>_Notes.txt                           what was done (software, processing, flash tag); short
    <base>_flash-tag.txt                       a recording retimed from GPS LED flashes: the flashes used
    <base>_PyStarLight_log.txt                 this analysis' log (optional attachment)
    <base>_form-entries.txt                    NOT for upload: the values for the NA Report Form
                                               (NorthAmerica_AstReportForm.xlsx 5.6.12), field by field,
                                               the checks of the instructions' checklist, what is left to do

The JSON report replaces the NA Report Form (.xlsx, filled in by hand) that the instructions of revision
20260717c still name (the owner's information: the Hub reads Tangra's JSON report); a positive also needs
PyOTE's log of the reported solution (`<base>_pyote_log.txt`), which only PyOTE writes. Conventions kept:
asteroid "2000 YP70" with a space in the form, an underscore in file names; the star as the recording
names it (OWC / ASTRID), a Gaia "J" removed from the number; several observers as "J Dunham/D Dunham";
observing location "Town, ST" (config `[observer] nearest_town`); start / stop = the first / last frame
of the CSV. Standard library only (the CSV through export.write_pymovie_csv).
"""
from __future__ import annotations

import json
import math
import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from statistics import NormalDist
from typing import Optional

INSTRUCTIONS = 'IOTA-NA Instructions for Data Submission, revision 20260717c'
FORM = 'NorthAmerica_AstReportForm.xlsx (version 5.6.12)'
MAX_CURVES = 4                       # AOTA's limit (section 11 b)
VIDEO_FORMAT = {'RAVF': 'ADVS', 'ADV': 'ADVS', 'AAV': 'AAV', 'SER': 'SER', 'AVI': 'AVI', 'MOV': 'other',
                'MP4': 'other', 'FITS': 'FITS'}
CI = ((0.683, 1.0), (0.95, NormalDist().inv_cdf(0.975)), (0.997, 3.0))


# --------------------------------------------------------------------------- names

def parse_object(text: str) -> tuple[str, str, str]:
    """'(140521) 2001 TS170 occ. UCAC4 355-198133' -> ('140521', '2001 TS170', 'UCAC4 355-198133').

    Args:
        text (str): the recording's object name (OBJNAME, event 'object').

    Returns:
        tuple[str, str, str]: asteroid number, asteroid name, star ('' where not found).
    """
    t = str(text or '').strip()
    m = re.match(r'^\(?(\d+)\)?\s+(.+?)(?:\s+occ\.?\s*(.*))?$', t)
    if not m:
        return '', '', ''
    name = re.sub(r'^(\d{4})_?([A-Z]{2}\d*)$', r'\1 \2', m.group(2).strip())     # 2000YP70 / 2000_YP70
    return m.group(1).lstrip('0') or '0', name, (m.group(3) or '').strip()


def last_name(observer: str) -> str:
    """The observer's last name for file names ('Percy Zahl' -> 'Zahl', 'J Dunham' -> 'Dunham').

    Args:
        observer (str): the observer as written.

    Returns:
        str: the last word, letters / digits / '-' only.
    """
    words = [w for w in re.split(r'[\s,]+', str(observer or '').strip()) if w]
    return re.sub(r'[^\w-]', '', words[-1]) if words else ''


def observers_text(observers: list[str]) -> str:
    """The form's observer field: one observer 'First Last'; several 'J Dunham/D Dunham' (first initial,
    last name, '/' without spaces).

    Args:
        observers (list[str]): observer names.

    Returns:
        str: the entry.
    """
    obs = [str(o).strip() for o in observers if str(o or '').strip()]
    if len(obs) <= 1:
        return obs[0] if obs else ''
    out = []
    for o in obs:
        w = o.split()
        out.append(f'{w[0][0]} {w[-1]}' if len(w) > 1 else o)
    return '/'.join(out)


def base_name(date: str, number: str, asteroid: str, observer: str, positive: bool,
              station: int = 0) -> str:
    """YYYYMMDD_<number>_<name>_<Last>_POS|NEG[-X] (section 2).

    Args:
        date (str): 'YYYY-MM-DD' of the event (UTC).
        number (str): asteroid number, no leading zeros.
        asteroid (str): asteroid name ('2000 YP70' -> '2000_YP70').
        observer (str): the (first) observer.
        positive (bool): POS or NEG.
        station (int): station number when one observer ran several (0: none).

    Returns:
        str: the base name; unknown parts as NUMBER / NAME / OBSERVER.
    """
    d = (date or '').replace('-', '')[:8] or 'YYYYMMDD'
    name = re.sub(r'\s+', '_', asteroid.strip()) or 'NAME'
    name = re.sub(r'[^\w-]', '', name)
    who = last_name(observer) or 'OBSERVER'
    base = f"{d}_{number or 'NUMBER'}_{name}_{who}_{'POS' if positive else 'NEG'}"
    return base + (f'-{int(station)}' if station else '')


def star_entry(star: str, ids: Optional[dict] = None) -> tuple[str, str]:
    """The form's star catalog and number from the recording's star text (kept as OWC / ASTRID give it)
    or the identified star's ids; Gaia 'J...' coordinates lose the 'J' (section 8 c, h).

    Args:
        star (str): e.g. 'UCAC4 355-198133', 'TYC 1234-00567-1', 'J123456.7+123456', 'HIP 1234'.
        ids (dict | None): catalogue ids of the identified target (UCAC4, TYC, Gaia DR3 ...).

    Returns:
        tuple[str, str]: (catalog, number).
    """
    s = str(star or '').strip()
    m = re.match(r'^([JG])(\d{6}\.\d[+-]\d{6})$', s.replace(' ', ''))
    if m:
        return ('G-coords hhmmss.s?ddmmss', m.group(2) if m.group(1) == 'J' else m.group(1) + m.group(2))
    m = re.match(r'^(UCAC4|UCAC3|UCAC2|TYC|Tycho-2|HIP|Hipparcos|2UCAC|URAT1|Gaia\s*DR\d|NOMAD|USNO-?B1)'
                 r'\s*[:\s]\s*(.+)$', s, re.I)
    if m:
        return m.group(1).upper().replace('TYCHO-2', 'TYC'), m.group(2).strip()
    for key in ('UCAC4', 'TYC', 'HIP', 'Gaia DR3'):
        if (ids or {}).get(key):
            return key, str(ids[key])
    return '', s


# --------------------------------------------------------------------------- values

def _utc(text) -> Optional[datetime]:
    if not text:
        return None
    s = str(text).strip().rstrip('Z').replace(' ', 'T')
    for fmt in ('%Y-%m-%dT%H:%M:%S.%f', '%Y-%m-%dT%H:%M:%S'):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def _hms(t: Optional[datetime], nd: int = 3) -> str:
    if t is None:
        return ''
    t = t + timedelta(microseconds=5 * 10 ** (5 - nd))
    return t.strftime('%H:%M:%S.%f')[:9 + nd] if nd > 0 else t.strftime('%H:%M:%S')


def _num(v, nd: int) -> str:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return ''
    return f'{x:.{nd}f}' if math.isfinite(x) else ''


def _dms(deg, pos: str, neg: str) -> str:
    try:
        v = float(deg)
    except (TypeError, ValueError):
        return ''
    total = round(abs(v) * 3600, 1)
    d, rest = divmod(total, 3600)
    m, s = divmod(rest, 60)
    return f'{int(d)} {int(m):02d} {s:04.1f} {pos if v >= 0 else neg}   ({v:+.6f})'


def is_analog(meta: dict, fmt: str) -> bool:
    """An analog (NTSC / PAL) video camera: 720 x 480 / 576 frames, a grabber, VTI times.

    Args:
        meta (dict): the recording's metadata (upper-case keys).
        fmt (str): the format.

    Returns:
        bool: True for analog video.
    """
    try:
        w = int(meta.get('IMAGE-WIDTH') or meta.get('WIDTH') or meta.get('IMAGEWIDTH') or 0)
        h = int(meta.get('IMAGE-HEIGHT') or meta.get('HEIGHT') or meta.get('IMAGEHEIGHT') or 0)
    except (TypeError, ValueError):
        w = h = 0
    text = ' '.join(str(meta.get(k, '')) for k in ('COMMENT', 'TIMESTAMP-SOURCE', 'INSTRUMENT')).lower()
    return (w in (704, 720) and h in (480, 486, 576)) or 'v4l2' in text or 'usbtv' in text \
        or 'analog' in text or fmt == 'AVI' and 'dvsd' in text


def _event_parts(event: dict, observer_cfg: dict):
    rec = event.get('recording') or {}
    meta = {str(k).upper(): v for k, v in (rec.get('metadata') or {}).items()}
    st = rec.get('station') or {}
    fit = event.get('step_fit') or {}
    events = fit.get('events') or []
    from .steps import main_event
    ev = events[main_event(events)] if events else None
    return rec, meta, st, fit, events, ev


def summary(event: dict, observer_cfg: Optional[dict] = None) -> dict:
    """The observation's identity: base name parts and the essentials of the form.

    Args:
        event (dict): the event record.
        observer_cfg (dict | None): the config's [observer] (used for our own recordings only).

    Returns:
        dict: number, asteroid, star, observers, positive, date, ...
    """
    observer_cfg = observer_cfg or {}
    rec, meta, st, fit, events, ev = _event_parts(event, observer_cfg)
    number, asteroid, star = parse_object(event.get('object') or meta.get('OBJNAME') or '')
    if not star:
        star = str(meta.get('TARGET-STAR') or '')
    observers = [o for o in st.get('observers') or [] if str(o or '').strip()]
    own = not observers or str(observer_cfg.get('name') or '').strip().lower() in \
        [o.strip().lower() for o in observers]
    if not observers and observer_cfg.get('name'):
        observers = [observer_cfg['name']] + [o for o in (observer_cfg.get('observer2'),) if o]
    pred = ((event.get('prediction') or {}).get('prediction')) or {}
    when = _utc(ev.get('mid_utc')) if ev else None
    when = when or _utc(pred.get('utc')) or _utc(f"{rec.get('date')}T00:00:00")
    return {'number': number, 'asteroid': asteroid, 'star': star, 'observers': observers, 'own': own,
            'positive': ev is not None, 'date': when.strftime('%Y-%m-%d') if when else '',
            'event': ev, 'events': events, 'fit': fit, 'prediction': pred}


def form_entries(event: dict, observer_cfg: Optional[dict] = None, facts: Optional[dict] = None
                 ) -> tuple[list[tuple[str, str, str]], list[str]]:
    """The NA Report Form's fields with the values PyStarLight knows, and the checklist's warnings.

    Args:
        event (dict): the event record (event.json).
        observer_cfg (dict | None): the config's [observer].
        facts (dict | None): from the run: first_utc / last_utc (CSV rows), empty_fields, curves,
            timing_summary, software.

    Returns:
        tuple: ([(field, value, how / what to check)], [warning]).
    """
    observer_cfg = observer_cfg or {}
    facts = facts or {}
    s = summary(event, observer_cfg)
    rec, meta, st, fit, events, ev = _event_parts(event, observer_cfg)
    cfg = observer_cfg if s['own'] else {}
    site, eq, tm = st.get('site') or {}, st.get('equipment') or {}, st.get('timing') or {}
    fmt = str(st.get('format') or '').upper()
    trans = fit.get('transitions') or []
    pred = s['prediction']
    warn: list[str] = []
    rows: list[tuple[str, str, str]] = []

    def add(name, value, how=''):
        rows.append((name, '' if value is None else str(value), how))

    # observation
    kind = 'Positive' if ev else 'Negative'
    add('Positive / Negative / Unsure', kind, 'from the step fit; choose Unsure if in doubt')
    t_ev = _utc(ev.get('mid_utc')) if ev else _utc(pred.get('utc'))
    add('Event date', s['date'], 'UTC')
    add('Event time', _hms(t_ev, 0), 'UTC: the event (positive) or the predicted time')
    add('Asteroid number', s['number'])
    add('Asteroid name', s['asteroid'], 'year names with a space: 2000 YP70')
    if not (s['number'] and s['asteroid']):
        warn.append('asteroid number / name unknown: the recording names none (OBJNAME "(number) name occ. '
                    'star"): enter them as OWC / OWD give them')
    cat, num = star_entry(s['star'], (event.get('target') or {}).get('ids'))
    add('Star: catalog - format', cat, 'as OWC / OWD / ASTRID give it; Gaia J-coords: "G-coords '
        'hhmmss.s?ddmmss"')
    add('Star: number', num, 'leading zeros kept; no J / G in the number')
    if not num:
        warn.append('star unknown: enter it as OWC / OWD give it (do not convert to another catalogue)')
    add('Lucky Star or RIO-TNO prediction?', '', 'enter')

    # observer and site
    obs = observers_text(s['observers'])
    add('Observer(s)', obs, 'one: first and last name; several: J Dunham/D Dunham')
    if not obs:
        warn.append('no observer in the recording or the config ([observer] name)')
    town = str(observer_cfg.get('nearest_town') or '').strip() if s['own'] else ''
    add('Observing location', town, 'nearest town, then the two-letter state / province: "Town, ST", '
        'no country (config [observer] nearest_town)')
    if not town:
        warn.append('observing location missing: nearest town + state, e.g. "Shoreham, NY" '
                    '([observer] nearest_town)')
    elif not re.search(r',\s*[A-Z]{2}$', town):
        warn.append(f'observing location "{town}": should end in ", ST" (state / province, two capitals)')
    lat, lon, alt = site.get('lat'), site.get('lon'), site.get('alt_m')
    if lat is None and cfg.get('latitude') and cfg.get('longitude'):
        lat, lon, alt = cfg['latitude'], cfg['longitude'], cfg.get('altitude')
    add('Latitude', _dms(lat, 'N', 'S'), 'check against Google Earth')
    add('Longitude', _dms(lon, 'E', 'W'), 'E / W!')
    elev = ''
    if alt is not None:
        elev = f'{float(alt):.0f} m ({float(alt) / 0.3048:.0f} ft)'
    add('Elevation', elev, 'check the unit the form expects; above mean sea level' +
        (f" (recorded: {site.get('alt_ref')})" if site.get('alt_ref') else ''))
    if lat is None or alt is None:
        warn.append('site latitude / longitude / elevation incomplete')
    datum = str(site.get('datum') or '').strip() or 'WGS84'
    add('Datum', datum, 'GPS positions are WGS84' if site.get('source') not in ('config', None)
        else 'site from the config: check it is WGS84')

    # telescope
    ap = eq.get('aperture_mm') or cfg.get('aperture_mm')
    fl = eq.get('focal_length_mm') or cfg.get('focal_length_mm')
    add('Telescope aperture', f'{float(ap) / 10:.1f} cm ({float(ap) / 25.4:.1f} in)' if ap else '',
        'enter the number in the unit selected')
    add('Telescope f/ratio', f'f/{float(fl) / float(ap):.1f}' if ap and fl else '',
        'effective (with reducer / Barlow)')
    add('Telescope type', eq.get('telescope_type') or cfg.get('telescope_type') or '',
        'pull-down')
    if not (ap and fl):
        warn.append('telescope aperture / focal length missing')

    # timing and detector
    analog = is_analog(meta, fmt)
    src = str(tm.get('source') or '').upper()
    src_text = str(tm.get('source_text') or meta.get('TIMESTAMP-SOURCE') or '')
    flash = 'pps' in src_text.lower() and 'flash' in src_text.lower()
    instrument = ' '.join(str(meta.get(k, '')) for k in ('INSTRUMENT', 'RECORDER-SOFTWARE')).upper()
    if flash:
        timing = 'GPS - LED flash tag (closest pull-down entry)'
    elif facts.get('from_overlay'):
        timing = 'GPS - VTI time inserter (closest pull-down entry)'
    elif src == 'GPS':
        timing = 'GPS-other linking'
    elif src == 'NTP':
        timing = 'NTP (closest pull-down entry)'
    else:
        timing = ''
        warn.append('time source not in the recording: state it (GPS, NTP, ...)')
    add('Timing', timing, 'pull-down')
    device = 'ASTRID' if 'ASTRID' in instrument else 'QHY174M-GPS' if 'QHY174' in instrument else \
        'Other (in comments)'
    add('Timing device', device, 'pull-down')
    add('Method', 'Video with frame analysis' if fmt != 'FITS' else 'Sequential images (closest entry)',
        'pull-down')
    ote = facts.get('ote', 'PyOTE')
    add('OTE used', ote, 'PyOTE for the PyOTE log; if the D/R below are reported instead: '
        '"Other-Specify in Comment" + "PyStarLight step fit" in Additional comments')
    add('Asteroid visible before / during occ?', '', 'enter')
    add('Detector model / type', 'ASTRID' if 'ASTRID' in instrument else
        'other, list in comments', 'pull-down; "other": camera in Other detector related info')
    add('Video format', VIDEO_FORMAT.get(fmt, fmt), 'RAVF (ASTRID, PyStarLight camera): ADVS (section 8 m)')
    add('Exposure integration', 'Other' if not analog else '', 'pull-down (analog cameras: the '
        'integration set in the camera)')
    exp = tm.get('exposure_s') or fit.get('frame_interval_s')
    gain = meta.get('INSTRUMENT-GAIN') or meta.get('GAIN')
    camera = ' '.join(x for x in (str(eq.get('camera') or cfg.get('camera') or ''),
                                  str(eq.get('sensor') or '')) if x).strip()
    parts = [camera] + ([f'Gain {gain}'] if gain not in (None, '') else []) + \
        ([f'Exp {float(exp):.3f}s'] if exp else [])
    detail = ' '.join(p for p in parts if p)
    add('Other detector related info', detail, 'non-analog cameras: exposure and gain (section 8 n)')
    if not analog and (not exp or gain in (None, '')):
        warn.append('exposure or gain not in the recording: add them to "Other detector related info"')

    # times
    first, last = facts.get('first_utc'), facts.get('last_utc')
    add('Observing start', _hms(_utc(first), 2), 'first frame of the CSV')
    add('Observing stop', _hms(_utc(last), 2), 'last frame of the CSV')
    delay = tm.get('camera_delay_s')
    corr = float(delay) if delay and not tm.get('delay_applied') else 0.0

    def sig(i):
        return trans[i].get('sigma_s') if isinstance(i, int) and 0 <= i < len(trans) else None
    if ev:
        for key, label in (('D', 'Disappearance'), ('R', 'Reappearance')):
            t = _utc(ev.get(f'{key}_utc'))
            sd = sig(ev.get(key))
            add(f'{label} time', _hms(t), 'UTC, mid-exposure (step fit, the exposure modelled)')
            for ci, z in CI:
                add(f'{label} accuracy {ci * 100:.1f} %', _num(sd * z, 3) if sd else '',
                    f'+/- s ({z:.2f} sigma); the D / R time alone, not the duration')
            add(f'Corrected {label.lower()} time', _hms(t - timedelta(seconds=corr)) if t else '',
                'equal to the time above for GPS-stamped digital cameras (ASTRID, QHY174M-GPS, '
                'PyStarLight camera)' if not corr else f'minus the camera delay {corr} s')
        add('Duration', _num(ev.get('duration_s'), 3), 's')
        add('DNR (S/N)', _num(ev.get('dnr'), 1), 'drop / baseline noise per frame')
        frames = (ev.get('duration_s') or 0) / (fit.get('frame_interval_s') or 1)
        if frames < 2.5:
            warn.append(f'event of {frames:.1f} frames: single / 2 / 3 point events are rarely accepted: '
                        'check with PyOTE\'s Noise Analysis / Detectability and AOTA first (section 13 d)')
        if len(events) > 1 or fit.get('star_labels'):
            warn.append('several D / R steps (double star, moon, graze?): contact the NA coordinator '
                        'before submitting (section 13 b, c)')
    acc = meta.get('FRAME-TIMING-ACCURACY')
    add('FRAME-TIMING-ACCURACY', acc if acc not in (None, '') else '', 'as recorded (PyOTE log shows it)')
    if facts.get('timing_summary'):
        add('Time stamp check', facts['timing_summary'], 'PyStarLight; PyOTE reports its timestamp error '
            'rate')
    comments = []
    if pred.get('mag_drop') is not None:
        comments.append(f"Predicted mag drop {_num(pred['mag_drop'], 1)}")
    if ote != 'PyOTE':
        comments.append(f"OTE: {facts.get('software', 'PyStarLight')} step fit")
    add('Additional comments', '; '.join(comments), 'minimal: only what the reviewer needs (section 8 p)')
    add('Clouds / Stability / Other conditions / Sky condition / Star steadiness', '', 'enter')

    if facts.get('empty_fields'):
        warn.append(f"{facts['empty_fields']} empty values in the CSV's light curves or times: PyOTE, AOTE "
                    'and Occult must read it without help (section 11 a)')
    if ev:
        warn.append('positive: run PyOTE on the CSV and include its log of the reported solution only '
                    '(the last run), named <base>_pyote_log.txt (sections 5, 10)')
    return rows, warn


# --------------------------------------------------------------------------- package

def _count_empty(path: Path, n_curves: int) -> int:
    """Empty time or signal fields in a PyMovie-layout CSV."""
    empty = 0
    header_seen = False
    with open(path) as f:
        for line in f:
            if not header_seen:
                header_seen = line.startswith('FrameNum')
                continue
            parts = line.rstrip('\n').split(',')
            empty += sum(1 for p in parts[1:2 + n_curves] if p.strip() in ('', '[]'))
    return empty


def write_package(movie: str | Path, event: dict, lc, target: str, refs: list[str], checks: list[str],
                  observer_cfg: Optional[dict] = None, station: int = 0, normalized=None,
                  figure: Optional[Path] = None, log: Optional[Path] = None, csv_kw: Optional[dict] = None,
                  folder: Optional[Path] = None, timing_summary: str = '',
                  report: Optional[Path] = None) -> dict:
    """Write the IOTA-NA files of an observation into `<movie folder>/<base>/` (see the module doc).

    Args:
        movie (str | Path): the recording.
        event (dict): its event record (event.json).
        lc (LightCurves): the run.
        target (str): target aperture.
        refs (list[str]): references (Comparison1..: the first MAX_CURVES - 1 in this order).
        checks (list[str]): check stars (fill the remaining curves when there are fewer references).
        observer_cfg (dict | None): the config's [observer].
        station (int): station number when the observer ran several (file suffix -X), 0: none.
        normalized (array | None): the target as the step fit saw it (relative flux per row): adds
            <base>_normalized.csv.
        figure (Path | None): the result figure (PNG) to copy.
        log (Path | None): this analysis' log to copy.
        csv_kw (dict | None): more arguments for export.write_pymovie_csv (wcs, stars, notes, at_frame).
        folder (Path | None): output folder (default next to the movie, named <base>).
        timing_summary (str): the time stamps' check (timestamps.timing.check_timing summary).
        report (Path | None): the JSON report (json_report, Tangra's format) to copy as <base>.json: the
            observation's report for the Hub, in place of the NA Report Form .xlsx.

    Returns:
        dict: folder, base, files written, warnings.
    """
    import numpy as np

    from . import __version__
    from .export import write_pymovie_csv
    movie = Path(movie)
    s = summary(event, observer_cfg or {})
    base = base_name(s['date'], s['number'], s['asteroid'], s['observers'][0] if s['observers'] else '',
                     s['positive'], station)
    out = Path(folder) if folder else movie.parent / base
    out.mkdir(parents=True, exist_ok=True)
    files = []

    others = [n for n in [*refs, *checks] if n in lc.columns and n != target]
    curves = [target] + others[:MAX_CURVES - 1]
    labels = {target: 'Target'}
    labels.update({n: f'Comparison{i + 1}' for i, n in enumerate(curves[1:])})
    kw = dict(csv_kw or {})
    kw['notes'] = list(kw.get('notes') or []) + [
        f'IOTA-NA submission copy ({INSTRUCTIONS}): Target first, Comparison1..{len(curves) - 1} = '
        'reference stars (they also track the field); original aperture names: '
        + ', '.join(f'{labels[n]} = {n}' for n in curves)]
    csv = out / f'{base}.csv'
    write_pymovie_csv(lc, str(csv), apertures=curves, labels=labels, **kw)
    files.append(csv.name)
    empty = _count_empty(csv, len(curves))
    if normalized is not None:
        sig = np.asarray(lc.columns[target]['signal'], dtype=float)
        scale = float(np.nanmedian(sig)) if np.isfinite(sig).any() else 1.0
        norm = np.asarray(normalized, dtype=float) * scale
        kwn = dict(kw)
        kwn['notes'] = kw['notes'] + ['Target = the target as the PyStarLight step fit saw it: divided by '
                                      'the reference ensemble (and the cloud transmission when corrected), '
                                      'scaled to its median counts']
        ncsv = out / f'{base}_normalized.csv'
        write_pymovie_csv(lc, str(ncsv), apertures=curves, labels=labels, signals={target: norm}, **kwn)
        files.append(ncsv.name)
    has_report = report is not None and Path(report).exists()
    if has_report:
        dst = out / f'{base}.json'
        shutil.copyfile(report, dst)
        files.insert(0, dst.name)
    if figure is not None and Path(figure).exists():
        dst = out / f'{base}_Light-curve-Target-and-Composite{Path(figure).suffix}'
        shutil.copyfile(figure, dst)
        files.append(dst.name)
    if log is not None and Path(log).exists():
        dst = out / f'{base}_PyStarLight_log.txt'
        shutil.copyfile(log, dst)
        files.append(dst.name)

    times = [t for t in (lc.time or []) if t]
    dates = [d for d in (lc.date or []) if d]
    day = dates[0] if dates else s['date']
    facts = {'first_utc': f'{day}T{times[0]}' if times else None,
             'last_utc': f'{dates[-1] if dates else day}T{times[-1]}' if times else None,
             'empty_fields': empty, 'curves': len(curves), 'software': f'PyStarLight {__version__}',
             'from_overlay': any(x is not None for x in (lc.time_score or [])),
             'timing_summary': timing_summary}
    rows, warn = form_entries(event, observer_cfg, facts)

    flash = _flash_tag(movie, out, base)
    if flash:
        files.append(flash)
    notes = _notes(event, lc, refs, curves, labels, normalized is not None, flash, facts)
    p = out / f'{base}_Notes.txt'
    p.write_text(notes, encoding='utf-8')
    files.append(p.name)
    p = out / f'{base}_form-entries.txt'
    p.write_text(_entries_text(base, rows, warn, files, s['positive'], has_report), encoding='utf-8')
    return {'folder': str(out), 'base': base, 'files': files + [p.name], 'warnings': warn}


def _flash_tag(movie: Path, out: Path, base: str) -> str:
    """<base>_flash-tag.txt from the retime report next to the movie (section 11 c), '' if none."""
    js = movie.parent / f'{movie.stem}.ppsflash.json'      # retime: <name>.retimed.ravf -> .ppsflash.json
    if not js.exists():
        return ''
    try:
        doc = json.loads(js.read_text())
    except (OSError, ValueError):
        return ''
    s = doc.get('summary') or {}
    lines = [f"Frame times corrected with a GPS 1PPS LED flash tag (PyStarLight retime) of "
             f"{doc.get('source')}.",
             f"Flashes used: {s.get('flashes_used')} of {s.get('flashes_found')}; provisional times "
             f"({s.get('mode')}) minus UTC: median {1e3 * (s.get('offset_median_s') or 0):+.3f} ms, drift "
             f"{s.get('drift_ppm') or 0:+.1f} ppm, model {s.get('model')}, residuals "
             f"{1e3 * (s.get('residual_rms_s') or 0):.3f} ms rms; exposure "
             f"{1e3 * (s.get('exposure_s') or 0):.3f} ms ({s.get('exposure_from')}); LED pulse "
             f"{1e3 * (s.get('pulse_s') or 0):.0f} ms"
             + (f"; {s.get('fields')} fields" if s.get('fields') else '') + '.',
             '', 'UTC second            frames      offset_ms  error_ms  used  note']
    for f in doc.get('flashes') or []:
        off = f.get('offset_s')
        err = f.get('edge_error_s')
        lines.append(f"{f.get('utc_second') or '-':20s}  {f['frames'][0]:5d}-{f['frames'][1]:<5d} "
                     f"{'' if off is None else f'{1e3 * off:+9.3f}':>9s}  "
                     f"{'' if err is None else f'{1e3 * err:7.3f}':>7s}  "
                     f"{'yes' if f.get('used') else 'no ':4s}  {f.get('note') or ''}")
    name = f'{base}_flash-tag.txt'
    (out / name).write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return name


def _notes(event, lc, refs, curves, labels, normalized, flash, facts) -> str:
    fit = event.get('step_fit') or {}
    rec = event.get('recording') or {}
    tm = ((rec.get('station') or {}).get('timing')) or {}
    phot = (event.get('photometry') or {}).get('choice') or {}
    lines = [f"Light curve extracted and analysed with {facts.get('software')} "
             f"({'global tracking, ' if lc.mode == 'global' else 'PyMovie mode, '}"
             f"{phot.get('method', 'aperture')} photometry).",
             'CSV curves: ' + ', '.join(f'{labels[n]} ({n})' for n in curves) + '.']
    if len(refs) > len(curves) - 1:
        lines.append(f'{len(refs)} reference stars were used in the analysis; the CSV holds the first '
                     f'{len(curves) - 1} (AOTA takes at most 4 curves).')
    if normalized:
        lines.append('The _normalized.csv holds the Target as the step fit saw it (divided by the reference '
                     'ensemble' + (', cloud corrected' if event.get('cloud_correction') else '') + ').')
    ref = tm.get('timestamp_reference') or '?'
    lines.append(f"Time stamps mark the {ref} of each exposure; D/R times are mid-exposure"
                 + (f"; camera delay {tm.get('camera_delay_s')} s "
                    f"{'already in the stamps' if tm.get('delay_applied') else 'not applied'}"
                    if tm.get('camera_delay_s') else '') + '.')
    if flash:
        lines.append(f'Times corrected with a GPS LED flash tag: see {flash}.')
    if fit.get('star_labels'):
        lines.append('Steps labelled as a double star by PyStarLight: see the figure.')
    return '\n'.join(lines) + '\n'


def _entries_text(base, rows, warn, files, positive, has_report=False) -> str:
    out = [f'{base}: the report entries and checks - for you, not for upload',
           f'(made by PyStarLight after {INSTRUCTIONS})', '']
    if warn:
        out += ['CHECK:'] + [f'  - {w}' for w in warn] + ['']
    w = max(len(r[0]) for r in rows) if rows else 10
    out.append(f'FIELDS ({base}.json carries what PyStarLight knows; fill in the rest where you complete '
               f'the report; in the NA Report Form {FORM}, pull-down fields: choose, do not type):'
               if has_report else 'FIELDS (pull-down fields: choose the entry, do not type):')
    for name, value, how in rows:
        out.append(f'  {name:<{w}}  {value or "(enter)"}' + (f'    [{how}]' if how else ''))
    out += ['', 'FILES for the IOTA Hub (iota-hub.com, within two weeks):']
    if has_report:
        out.append(f'  {base}.json   the report (Tangra JSON report format, taken by the Hub in place of the '
                   f'NA Report Form {base}.xlsx): check and complete it before the upload')
    else:
        out.append(f'  {base}.xlsx                 the NA Report Form, filled in (not made by PyStarLight)')
    if positive:
        out.append(f'  {base}_pyote_log.txt      PyOTE log of the reported solution (PyOTE on {base}.csv)')
    upload = [f for f in files if not f.endswith('_form-entries.txt') and f != f'{base}.json']
    out += [f'  {f}' for f in upload]
    out += ['', 'Report the status (Positive / Negative / No observation) on OccultWatcher Cloud too. '
                'No observation: OWC only, nothing on the Hub.']
    return '\n'.join(out) + '\n'
