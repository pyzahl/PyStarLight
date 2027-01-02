"""IOTA-ES asteroidal occultation report form (text) from a PyStarLight analysis.

`report_text(event, observer)` fills the form from `<movie>.event.json` (the viewer's record: the
recording's station data, the target star, the step fit's first D/R event, the PySyzygos
prediction and the diffraction fit when there are) and the private config's `[observer]` table.
The layout is the one of the DVTI+CAM template (form 2.04), the text observers submit to IOTA-ES
and that PySyzygos' observation GUI reads. The viewer writes it as `<movie>.report.txt` with every
event.json (config `[output] iotaes_report`).

Times are the step fit's: mid-exposure corrected (the exposure modelled as a box), not corrected
for a camera delay. Acc_D / Acc_R are the fit's 1 sigma scaled to the confidence `acc_ci` (0.95:
1.96 sigma, as PyOTE's time error bar). The config's station data (e-mail, observatory, telescope
type, ...) are used only when the recording names no observer or this config's observer: a
recording of somebody else never gets our e-mail. Fields nothing knows stay empty: the form is a
draft for the observer to complete (address, weather, ...). Standard library only.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path
from statistics import NormalDist

FORM = 'IOTA-ES ASTEROIDAL OCCULTATION - REPORT FORM 2.04'
MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
TELESCOPE = {'refractor': '1', 'newtonian': '2', 'sct': '3', 'dobsonian': '4', 'binoculars': '5',
             'other': '6', 'none': '7', 'electronic': '8', 'evscope': '8'}
TELESCOPE_NAME = {'1': 'Refractor', '2': 'Newtonian', '3': 'SCT', '4': 'Dobsonian', '5': 'Binoculars',
                  '6': 'Other', '7': 'None', '8': 'eVscope'}
METHODS = 'abcdefg'
TIME_SOURCE = {'GPS': 'a', 'NTP': 'b'}


def report_path(movie: str | Path) -> Path:
    """Where the IOTA-ES report of a movie is written.

    Args:
        movie (str | pathlib.Path): the movie.

    Returns:
        pathlib.Path: <movie>.report.txt.
    """
    movie = Path(movie)
    return movie.with_name(movie.stem + '.report.txt')


def _utc(text):
    if not text:
        return None
    s = str(text).strip().rstrip('Z')
    for fmt in ('%Y-%m-%dT%H:%M:%S.%f', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S'):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def _hms(t: datetime | None, nd=3) -> str:
    if t is None:
        return ''
    t = t + timedelta(microseconds=5 * 10 ** (5 - nd))       # round to nd decimals
    return t.strftime('%H:%M:%S.%f')[:9 + nd]


def _num(v, nd):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return ''
    return f'{x:.{nd}f}' if x == x else ''


def _dms(deg, width) -> str:
    """+46 59 33.000 / +009 38 24.299."""
    try:
        v = float(deg)
    except (TypeError, ValueError):
        return ''
    sign = '+' if v >= 0 else '-'
    total = round(abs(v) * 3600, 3)
    d, rest = divmod(total, 3600)
    m, s = divmod(rest, 60)
    return f'{sign}{int(d):0{width}d} {int(m):02d} {s:06.3f}'


def _telescope_code(text) -> str:
    t = str(text or '').strip()
    if t in TELESCOPE_NAME:
        return t
    low = t.lower()
    return next((c for w, c in TELESCOPE.items() if low.startswith(w)), '')


def _own(observers, observer: dict) -> bool:
    """The config's station data belong to this recording: it names no observer, or ours."""
    me = str(observer.get('name') or '').strip().lower()
    names = [str(o).strip().lower() for o in observers or [] if str(o or '').strip()]
    return not names or (bool(me) and me in names)


def report_text(event: dict, observer: dict | None = None, acc_ci: float = 0.95,
                time_source_default: str = 'GPS') -> str:
    """The IOTA-ES report form of an event.json record (see the module doc).

    The observing method: the recording's, else the config's (own recordings), else a (video).

    Args:
        event (dict): the event.json record.
        observer (dict | None): the config's [observer] (used when the recording names our observer
            or none).
        acc_ci (float): confidence level of the D / R accuracy (0.95 = 1.96 sigma, as PyOTE).
        time_source_default (str): 'GPS', 'NTP' or '': the time source when the recording names none,
            said in ExtraComments.

    Returns:
        str: the report form.
    """
    observer = observer or {}
    rec = event.get('recording') or {}
    meta = {str(k).upper(): v for k, v in (rec.get('metadata') or {}).items()}
    st = rec.get('station') or {}
    site, eq, tm = st.get('site') or {}, st.get('equipment') or {}, st.get('timing') or {}
    fit = event.get('step_fit') or {}
    events, trans, levels = fit.get('events') or [], fit.get('transitions') or [], fit.get('levels') or []
    pred = ((event.get('prediction') or {}).get('prediction')) or {}
    target = event.get('target') or {}
    own = _own(st.get('observers'), observer)
    cfg = observer if own else {}
    z = NormalDist().inv_cdf(0.5 + acc_ci / 2)

    obj = str(event.get('object') or meta.get('OBJNAME') or '')
    m = re.match(r'^\s*\((\d+)\)\s*(.+?)\s+occ\.?', obj)
    number, asteroid = (m.group(1), m.group(2).strip()) if m else ('', '')
    ids = target.get('ids') or {}
    star = ids.get('UCAC4') or ids.get('TYC') or target.get('name') or ''

    date = _utc(f"{rec.get('date')}T00:00:00")
    t_pred = _utc(pred.get('utc'))

    def form_date(t):
        if date is None:
            return ''
        d = t or date
        return f'{d.day} {MONTHS[d.month - 1]} {d.year}' + (f', {d:%H:%M:%S}' if t else '')

    from .steps import main_event
    ev = events[main_event(events)] if events else None

    def sigma(i):
        return trans[i].get('sigma_s') if isinstance(i, int) and 0 <= i < len(trans) else None
    d_t = r_t = d_acc = r_acc = duration = snr = ''
    t_event = None
    if ev:
        d_t, r_t = _hms(_utc(ev.get('D_utc'))), _hms(_utc(ev.get('R_utc')))
        t_event = _utc(ev.get('mid_utc'))
        sd, sr = sigma(ev.get('D')), sigma(ev.get('R'))
        d_acc = _num(sd * z, 3) if sd is not None else ''
        r_acc = _num(sr * z, 3) if sr is not None else ''
        duration = _num(ev.get('duration_s'), 3)
        snr = _num(ev.get('dnr'), 1)
    accs = [float(a) for a in (d_acc, r_acc) if a]
    lev = levels[0] if levels else {}
    baseline_snr = (lev['flux'] / lev['flux_scatter']
                    if lev.get('flux') and lev.get('flux_scatter') else None)

    observers = [o for o in st.get('observers') or [] if str(o or '').strip()]
    if not observers and cfg.get('name'):
        observers = [cfg['name']] + [o for o in (cfg.get('observer2'),) if o]
    more = ', '.join(observers[2:]) or (cfg.get('more_observers') or '')
    lat, lon, alt = site.get('lat'), site.get('lon'), site.get('alt_m')
    if lat is None and cfg.get('latitude') and cfg.get('longitude'):
        lat, lon, alt = cfg['latitude'], cfg['longitude'], cfg.get('altitude')
    aperture = eq.get('aperture_mm') or cfg.get('aperture_mm')
    focal = eq.get('focal_length_mm') or cfg.get('focal_length_mm')
    tel_code = _telescope_code(eq.get('telescope_type') or cfg.get('telescope_type'))
    method = str(eq.get('method') or cfg.get('observing_method') or 'a').strip()
    t_source = str(tm.get('source') or '').upper()
    assumed = not t_source and str(time_source_default or '').upper() in TIME_SOURCE
    if assumed:
        t_source = str(time_source_default).upper()
    method = method if method in METHODS and len(method) == 1 else ''
    camera = str(eq.get('camera') or cfg.get('camera') or '')
    if camera and eq.get('serial') and str(eq['serial']) not in camera:
        camera += f", serial {eq['serial']}"
    chance = pred.get('chance')
    if chance is not None and 0 < float(chance) <= 1:      # PySyzygos: a fraction (p_site) or a percent
        chance = 100 * float(chance)
    exposure = tm.get('exposure_s') or fit.get('frame_interval_s')
    width, height = meta.get('WIDTH') or meta.get('IMAGEWIDTH'), meta.get('HEIGHT') or meta.get('IMAGEHEIGHT')
    bx, by = meta.get('BINNING-X'), meta.get('BINNING-Y')
    software = event.get('software') or 'PyStarLight'
    choice = (event.get('photometry') or {}).get('choice') or {}
    n_refs = len(event.get('references') or [])
    extraction = software + (f" ({choice.get('method', 'aperture')} photometry, {n_refs} reference stars)"
                             if n_refs else '')

    comments = [f'Baseline SNR: {baseline_snr:.1f}'] if baseline_snr else []
    stamps = tm.get('timestamp_reference') or (fit.get('time_base') or {}).get('timestamp_reference') or '?'
    extra = [f'Times mid-exposure (step fit, the exposure modelled as a box, time stamps: {stamps} '
             'of exposure).']
    if ev:
        extra.append(f'Acc = {acc_ci:.2f} confidence ({z:.2f} sigma; 1 sigma: '
                     f'D {_num(sigma(ev.get("D")), 3)} s, R {_num(sigma(ev.get("R")), 3)} s, '
                     f'duration {_num(ev.get("duration_sigma_s"), 2)} s).')
        if ev.get('drop_fraction') is not None:
            levels_text = (f" ({fit.get('band')} {_num(ev.get('baseline_mag'), 3)} -> "
                           f"{_num(ev.get('bottom_mag'), 3)})"
                           if fit.get('band') and ev.get('baseline_mag') is not None else '')
            extra.append(f"Drop {100 * ev['drop_fraction']:.1f} % = {_num(ev.get('delta_mag'), 3)} mag"
                         + levels_text
                         + f", DNR {_num(ev.get('dnr'), 1)}.")
        if len(events) > 1:
            extra.append(f'{len(events) - 1} more D/R event(s) in the step fit (this one: the deepest): '
                         'see event.json.')
    if assumed:
        extra.append(f'Time source {t_source}: assumed, not in the recording.')
    delay = tm.get('camera_delay_s')
    if delay and not tm.get('delay_applied'):
        extra.append(f'Camera delay {delay} s NOT applied to the times.')
    elif delay is None:
        extra.append('No camera delay correction applied (none known).')
    dfit = event.get('diffraction_fit') or {}
    dev = {e.get('kind'): e for e in dfit.get('events') or []}
    if 'D' in dev and 'R' in dev:
        g = dfit.get('geometry') or dfit.get('settings') or {}
        extra.append(f"Diffraction fit ({_num(g.get('distance_au'), 2)} au, "
                     f"{_num(g.get('shadow_speed_km_s') or g.get('v_perp_km_s'), 2)} km/s): "
                     f"D {dev['D'].get('utc')} +/- {_num(dev['D'].get('sigma_s'), 3)}, "
                     f"R {dev['R'].get('utc')} +/- {_num(dev['R'].get('sigma_s'), 3)} (1 sigma).")

    start, end = _utc(fit.get('searched_start_utc')), _utc(fit.get('searched_end_utc'))
    lines = [
        f'#{FORM} - {software}',
        '#Event',
        f"#Occultation: {('POSITIVE' if ev else 'NEGATIVE') if fit else ''}",
        f'#DATE: {form_date(t_pred or t_event)}',
        f'#PREDICTTIME: {form_date(t_pred) if t_pred else ""}',
        f'#STAR: {star}',
        f'#ASTEROID: {asteroid}',
        f'#Nr: {number}',
        '#OBSERVER',
        f"#Observer1: {observers[0] if observers else ''}",
        f"#Observer2: {observers[1] if len(observers) > 1 else ''}",
        f'#moreObs: {more}',
        f"#Observatory: {st.get('station') or cfg.get('station') or ''}",
        f"#E-mail: {cfg.get('email') or ''}",
        '#Address: ',
        '#OBSERVING_STATION',
        '#NearestCity: ',
        '#Countrycode: ',
        '#Coordinates LAT +/-DD MM SS.S  LON +/-DDD MM SS.S ',
        f'#Latitude: {_dms(lat, 2)}',
        f'#Longitude: {_dms(lon, 3)}',
        f"#Altitude: {_num(alt, 0) if alt is not None else ''}",
        '#Notes: ',
        '#Datum _blank=WGS84 N=NAD1927 E=ED1950 T=Tokyo G=GB1936 *=unspecified, or other',
        '#Datum: ',
        '#Teleskop _=unstated 1=Refractor 2=Newtonian 3=SCT 4=Dobsonian 5=Binoculars 6=Other 7=None '
        '8=eVscope ',
        f'#Telescope: {tel_code}',
        '#Aperture in cm',
        f"#Aperture: {_num(float(aperture) / 10, 1) if aperture else ''}",
        '#FocalLength in cm',
        f"#FocalLength: {_num(float(focal) / 10, 1) if focal else ''}",
        '#ObservingMethod   _=unspecified a=Analogue & digital video b=Digital SLR-camera video c=Photometer '
        'd=Sequential images e=Drift scan f=Visual g=Other ',
        f'#ObservingMethod: {method}',
        '#Observation',
        f'#StartObs: {_hms(start)}',
        '#D D=Main Star d=second Star G=satellite main star g=satellite 2nd star N=ring  M=non detection '
        '+time hh:mm:ss.s',
        f"#D: {'D' + d_t if d_t else ''}",
        f'#Acc_D: {d_acc}',
        '#R R=Main Star r=second Star B=satellite main star b=satellite 2nd star N=ring  M=non detection '
        '+time hh:mm:ss.s',
        f"#R: {'R' + r_t if r_t else ''}",
        f'#Acc_R: {r_acc}',
        f'#EndObs: {_hms(end)}',
        f'#Duration: {duration}',
        f"#Exp_Time: {_num(exposure, 3) if exposure else ''}",
        '#Timesource  _=unspecified a=GPS b=NTP c=Telephone (fixed or mobile) d=Radio time signal '
        'e=Internal clock of recorder f=Stopwatch g=Other',
        f"#Timesource: {TIME_SOURCE.get(t_source, '')}",
        f'#Camera: {camera}',
        f'#Signal/Noise: {snr}',
        '#Weatherconditions',
        '#Wind: ',
        '#Temperature: ',
        '#Transparency 1=Clear 2=Fog 3=Thin cloud <2 [mag loss <2 mag.] 4=Thick cloud >2 [mag loss >2 mag. '
        '5=Broken opaque cloud [that is, observed thru gaps in the cloud] 6=Star faint 7=By averted vision',
        '#Transparency: ',
        '#Stability _=unstated 1=Steady 2=Slight flickering 3=Strong flickering ',
        '#Stability: ',
        f"#Comments: {' '.join(comments)}",
        '#',
        '#EXTRA_FIELDS',
        f"#Feed: {pred.get('source') or ''}",
        '#MpcObsCode: -',
        f"#Prediction: {'yes' if pred else 'no'}",
        f"#ProbabilityPercent: {_num(chance, 1)}",
        f"#PredictedDurationSec: {_num(pred.get('duration_s'), 1)}",
        '#DistanceCentralLineKm: ',
        '#PathWidthKm: ',
        f"#StarMag: {_num(target.get('gmag') or pred.get('star_mag'), 1)}",
        '#StarAltDeg: ',
        '#StarAzDeg: ',
        '#StarConstellation: ',
        f"#AsteroidMag: {_num(pred.get('asteroid_mag'), 1)}",
        '#AsteroidDiameterKm: ',
        f"#CombinedMag: {_num(pred.get('combined_mag'), 1)}",
        f"#DeltaMag: {_num(pred.get('mag_drop'), 1)}",
        '#Moon: ',
        f"#TelescopeType: {TELESCOPE_NAME.get(tel_code, '')}",
        f"#MountModel: {eq.get('mount') or cfg.get('mount') or ''}",
        '#MountMotorDrive: ',
        f"#StartObsAccSec: {_num(tm.get('accuracy_s'), 3)}",
        f"#EndObsAccSec: {_num(tm.get('accuracy_s'), 3)}",
        '#FieldOfView:',
        '#CameraGainDb: ',
        f"#CameraBinning: {f'{bx}x{by}' if bx and by else ''}",
        f"#CameraWidthHeight: {f'{width}x{height}' if width and height else ''}",
        f"#CameraRecordingFormat: {st.get('format') or ''}",
        f"#ImageSensor: {eq.get('sensor') or ''}",
        f"#TimeSource: {tm.get('source_text') or t_source}",
        '#TimeInserter: -',
        '#FrameGrabber: -',
        f"#RecordingSoftware: {st.get('recorder') or ''}",
        f'#LightcurveExtractionSoftware: {extraction}',
        f'#LightcurveAnalysisSoftware: {software} (step fit)',
        f"#ErrorInTime: {f' +/- {max(accs):.3f} s' if accs else ''}",
        '#StarMagnitudeInV: ',
        '#StarMagnitudeInR: ',
        f"#MaxDuration: {_num(pred.get('max_duration_s'), 1)}",
        f"#MagnitudeDrop: {_num(ev.get('delta_mag'), 3) if ev else ''}",
        '#MagnitudeDropInR: ',
        '#EventRank: ',
        f"#Probability: {_num(chance, 1)}",
        f"#ExtraComments: {' '.join(extra)}",
    ]
    return '\n'.join(lines) + '\n'


def write_report(path: str | Path, event: dict, observer: dict | None = None, acc_ci: float = 0.95,
                 time_source_default: str = 'GPS') -> Path:
    """Write the IOTA-ES report form of an event.json record.

    Args:
        path (str | pathlib.Path): the file.
        event (dict): the event.json record.
        observer (dict | None): the config's [observer].
        acc_ci (float): confidence level of the D / R accuracy.
        time_source_default (str): time source when the recording names none.

    Returns:
        pathlib.Path: the file written.
    """
    path = Path(path)
    path.write_text(report_text(event, observer, acc_ci, time_source_default), encoding='utf-8')
    return path
