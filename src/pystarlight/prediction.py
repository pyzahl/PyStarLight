"""The PySyzygos prediction of a recorded event, and the observed step fit compared with it.

NEW CODE. The prediction is the PySyzygos favorite of the recording: the same asteroid (number,
else name; else the same target star) with its predicted time within `margin_s` of the
recording, the nearest; with neither named, a favorite predicted inside the recording.

Where the favorites come from, the first that answers:

1. a PySyzygos server: [pysyzygos_server] url / token (as the camera's Favorites button,
   capture/favorites.py; its favorites API, PySyzygos SERVER_MODE.md section 6);
2. PySyzygos on this computer: `favorites/favorites.csv` in its data folder ([prediction]
   favorites_csv, else the observation GUI's connection file (report_push), else next to the
   config's pysyzygos_sites). Read only.

Predicted mag drop (PySyzygos search.event_metrics): 2.5 log10(1 + 10^(0.4 (m_ast - m_star))),
the combined magnitude of star and asteroid -2.5 log10(10^(-0.4 m_star) + 10^(-0.4 m_ast)).

    from pystarlight import prediction
    pred = prediction.lookup(cfg, '(476) Hedwig', ['UCAC4 442-124351'], first_utc, last_utc)
    cmp = prediction.compare(pred, steps.event_report(...))
"""

from __future__ import annotations

import csv
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

MARGIN_S = 3600.0           # a favorite this far from the recording still counts


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def parse_utc(text) -> datetime | None:
    """UTC time from ISO text ('Z' or no zone = UTC); any number of fraction digits.

    Args:
        text (str | None): e.g. '2026-11-30T02:26:35.053'.

    Returns:
        datetime.datetime | None: aware UTC time; None if not a time.
    """
    if not text:
        return None
    # Python 3.10's fromisoformat takes no 'Z' and only 3 or 6 digits of a second: pad to 6
    s = str(text).strip().replace('Z', '+00:00')
    s = re.sub(r'(\.\d{1,6})\d*', lambda m: m.group(1).ljust(7, '0'), s)
    try:
        t = datetime.fromisoformat(s)
    except ValueError:
        return None
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)


def _magnitudes(p: dict) -> dict:
    """Fill m_ast / m_combined / drop_fraction from the star's mag and the mag drop (what is missing)."""
    ms, drop, ma = p.get('star_mag'), p.get('mag_drop'), p.get('asteroid_mag')
    if ma is None and ms is not None and drop is not None and drop > 0:
        x = 10 ** (0.4 * drop) - 1
        ma = ms + 2.5 * math.log10(x) if x > 0 else None
        p['asteroid_mag'] = ma
    if p.get('combined_mag') is None and ms is not None and ma is not None:
        p['combined_mag'] = -2.5 * math.log10(10 ** (-0.4 * ms) + 10 ** (-0.4 * ma))
    if drop is not None:
        p['drop_fraction'] = 1 - 10 ** (-0.4 * drop)
    return p


def from_api(f: dict) -> dict:
    """A favorite of the PySyzygos favorites API (pointing.event) in our layout.

    Args:
        f (dict): the API's favorite.

    Returns:
        dict: 'key', 'status', 'utc', 'asteroid_id', 'asteroid', 'star', 'star_names', 'star_mag',
        'mag_drop', 'duration_s', 'max_duration_s', 'chance', 'site' (+ derived magnitudes).
    """
    star, target, site = f.get('star') or {}, f.get('target') or {}, f.get('site') or {}
    names = [star.get('name') or '', *(star.get('other_names') or [])]
    if star.get('gaia_dr3'):
        names.append(f"Gaia DR3 {star['gaia_dr3']}")
    return _magnitudes({
        'key': f.get('key') or '', 'status': f.get('status') or '', 'utc': f.get('utc') or '',
        'asteroid_id': str(target.get('id') or ''), 'asteroid': target.get('name') or '',
        'star': star.get('name') or '', 'star_names': [n for n in names if n],
        'star_mag': _f(star.get('mag_g')), 'mag_drop': _f(f.get('mag_drop')),
        'duration_s': _f(f.get('duration_s')), 'max_duration_s': _f(f.get('max_duration_s')),
        'chance': _f(f.get('chance')), 'site': site.get('name') or ''})


def from_csv_row(r: dict) -> dict:
    """A row of PySyzygos' favorites/favorites.csv (favorites.write_csv) in our layout.

    Args:
        r (dict): the CSV row.

    Returns:
        dict: as from_api, plus 'mag_drop_blended', 'asteroid_mag', 'combined_mag'.
    """
    names = [f'UCAC4 {r["star_ucac4"]}' if r.get('star_ucac4') else '',
             f'TYC {r["star_tyc"]}' if r.get('star_tyc') else '',
             f'HIP {r["star_hip"]}' if r.get('star_hip') else '',
             f'Gaia DR3 {r["star"]}' if r.get('star') else '']
    names = [n for n in names if n]
    return _magnitudes({
        'key': r.get('key') or '', 'status': r.get('status') or '', 'utc': r.get('best_utc') or '',
        'asteroid_id': str(r.get('target_id') or ''), 'asteroid': r.get('target_name') or '',
        'star': names[0] if names else '', 'star_names': names,
        'star_mag': _f(r.get('mag')), 'mag_drop': _f(r.get('mag_drop')),
        'mag_drop_blended': _f(r.get('mag_drop_blended')),
        'asteroid_mag': _f(r.get('m_ast')), 'combined_mag': _f(r.get('m_combined')),
        'duration_s': _f(r.get('duration_s')), 'max_duration_s': _f(r.get('max_duration_s')),
        'chance': _f(r.get('p_site')), 'site': r.get('site') or ''})


def favorites_csv(cfg: dict | None = None) -> Path | None:
    """PySyzygos' favorites.csv on this computer.

    [prediction] favorites_csv, else the observation GUI's data folder, else next to pysyzygos_sites.

    Args:
        cfg (dict | None): the configuration.

    Returns:
        pathlib.Path | None: the file; None if there is none.
    """
    cfg = cfg or {}
    places = []
    own = str((cfg.get('prediction') or {}).get('favorites_csv') or '').strip()
    if own:
        places.append(Path(own).expanduser())
    from .report_push import load_connection
    folder = (load_connection() or {}).get('data_folder')
    if folder:
        places.append(Path(folder) / 'favorites' / 'favorites.csv')
    sites = str(cfg.get('pysyzygos_sites') or '').strip()
    if sites:
        places.append(Path(sites).expanduser().parent / 'favorites' / 'favorites.csv')
    return next((p for p in places if p.is_file()), None)


def load(cfg: dict | None, first: datetime, last: datetime, margin_s: float = MARGIN_S,
         timeout: float = 10.0) -> tuple[list[dict], str]:
    """The favorites from first - margin to last + margin.

    The server when one is set and answers, else the local favorites.csv. Network: not in the GUI
    thread.

    Args:
        cfg (dict | None): the configuration ([pysyzygos_server], [prediction]).
        first (datetime.datetime): first time of the recording (UTC).
        last (datetime.datetime): last time.
        margin_s (float): margin on both sides, s.
        timeout (float): server timeout, s.

    Returns:
        tuple[list[dict], str]: (favorites, where from: URL or file); ([], '') when neither.

    Raises:
        OSError: the server is set but unreachable and there is no local file.
    """
    cfg = cfg or {}
    srv = cfg.get('pysyzygos_server') or {}
    lo, hi = first - timedelta(seconds=margin_s), last + timedelta(seconds=margin_s)
    errors = []
    if str(srv.get('url') or '').strip():
        from .capture import favorites as fav
        url, token = fav.server_settings(srv.get('url'), srv.get('token'))
        try:
            got = fav.fetch_favorites(url, token, hours=0.0, now=hi, timeout=timeout,
                                      past=(hi - lo).total_seconds() / 3600)
            return [from_api(f) for f in got], url
        except (OSError, PermissionError, ValueError) as e:
            errors.append(f'{url}: {e}')
    path = favorites_csv(cfg)
    if path is not None:
        with open(path, newline='', encoding='utf-8') as f:
            rows = [from_csv_row(r) for r in csv.DictReader(f)]
        return [p for p in rows if (t := parse_utc(p['utc'])) is not None and lo <= t <= hi], str(path)
    if errors:
        raise OSError('; '.join(errors))
    return [], ''


def _key(name: str) -> str:
    """'UCAC4 442-124351' / '442-124351' -> '442124351'; 'Gaia DR3 123' -> '123'."""
    t = re.sub(r'^(ucac4|tyc|tycho-?2|hip|gaia\s*dr3)\s*', '', str(name).strip().lower())
    return re.sub(r'[^0-9a-z]', '', t)


def _same_asteroid(p: dict, asteroid: str) -> bool:
    from .wcs.asteroid import parse_asteroid
    body = parse_asteroid(asteroid)
    pid, pname = p['asteroid_id'].strip(), p['asteroid'].lower()
    if body is not None and body.horizons_id.endswith(';'):        # numbered: '476;'
        number = body.horizons_id[:-1]
        return pid == number or pname.startswith(number + ' ')
    want = (body.horizons_id if body is not None else asteroid).lower().strip('() ')
    return bool(want) and (want in pname or want == pid.lower())


def match(preds: list[dict], asteroid: str = '', stars=(), first: datetime | None = None,
          last: datetime | None = None) -> dict | None:
    """The prediction of this recording (see the module text): by asteroid, else star, else time.

    Args:
        preds (list[dict]): favorites (load()).
        asteroid (str): the recording's asteroid.
        stars (Iterable[str]): the target star's names.
        first (datetime.datetime | None): first time of the recording.
        last (datetime.datetime | None): last time.

    Returns:
        dict | None: the nearest fitting prediction with 'matched_by' ('asteroid', 'star' or 'time');
        None if none fits.
    """
    def gap(p):
        t = parse_utc(p['utc'])
        if t is None or first is None or last is None:
            return math.inf
        return 0.0 if first <= t <= last else min(abs((t - first).total_seconds()),
                                                  abs((t - last).total_seconds()))
    keys = {_key(s) for s in stars if s and _key(s)}
    for how, ok in (('asteroid', lambda p: bool(asteroid) and _same_asteroid(p, asteroid)),
                    ('star', lambda p: bool(keys & {_key(n) for n in p['star_names']})),
                    ('time', lambda p: not asteroid and gap(p) <= 60.0)):
        hits = [p for p in preds if ok(p)]
        if hits:
            return {**min(hits, key=gap), 'matched_by': how}
    return None


def lookup(cfg: dict | None, asteroid: str, stars, first: datetime, last: datetime,
           margin_s: float = MARGIN_S) -> dict | None:
    """The PySyzygos prediction of the recording from first to last (UTC).

    Args:
        cfg (dict | None): the configuration.
        asteroid (str): the recording's asteroid.
        stars (Iterable[str]): the target star's names.
        first (datetime.datetime): first time (UTC).
        last (datetime.datetime): last time.
        margin_s (float): margin on both sides, s.

    Returns:
        dict | None: the prediction with 'matched_by' and 'source'; None if none fits.

    Raises:
        OSError: the server is set but unreachable and there is no local file.
    """
    preds, source = load(cfg, first, last, margin_s)
    p = match(preds, asteroid, stars, first, last)
    return {**p, 'source': source} if p else None


def compare(pred: dict, report: dict) -> dict:
    """Observed against predicted.

    The observation is steps.event_report's main D/R event (steps.main_event): mid time O-C, duration,
    mag drop (in mag and %) and the baseline magnitude vs the combined magnitude (only meaningful when
    report['band'] is a catalogue band).

    Args:
        pred (dict): the prediction (lookup()).
        report (dict): steps.event_report of the step fit.

    Returns:
        dict: 'prediction', 'observed' (None without an event), 'observed_minus_predicted', 'outcome'.
    """
    out = {'prediction': {k: pred.get(k) for k in (
        'key', 'source', 'matched_by', 'asteroid', 'star', 'utc', 'duration_s', 'max_duration_s',
        'mag_drop', 'mag_drop_blended', 'drop_fraction', 'star_mag', 'asteroid_mag', 'combined_mag',
        'chance', 'site', 'status')}}
    events = report.get('events') or []
    if not events:
        out['observed'] = None
        out['outcome'] = 'no event found by the step fit (miss?)'
        return out
    from .steps import main_event
    ev = events[main_event(events)]
    obs = {k: ev.get(k) for k in ('mid_utc', 'duration_s', 'duration_sigma_s', 'drop_fraction', 'delta_mag',
                                  'delta_mag_error', 'baseline_mag', 'baseline_mag_error', 'bottom_mag',
                                  'depth_is_limit', 'dnr')}
    obs['band'] = report.get('band') or ''
    out['observed'] = obs
    t_obs, t_pred = parse_utc(ev.get('mid_utc')), parse_utc(pred.get('utc'))
    oc = {}
    if t_obs and t_pred:
        oc['time_s'] = (t_obs - t_pred).total_seconds()
    if ev.get('duration_s') is not None and pred.get('duration_s'):
        oc['duration_s'] = ev['duration_s'] - pred['duration_s']
    if ev.get('delta_mag') is not None and pred.get('mag_drop') is not None:
        oc['mag_drop'] = ev['delta_mag'] - pred['mag_drop']             # a limit: observed >= this
    if obs['band'] and ev.get('baseline_mag') is not None and pred.get('combined_mag') is not None:
        oc['baseline_mag'] = ev['baseline_mag'] - pred['combined_mag']
    out['observed_minus_predicted'] = oc
    out['outcome'] = 'event found'
    return out


def describe(cmp: dict) -> list[str]:
    """Two lines for the figure and the status line: the prediction, then the observation with O-C.

    Args:
        cmp (dict): from compare().

    Returns:
        list[str]: the lines.
    """
    p, o, oc = cmp['prediction'], cmp.get('observed'), cmp.get('observed_minus_predicted') or {}

    def hms(text):
        t = parse_utc(text)
        return t.strftime('%H:%M:%S.%f')[:11] if t else '?'
    pred = [f"PySyzygos {p.get('key') or ''}: {hms(p.get('utc'))} UTC"]
    if p.get('duration_s'):
        pred.append(f"{p['duration_s']:.2f} s" + (f" (max {p['max_duration_s']:.2f})"
                                                     if p.get('max_duration_s') else ''))
    elif p.get('max_duration_s'):
        pred.append(f"max {p['max_duration_s']:.2f} s (off the central path)")
    if p.get('mag_drop') is not None:
        pred.append(f"drop {p['mag_drop']:.2f} mag ({100 * p['drop_fraction']:.0f} %)")
    if p.get('combined_mag') is not None:
        pred.append(f"G {p['combined_mag']:.2f}")
    lines = [', '.join(pred)]
    if o is None:
        return lines + ['observed: no event']
    ge = '\u2265' if o.get('depth_is_limit') else ''        # a limit: at least this
    obs = [f"observed: mid {hms(o.get('mid_utc'))}"
           + (f" (O-C {oc['time_s']:+.2f} s)" if 'time_s' in oc else '')]
    if o.get('duration_s') is not None:
        obs.append(f"{o['duration_s']:.2f} s" + (f" ({oc['duration_s']:+.2f})" if 'duration_s' in oc else ''))
    if o.get('delta_mag') is not None:
        obs.append(f"drop {ge}{o['delta_mag']:.2f} mag ({ge}{100 * o['drop_fraction']:.0f} %)"
                   + (f" ({ge}{oc['mag_drop']:+.2f})" if 'mag_drop' in oc else ''))
    if o.get('band') and o.get('baseline_mag') is not None:
        obs.append(f"{o['band']} {o['baseline_mag']:.2f}"
                   + (f" ({oc['baseline_mag']:+.2f})" if 'baseline_mag' in oc else ''))
    if o.get('dnr') is not None:
        obs.append(f"DNR {o['dnr']:.1f}")
    return lines + [', '.join(obs)]
