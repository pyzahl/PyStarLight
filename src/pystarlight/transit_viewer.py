"""pystarlight transit (EXPERIMENTAL): exoplanet transits and other long, shallow dips.

    pystarlight transit RUN.ravf               the movie window of Analyze (apertures, roles, plate
                                               solve, Run); the result is a transit fit, not a step fit
    pystarlight transit LC.fits | LC.csv       fit a light-curve file (TESS / Kepler from MAST, or a
                                               table of time in days, flux [, error]); no window
    options: --period DAYS, --fit-period, --fit-ld, --baseline N, --column SAP_FLUX, --show

The movie window is Analyze's (fieldview.FieldViewer: same keys, buttons and files: <movie>.csv,
.pystarlight.csv, apertures); only the result differs: the target over its references (clouds and
saturated stars handled as in Analyze), fitted with transit.fit, drawn by transit_plot.figure.
Results next to the movie / file: <name>-transit (pdf/png), <name>.transit.json.
Settings: [transit] in the config (pystarlight config show).
"""

from __future__ import annotations

import json
import os
import sys
import warnings
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.widgets import Button

from . import __version__, plot
from . import config as config_mod
from . import transit as tr
from . import transit_plot as tplot
from .calibrate import Calibration
from .fieldview import TOP_BAR, FieldViewer, ask_movie_path, gui_problem

BASELINE_LABELS = {0: 'base: const', 1: 'base: linear', 2: 'base: quadr'}
LD_LABELS = {False: 'LD: fixed', True: 'LD: fit'}


def transit_settings(cfg: dict) -> dict:
    """The [transit] table with defaults filled in.

    Args:
        cfg (dict): the configuration (config.load()).

    Returns:
        dict: period_days, limb_darkening_law, limb_darkening, fit_limb_darkening, baseline_order,
        airmass, bin_minutes, window_durations.
    """
    tc = dict(cfg.get('transit') or {})
    tc.setdefault('period_days', 0.0)
    tc.setdefault('limb_darkening_law', 'quadratic')
    tc.setdefault('limb_darkening', list(tr.DEFAULT_LD.get(tc['limb_darkening_law'], (0.4, 0.26))))
    tc.setdefault('fit_limb_darkening', False)
    tc.setdefault('baseline_order', 1)
    tc.setdefault('airmass', True)
    tc.setdefault('bin_minutes', 5.0)
    tc.setdefault('window_durations', 3.0)
    return tc


def fit_kwargs(tc: dict) -> dict:
    """Keyword arguments of transit.fit from the [transit] settings.

    Args:
        tc (dict): transit_settings(cfg), possibly changed by command-line options.

    Returns:
        dict: period, law, u, fit_ld, baseline_order, window.
    """
    period = float(tc.get('period_days') or 0.0)
    return {'period': period if period > 0 else None, 'law': str(tc['limb_darkening_law']),
            'u': tuple(float(x) for x in tc['limb_darkening']), 'fit_ld': bool(tc['fit_limb_darkening']),
            'baseline_order': int(tc['baseline_order']), 'window': float(tc['window_durations'])}


def utc_text(jd: float) -> str:
    """A Julian date (UTC) as 'YYYY-MM-DD hh:mm:ss.s UTC'.

    Args:
        jd (float): Julian date in UTC.

    Returns:
        str: the date and clock time.
    """
    from astropy.time import Time
    return Time(jd, format='jd', scale='utc').iso[:21] + ' UTC'


def time_record(fit: tr.TransitFit, offset: float, system: str, ra: float = np.nan, dec: float = np.nan,
                site: Optional[dict] = None) -> dict:
    """The fit's times on full Julian dates: mid-transit and contacts, UTC and BJD_TDB where possible.

    Args:
        fit (TransitFit): the fit (times in days on the light curve's zero).
        offset (float): days to add for a full Julian date.
        system (str): 'JD_UTC' (movies) or 'BJD_TDB' (mission files) or '' (unknown).
        ra (float): the star's right ascension in degrees (NaN: no barycentric correction).
        dec (float): its declination in degrees.
        site (dict | None): {'lat', 'lon', 'alt_m'} for the barycentric correction of UTC times.

    Returns:
        dict: 'system', 'mid' (full JD on that system), 'mid_err_s', 'mid_bjd_tdb' (when known),
        'mid_utc' (text, JD_UTC only), 'contacts' {T1..T4: full JD}.
    """
    p = fit.params
    out = {'system': system or 'days', 'mid': p.t0 + offset,
           'mid_err_s': 86400 * fit.errors.get('t0', np.nan),
           'contacts': {k: fit.contacts[k] + offset for k in ('T1', 'T2', 'T3', 'T4')
                        if np.isfinite(fit.contacts.get(k, np.nan))}}
    if system == 'JD_UTC':
        out['mid_utc'] = utc_text(p.t0 + offset)
        if np.isfinite(ra) and np.isfinite(dec):
            try:
                out['mid_bjd_tdb'] = float(tr.bjd_tdb(p.t0 + offset, ra, dec, site)[0])
            except Exception as e:      # astropy without its tables: the UTC time stays
                out['bjd_note'] = f'no BJD_TDB: {e}'
    elif system == 'BJD_TDB':
        out['mid_bjd_tdb'] = p.t0 + offset
    return out


def _jsonable(v):
    """A value made JSON-safe: numpy scalars to Python numbers, NaN / inf to None, recursively.

    Args:
        v: any value (dicts and lists are walked).

    Returns:
        the same structure with JSON-safe values.
    """
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, (np.floating, float)):
        return float(v) if np.isfinite(v) else None
    if isinstance(v, np.integer):
        return int(v)
    return v


def write_record(path: Path, rec: dict):
    """Write <name>.transit.json.

    Args:
        path (Path): the output file.
        rec (dict): the record (made JSON-safe here).

    Returns:
        None
    """
    with open(path, 'w') as f:
        json.dump(_jsonable(rec), f, indent=1)


def fit_file(path, cfg: Optional[dict] = None, show: bool = False, column: str = 'PDCSAP_FLUX',
             fit_period: bool = False, **overrides) -> tuple:
    """Fit a light-curve file and write its figure and record next to it.

    Args:
        path (str | Path): TESS / Kepler `*_lc.fits` or a text table (lcfile.read_light_curve).
        cfg (dict | None): the configuration; None loads it.
        show (bool): show the figure in a window as well.
        column (str): flux column of a mission FITS file.
        fit_period (bool): fit the period (several transits needed).
        **overrides: [transit] values replacing the config's (period_days, baseline_order, ...).

    Returns:
        tuple[TransitFit, dict]: the fit and the record written to <name>.transit.json.
    """
    from . import lcfile
    cfg = cfg or config_mod.load()
    tc = {**transit_settings(cfg), **{k: v for k, v in overrides.items() if v is not None}}
    lcf = lcfile.read_light_curve(path, column=column)
    exposure = lcf.exposure or (float(np.median(np.diff(np.sort(lcf.time)))) if lcf.time.size > 1 else 0.0)
    kw = fit_kwargs(tc)
    fit = tr.fit(lcf.time, lcf.flux, lcf.err, exposure=exposure, fit_period=fit_period, **kw)
    times = time_record(fit, lcf.time_offset, lcf.time_system, lcf.ra, lcf.dec)
    path = Path(path)
    stem = path.with_name(path.stem)
    extra = [f"mid-transit  {times['mid']:.5f} {times['system']}"] if lcf.time_offset else []
    title = f'{path.stem}' + (f' - {lcf.name}' if lcf.name else '')
    pc = cfg.get('plot') or {}
    with plot.style(**{'savefig.dpi': pc.get('dpi', 150)}):
        fig = tplot.figure(fit, title=title, bin_minutes=float(tc['bin_minutes']),
                           lines=tplot.result_lines(fit, extra=extra))
        plot.save(fig, str(stem) + '-transit', pc.get('formats', ('pdf', 'png')))
    rec = {'software': f'PyStarLight {__version__} (transit, experimental)',
           'created_utc': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
           'source': {'file': path.name, 'name': lcf.name, 'ra_deg': lcf.ra, 'dec_deg': lcf.dec, **lcf.meta},
           'fit': fit.as_dict(), 'times': times, 'settings': {**tc, 'fit_period': fit_period}}
    write_record(path.with_name(path.stem + '.transit.json'), rec)
    if show:
        plt.show()
    else:
        plt.close(fig)
    return fit, rec


class TransitViewer(FieldViewer):
    """The movie window with a transit fit as its result (EXPERIMENTAL)."""

    window_title = 'PyStarLight transit'
    tool_name = 'pystarlight transit'

    def __init__(self, path: str, cfg: Optional[dict] = None, calibration: Optional[Calibration] = None):
        """Open the movie for a transit analysis.

        Args:
            path (str): movie file or FITS folder.
            cfg (dict | None): the configuration; None loads the private config.
            calibration (Calibration | None): dark / flat masters; None: the config's clips.
        """
        self.transit_fit = None       # transit.TransitFit of the last result
        self._transit_fig = None      # its figure (drawn again in its window)
        self._transit_record = None   # what <movie>.transit.json holds
        cfg = cfg or config_mod.load()
        self.tc = transit_settings(cfg)
        super().__init__(path, cfg, calibration)

    def option_buttons(self):
        """Top bar: baseline order and limb darkening fixed / fitted (both refit a result on screen).

        Returns:
            None
        """
        order = int(self.tc['baseline_order'])
        self._base_button = Button(self.fig.add_axes(TOP_BAR['1-event']), BASELINE_LABELS.get(order, 'base'))
        self._base_button.on_clicked(lambda e: self.cycle_baseline())
        self._ld_button = Button(self.fig.add_axes(TOP_BAR['diffr']),
                                 LD_LABELS[bool(self.tc['fit_limb_darkening'])])
        self._ld_button.on_clicked(lambda e: self.toggle_fit_ld())

    def cheat_lines(self) -> list:
        """The cheat sheet's transit note.

        Returns:
            list[str]: one line about the result.
        """
        return ['result: transit fit']

    def cycle_baseline(self):
        """base button: baseline polynomial constant -> linear -> quadratic; refits a shown result.

        Returns:
            None
        """
        self.tc['baseline_order'] = (int(self.tc['baseline_order']) + 1) % 3
        self._base_button.label.set_text(BASELINE_LABELS[self.tc['baseline_order']])
        self.say(f"baseline: {BASELINE_LABELS[self.tc['baseline_order']].split(': ')[1]} in time"
                 + (' + airmass' if self.tc['airmass'] else ''))
        self.update_result()

    def toggle_fit_ld(self):
        """LD button: limb-darkening coefficients fixed <-> fitted; refits a shown result.

        Returns:
            None
        """
        self.tc['fit_limb_darkening'] = not self.tc['fit_limb_darkening']
        if self.tc['fit_limb_darkening'] and self.tc['limb_darkening_law'] not in ('linear', 'quadratic'):
            self.tc['limb_darkening_law'] = 'quadratic'
            self.tc['limb_darkening'] = list(tr.DEFAULT_LD['quadratic'])
        self._ld_button.label.set_text(LD_LABELS[self.tc['fit_limb_darkening']])
        self.say('limb darkening: ' + ('fitted' if self.tc['fit_limb_darkening'] else
                                       f"fixed {self.tc['limb_darkening_law']} {self.tc['limb_darkening']}"))
        self.update_result()

    def target_radec(self, target: str) -> tuple[float, float]:
        """The target's RA / Dec in degrees: its catalogue star, else the plate solution at the aperture.

        Args:
            target (str): the target aperture's name.

        Returns:
            tuple[float, float]: (ra, dec) in degrees; NaN when neither is known.
        """
        st = self.ap_stars.get(target)
        if st is not None and np.isfinite(getattr(st, 'ra', np.nan)):
            return float(st.ra), float(st.dec)
        ap = next((a for a in self.apertures if a.name == target), None)
        if ap is not None and self.wcs is not None:
            try:
                ra, dec = self.wcs.all_pix2world([[*ap.center]], 0)[0]
                return float(ra), float(dec)
            except Exception:
                pass
        return float('nan'), float('nan')

    def light_curve_days(self, lc, target, refs) -> tuple:
        """The target over its references, on Julian dates.

        Args:
            lc (LightCurves): the run (after set_time_base: mid-exposure times).
            target (str): target aperture.
            refs (list[str]): unsaturated references.

        Returns:
            tuple: (days since the date's 0 h UTC, relative flux, JD of that 0 h, exposure in days).
        """
        from astropy.time import Time

        from . import normalize as nz
        ref_mags, _ = self.reference_magnitudes(refs)
        signals, t = self.corrected_signals(lc, target, refs)
        ens, _, _ = nz.ensemble(signals, refs, ref_mags, window=self.cfg['analysis']['normalize_window'])
        flux = np.asarray(signals[target], float) / ens
        date = next((d for d in lc.date if d), '')
        jd0 = float(Time(date + 'T00:00:00', scale='utc').jd) if date else 0.0
        dt = np.diff(t[np.isfinite(t)])
        exposure = float(np.median(dt)) / 86400.0 if dt.size else 0.0
        return t / 86400.0, flux, jd0, exposure

    def show_result(self):
        """Fit the transit to the last run and draw / save its figure and <movie>.transit.json.

        Returns:
            bool | None: False when nothing could be fitted (the reason was said).
        """
        lc = self._lc
        target, refs = self._target_and_refs()
        if target is None or not refs:
            self.say('a transit fit needs a target (t) and reference stars (r): mark them and Run again')
            return False
        gone = [n for n in [target, *refs] if n not in lc.columns]
        if gone:
            self.say(f'not in the last run: {", ".join(gone)} (Run again to include them)')
            return False
        checks = [a.name for a in self.apertures if a.role == 'check' and a.name in lc.columns]
        refs, _ = self.unsaturated(target, refs, checks)
        days, flux, jd0, exposure = self.light_curve_days(lc, target, refs)
        ra, dec = self.target_radec(target)
        site = self.recording_site()
        am = None
        if self.tc['airmass'] and site and np.isfinite(ra) and jd0:
            try:
                am = tr.airmass(jd0 + days, ra, dec, site)
            except Exception as e:
                self.say_job(f'no airmass: {e}')
        try:
            fit = tr.fit(days, flux, exposure=exposure, airmass=am, **fit_kwargs(self.tc))
        except Exception as e:
            self.say(f'transit fit failed: {e}')
            return False
        self.transit_fit = fit
        times = time_record(fit, jd0, 'JD_UTC', ra, dec, site)
        st = self.ap_stars.get(target)
        name = st.name if st is not None and st.name else target
        extra = [f"UTC          {times['mid_utc']}"]
        if 'mid_bjd_tdb' in times:
            extra.append(f"BJD_TDB      {times['mid_bjd_tdb']:.5f}")
        if am is not None:
            extra.append(f'airmass      {np.nanmin(am):.2f} .. {np.nanmax(am):.2f} (in the baseline)')
        pc = self.cfg['plot']
        reuse = self._transit_fig is not None and plt.fignum_exists(self._transit_fig.number)
        with plot.style(**{'savefig.dpi': pc['dpi']}):
            fig = tplot.figure(fit, title=f'{self.path.stem} - {name}',
                               bin_minutes=float(self.tc['bin_minutes']),
                               lines=tplot.result_lines(fit, time_label=lambda d: plot.hms(86400 * d),
                                                        extra=extra),
                               fig=self._transit_fig if reuse else None)
            plot.save(fig, str(self.path.with_name(self.path.stem + '-transit')), pc['formats'])
        if reuse:
            fig.canvas.draw_idle()
        else:
            with warnings.catch_warnings():    # non-GUI backends (tests) cannot show
                warnings.simplefilter('ignore')
                fig.show()
        self._transit_fig = fig
        self._transit_record = {
            'software': f'PyStarLight {__version__} (transit, experimental)',
            'created_utc': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'movie': self.path.name,
            'target': {'aperture': target, 'name': name, 'ra_deg': ra, 'dec_deg': dec},
            'references': refs, 'site': site, 'fit': fit.as_dict(), 'times': times,
            'cloud_correction': self._cloud, 'saturation': getattr(self, '_saturation', None),
            'time_base': getattr(self, '_time_base', None), 'settings': dict(self.tc)}
        write_record(self.path.with_name(self.path.stem + '.transit.json'), self._transit_record)

    def after_result(self, lc):
        """Status line with the files and the fit, then the stack / exports (FieldViewer.after_result).

        Args:
            lc (LightCurves): the run's result.

        Returns:
            None
        """
        f = self.transit_fit
        msg = (f'wrote {self.path.stem}.csv, {self.path.stem}-transit, .transit.json; '
               f'{self.photometry_summary(lc)}')
        if f is not None:
            msg += (f'transit: mid {plot.hms(86400 * f.params.t0)} UTC +- {86400 * f.errors["t0"]:.0f} s, '
                    f'depth {100 * f.depth:.2f} %, T14 {24 * f.contacts["T14"]:.2f} h')
        self.say(msg)
        print(msg)
        super().after_result(lc)


def main(argv=None) -> int:
    """pystarlight transit: a movie opens the window, a light-curve file is fitted without one.

    Args:
        argv (list[str] | None): command-line arguments; None: sys.argv.

    Returns:
        int: exit code (0 = done).
    """
    import argparse
    p = argparse.ArgumentParser(prog='pystarlight transit', description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('file', nargs='?', help='movie, FITS folder, or light-curve file (.fits table, .csv)')
    p.add_argument('--config', help='config file (default: see pystarlight config path)')
    p.add_argument('--period', type=float, help='orbital period in days ([transit] period_days)')
    p.add_argument('--fit-period', action='store_true', help='fit the period too (several transits)')
    p.add_argument('--fit-ld', action='store_true', help='fit the limb darkening too')
    p.add_argument('--baseline', type=int, help='baseline polynomial order ([transit] baseline_order)')
    p.add_argument('--column', default='PDCSAP_FLUX', help='flux column of a TESS / Kepler file')
    p.add_argument('--show', action='store_true', help='light-curve file: show the figure')
    p.add_argument('--calibration', help='movie: .npz from Calibration.save()')
    p.add_argument('--auto', action='store_true', help='movie: plate solve, place apertures, run')
    p.add_argument('--target', metavar='STAR', help='movie: the target star for --auto')
    p.add_argument('--batch', action='store_true', help='movie: no window (with --auto or saved apertures)')
    a = p.parse_args(argv)
    cfg = config_mod.load(a.config)
    over = {'period_days': a.period, 'baseline_order': a.baseline,
            'fit_limb_darkening': True if a.fit_ld else None}
    from .lcfile import is_light_curve_fits
    path = a.file
    if path and Path(path).is_file() and (Path(path).suffix.lower() in ('.csv', '.txt', '.dat', '.tsv')
                                          or is_light_curve_fits(path)):
        if not a.show:
            plt.switch_backend('agg')
        fit, rec = fit_file(path, cfg, show=a.show, column=a.column, fit_period=a.fit_period, **over)
        print('\n'.join(tplot.result_lines(fit)))
        print(f"wrote {Path(path).stem}-transit, {Path(path).stem}.transit.json")
        return 0
    for k, v in over.items():
        if v is not None:
            cfg.setdefault('transit', {})[k] = v
    if a.batch:
        if not path:
            p.error('--batch needs a movie')
        plt.switch_backend('agg')
        TransitViewer.batch = True
    else:
        problem = gui_problem()
        if problem:
            print(problem, file=sys.stderr)
            return 1
    os.environ['QT_LOGGING_RULES'] = ';'.join(
        r for r in (os.environ.get('QT_LOGGING_RULES'), 'qt.qpa.wayland.textinput=false') if r)
    path = path or ask_movie_path()
    if not path:
        return 1
    v = TransitViewer(path, cfg, Calibration.load(a.calibration) if a.calibration else None)
    if a.auto or a.target:
        v.request_auto(a.target, run=True)
    if a.batch:
        return v.run_batch()
    plt.show()
    return 0


if __name__ == '__main__':
    sys.exit(main())
