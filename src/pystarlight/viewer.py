"""Minimal matplotlib viewer: step through a movie, see the timestamp, place apertures, run.

    pystarlight analyze OTEVideo/run_1/run_1.ravf      (also: pystarlight-view)
    pystarlight analyze                    (no movie: file dialog)
    pystarlight analyze --auto [--target STAR] [--batch] RUN.ravf
                                           (solve, place apertures, run; --batch: no window)

Mouse   left click     add aperture (snaps to the star's brightest pixels; the first is the
                       target, later ones references)
        right click    remove the nearest aperture (also Delete / Backspace, the Mac's delete key)
Keys    left / right   previous / next frame      page up / down  -/+ 25 frames
        home / end     first / last frame
        t r c k        give the aperture under the mouse a role (defaults; set in the config):
                       t target, r reference, c check star, k sky (star-free)
        Y G W R        curve colour of the aperture in the result plot: yellow, green, grey; R =
                       automatic (red is the target's). Shift keys. After a run the result plot
                       follows role and colour keys live. analysis.mode = "pymovie": PyMovie's colours
        u              auto-center the nearest aperture on its fitted peak
        n              rename nearest aperture (text box at the top: Enter applies, Esc cancels)
        1 / 2          show the aperture under the mouse in zoom view 1 / 2 (right side)
        a              run the analysis from this frame to the end (phot button: photometry)
        A, Auto ap     automatic apertures: the star typed in the star field as the target (else the
                       recording's TARGET-STAR), references picked over the field ([auto] in the config)
        e              send the report (<movie>.report.json, light curve, log, plots; a PySyzygos
                       without that route: <movie>.event.json) to PySyzygos (also Send)
        s / l          save / load apertures (<movie>.apertures.json)
        p              plate-solve again (cached as <movie>.wcs.fit; automatic on opening when cached
                       or solved offline with ASTAP or solve-field; uploads to nova.astrometry.net only
                       on p or --auto)
        i              identify the stars in the apertures (local Gaia catalogue, SIMBAD); also automatic
        N              star names on the image on / off (also the Names button)
        Esc            stop plate solving / star identification (Run then skips the names)
        ctrl+o         open another movie (also the Open button; a FITS frame opens its folder)
Toolbar zoom/pan works as usual.

Results are written next to the movie: <movie>.csv (PyMovie layout, opens in PyOTE),
<movie>.pystarlight.csv (all columns), <movie>-summary(-mag).pdf/png, <movie>.event.json,
<movie>.report.txt (IOTA-ES report form), <movie>.report.json (Tangra's JSON report),
<movie>.analysis-log.txt, the IOTA North America submission files in a folder
YYYYMMDD_<number>_<name>_<Last>_POS|NEG/ (iotana.py), ...
Settings come from the config file (pystarlight config init / show).
"""

from __future__ import annotations

import json
import os
import sys
import threading
import warnings
from pathlib import Path
from typing import Optional

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.widgets import Button

from . import __version__, plot
from . import config as config_mod
from .calibrate import Calibration

# the movie window and its helpers live in fieldview; their names stay importable from here
from .fieldview import (  # noqa: F401
    AP_FIELDS,
    CURVE_COLORS,
    DIFFR_AUTO_FRACTION,
    DIFFR_LABELS,
    FITS_SUFFIXES,
    LIVE_ZOOM_INTERVAL,
    MARKER_COLOR,
    MOVIE_PATTERNS,
    NAV_KEYS,
    PHOT_LABELS,
    PYMOVIE_KEYS,
    SINGLE_LABELS,
    STAR_APERTURE_ROLES,
    TARGET_PHOT_LABELS,
    TOP_BAR,
    FieldViewer,
    QuickTextBox,
    ask_movie_path,
    free_matplotlib_keys,
    gui_problem,
    load_aperture_stars,
    load_apertures,
    readings_of,
    readout_text,
    run_analysis,
    save_apertures,
    tk_hint,
)


class Viewer(FieldViewer):
    """pystarlight analyze: the movie window (FieldViewer) with the occultation result: step fit,
    double-star labels, cloud check, diffraction fit, prediction, figures, event.json, IOTA-ES and
    JSON reports, sending to PySyzygos."""

    def __init__(self, path: str, cfg: Optional[dict] = None, calibration: Optional[Calibration] = None):
        """Open the movie for an occultation analysis.

        Args:
            path (str): movie file or FITS folder.
            cfg (dict | None): the configuration; None loads the private config.
            calibration (Calibration | None): dark / flat masters; None: the config's clips.
        """
        self.step_fit = None          # steps.StepFit of the target in the last result plot
        self._summary_fig = None      # its result plot (updated live by role / colour keys)
        self._summary_mag_fig = None  # the same in magnitudes
        self._hist_fig = None         # magnitude histograms of the target's levels and references
        self._mag_band = ''           # catalogue band of the magnitude plots ('G', 'V' or '')
        self._diffraction = None      # (step fit, DiffractionFit, compare rows, geometry) when enabled
        self._diffraction_fig = None  # step fit vs diffraction fit figure
        self._prediction = None       # the PySyzygos favorite of this recording (prediction.lookup)
        self._prediction_state = ''   # '' not asked yet, 'pending', 'done'
        self._event_args = None       # write_event's arguments of the last result (re-written later)
        super().__init__(path, cfg, calibration)

    def option_buttons(self):
        """The occultation options in the top bar: single-event search and diffraction fit.

        Returns:
            None
        """
        # diffraction-aware event fit after the step fit: off / auto (when it matters) / on
        self._diffr_button = Button(self.fig.add_axes(TOP_BAR['diffr']),
                                    DIFFR_LABELS[self.diffraction_mode()])
        self._diffr_button.on_clicked(lambda e: self.cycle_diffraction())
        single = bool(self.cfg['analysis'].get('step_single_event', False))
        self._single_button = Button(self.fig.add_axes(TOP_BAR['1-event']), SINGLE_LABELS[single])
        self._single_button.on_clicked(lambda e: self.toggle_single_event())

    def row_buttons(self) -> list:
        """The Send button after Run.

        Returns:
            list[tuple[str, callable, float]]: [('Send', callback, width)].
        """
        return [('Send', lambda e: self.send_event(), 0.065)]

    def cheat_lines(self) -> list:
        """The cheat sheet's line for key e.

        Returns:
            list[str]: ['e send report'].
        """
        return ['e send report']

    def after_result(self, lc):
        """After the result plot: the status line with the files and events, then the field stack,
        the Tangra / movie exports (FieldViewer.after_result) and the automatic send.

        Args:
            lc (LightCurves): the run's result.

        Returns:
            None
        """
        csv = self.path.with_suffix('.csv')
        formats = ", ".join(self.cfg["plot"]["formats"])
        self.say(f'wrote {csv.name}, {self.event_path().name}, {self.path.stem}.report.json / .txt, '
                 f'{self.path.stem}-summary[-mag], '
                 f'-mag-hist ({formats}); '
                 + (f"IOTA-NA files in {Path(self._iota_na['folder']).name}/ "
                    f"({len(self._iota_na['warnings'])} checks in _form-entries.txt); "
                    if getattr(self, '_iota_na', None) else '')
                 + f'{self.photometry_summary(lc)}'
                 f'roles and Y G W R now update the plot; {self.step_summary()}')
        print(self.step_summary())
        super().after_result(lc)
        if (self.cfg.get('pysyzygos_observations') or {}).get('auto_send'):
            self.send_event()

    def toggle_single_event(self):
        """1-event button (EXPERIMENTAL): [analysis] step_single_event. When the step fit finds no event,
        search the strongest dip of any width and keep it as one D/R event when noise makes it less often
        than step_single_fap (steps.single_event). Applies at once to a result on screen.

        Returns:
            None
        """
        a = self.cfg['analysis']
        a['step_single_event'] = not a.get('step_single_event', False)
        self._single_button.label.set_text(SINGLE_LABELS[a['step_single_event']])
        self.say('single-event search (experimental): ' + (
            f"on: without an event, the strongest dip of any width is kept when its false-alarm "
            f"probability is below {float(a.get('step_single_fap', 0.01)):g}" if a['step_single_event']
            else 'off'))
        if self._lc is not None and self._event_args is not None:
            self.show_result()

    def diffraction_mode(self) -> str:
        """The diffraction fit's mode from [diffraction] mode (an older enabled = true counts as 'on').

        Returns:
            str: 'off', 'auto' or 'on'.
        """
        dc = self.cfg.setdefault('diffraction', {})
        mode = dc.get('mode')
        if isinstance(mode, bool):
            mode = 'on' if mode else 'off'
        mode = str(mode or '').strip().lower()
        if mode not in DIFFR_LABELS:
            mode = 'on' if dc.get('enabled') else 'off'
        return mode

    def cycle_diffraction(self):
        """Diffraction button: off -> auto -> on. With a result on screen the new mode applies at once (the
        fit runs in the background).

        Returns:
            None
        """
        order = list(DIFFR_LABELS)
        mode = order[(order.index(self.diffraction_mode()) + 1) % len(order)]
        self.cfg['diffraction']['mode'] = mode
        self._diffr_button.label.set_text(DIFFR_LABELS[mode])
        self.say('diffraction fit: ' + {
            'off': 'off (step fit only)',
            'auto': 'auto: when it matters (double-star steps, or Fresnel scale + star >= '
                    f'{DIFFR_AUTO_FRACTION:.0%} of a frame)',
            'on': 'on: after every step fit (Fresnel diffraction, finite star, band, exposure)'}[mode])
        if mode != 'off' and self.step_fit is not None and self._event_args is not None:
            self.start_diffraction()

    # ---------------------------------------------------------------- send to PySyzygos

    def send_event(self):
        """e / Send: the report to PySyzygos' observation GUI (report_push.push_report: its
        connection file, else the config), in the background: <movie>.report.json with the light
        curve, the analysis log and the plots; a PySyzygos without the report route yet: the
        <movie>.event.json as before. Its answer ('msg') goes to the job line. Not running: the
        event.json is copied into its inbox."""
        from . import report_push as rp
        path = self.event_path()
        if not path.exists():
            self.say_job(f'no {path.name} yet: press a (Run) first')
            return
        conn = rp.connection(self.cfg)      # PySyzygos' connection file, or the config
        if conn['source'] == 'none' and not conn['inbox']:
            self.say_job(rp.no_connection_message(conn))
            return
        job = getattr(self, '_send_job', None)
        if job is not None and job.is_alive():
            return
        self._send_msg = f'sending {path.name} ...'

        def work():
            try:
                from . import json_report as jr
                stem = self.path.stem
                plots = [self.path.with_name(stem + suffix + '.png')
                         for suffix in ('-summary-mag', '-summary', '-mag-hist', '-diffraction')]
                self._send_msg = rp.push_report(path, conn, jr.report_path(self.path),
                                                self.path.with_suffix('.csv'), jr.log_path(self.path), plots)
            except Exception as e:          # never let the token into a message: only the error type
                self._send_msg = f'not sent: {type(e).__name__}'
        self._send_job = threading.Thread(target=work, daemon=True)
        self._send_job.start()
        self.say_job(self._send_msg)
        self._send_timer = self.fig.canvas.new_timer(interval=300)
        self._send_timer.add_callback(self._poll_send)
        self._send_timer.start()

    def _poll_send(self):
        if self._send_job.is_alive():
            return
        self._send_timer.stop()
        self.say_job(self._send_msg)
        print(self._send_msg)

    def show_result(self):
        """The occultation result of the last run: magnitude curves and step fit, the summary figures (flux
        and magnitudes), the magnitude histograms, event.json and the reports; then the prediction and
        the diffraction fit in the background. Drawn again in open windows.

        Returns:
            bool | None: False when nothing could be shown (no target / references; the reason was said).
        """
        lc = self._lc
        target, refs = self._target_and_refs()
        if target is None:
            self.say('no target: none of the apertures has the target role; t over the occulted star, '
                     'then run again')
            return False
        gone = [n for n in [target, *refs] if n not in lc.columns]
        if gone:
            self.say(f'not in the last run: {", ".join(gone)} (Run again to include them)')
            return False
        if not refs:
            self.say(f'no reference stars: nothing to normalise {target} with; mark some (r over a '
                     'star, or Auto ap) and run again')
            return False
        colors = {a.name: plot.APERTURE_COLORS[a.color] for a in self.apertures if a.color in CURVE_COLORS}
        window = self.cfg['analysis']['normalize_window']
        checks = [a.name for a in self.apertures if a.role == 'check' and a.name in lc.columns]
        refs, checks = self.unsaturated(target, refs, checks)
        mags, label, steps = self._magnitude_curves(lc, target, refs, window, checks)
        self.step_fit = steps[0]
        pc = self.cfg['plot']
        self._summary_args = (lc, target, refs, window, colors)
        self._draw_summary('_summary_fig', '-summary', {})
        self._mag_summary_kw = {'mags': mags, 'mag_label': label, 'steps': steps}
        self._draw_summary('_summary_mag_fig', '-summary-mag', self._mag_summary_kw)
        fig = self._hist_fig
        reuse = fig is not None and plt.fignum_exists(fig.number)
        with plot.style(**{'savefig.dpi': pc['dpi']}):
            fig = plot.mag_histograms(lc, mags, target, refs, steps[0], mag_label=label, colors=colors,
                                      checks=checks, title=self._result_title(target),
                                      fig=fig if reuse else None)
            plot.save(fig, str(self.path.with_name(self.path.stem + '-mag-hist')), pc['formats'])
        if reuse:
            fig.canvas.draw_idle()
        else:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                fig.show()
        self._hist_fig = fig
        self._diffraction = None
        self._event_args = (lc, target, refs, checks, steps)
        self.write_event(lc, target, refs, checks, steps)
        self.start_prediction()
        self.start_diffraction()

    def _draw_summary(self, attr, suffix, kw):
        """One summary figure of the last result (plot.summary), drawn again in its window if that is still
        open, saved as <movie><suffix>; the magnitude one with the step fit and the prediction.

        Args:
            attr (str): attribute holding the figure ('_summary_fig', '_summary_mag_fig').
            suffix (str): file name suffix ('-summary', '-summary-mag').
            kw (dict): more plot.summary arguments (mags, mag_label, steps).

        Returns:
            None
        """
        lc, target, refs, window, colors = self._summary_args
        pc = self.cfg['plot']
        if 'steps' in kw:
            kw = {**kw, 'band': self._mag_band, 'prediction': self.prediction_lines()}
        fig = getattr(self, attr)
        reuse = fig is not None and plt.fignum_exists(fig.number)
        with plot.style(**{'savefig.dpi': pc['dpi']}):
            fig = plot.summary(lc, self.image, self.apertures, target, refs, window=window,
                               bin_size=pc['bin_size'], title=self._result_title(target), colors=colors,
                               fig=fig if reuse else None, **kw)
            plot.save(fig, str(self.path.with_name(self.path.stem + suffix)), pc['formats'])
        if reuse:
            fig.canvas.draw_idle()
        else:
            with warnings.catch_warnings():    # non-GUI backends (tests) cannot show
                warnings.simplefilter('ignore')
                fig.show()
        setattr(self, attr, fig)

    def start_prediction(self):
        """The PySyzygos prediction of this recording (prediction.lookup: its server, else its local
        favorites.csv), once per movie in the background; then the magnitude summary again (with the
        prediction box), event.json "prediction" and a status line with observed - predicted.

        Returns:
            None
        """
        if self._prediction_state or not (self.cfg.get('prediction') or {}).get('enabled', True):
            return
        from datetime import timedelta

        from .movie import object_name
        lc, target = self._event_args[0], self._event_args[1]
        date = next((d for d in lc.date if d), '')
        if not date:
            return
        from . import prediction as pr
        t = plot.seconds(lc)
        day = pr.parse_utc(date + 'T00:00:00')
        if day is None:
            return
        first = day + timedelta(seconds=float(np.nanmin(t)))
        last = day + timedelta(seconds=float(np.nanmax(t)))
        meta = getattr(lc, 'metadata', {}) or {}
        name, _, asteroid = self.recorded_target()
        asteroid = asteroid or object_name(meta, self.path)
        fs = self.ap_stars.get(target)
        stars = [name, *((fs.name, *fs.ids.values()) if fs is not None else ()),
                 (self.marker or {}).get('name', '')]
        cfg = self.cfg
        self._prediction_state = 'pending'

        def done(res, err):
            """Keep the prediction and redraw / rewrite with it (GUI thread).

            Args:
                res (dict | None): prediction.lookup's result.
                err (Exception | None): its error.

            Returns:
                None
            """
            self._prediction_state = 'done'
            if err is not None:
                self.say_job(f'PySyzygos prediction: {err}')
                return
            used = self.step_min_drop()
            self._prediction = res
            if res is None:
                print(f'{self.path.name}: no PySyzygos prediction for {asteroid or "this recording"}')
                return
            if self._event_args and self.step_min_drop() > used:   # a stricter step fit now
                print(f'{self.path.name}: step fit again with a minimum drop of '
                      f'{100 * self.step_min_drop():.0f} % (prediction {res["mag_drop"]:.2f} mag)')
                self.show_result()
            elif self._event_args:
                self._draw_summary('_summary_mag_fig', '-summary-mag', self._mag_summary_kw)
                if self._diffraction and self._diffraction[0] is self._event_args[4][0]:
                    self._draw_diffraction()
                self.write_event(*self._event_args)
            msg = '; '.join(self.prediction_lines() or [])
            print(msg)
            self.say_job(msg)
        self._background('prediction', lambda: pr.lookup(cfg, asteroid, stars, first, last), done)

    def step_min_drop(self) -> float:
        """The step fit's minimum drop as a fraction of the flux: [analysis] step_min_drop_mag, or with a
        PySyzygos prediction step_min_drop_predicted x its predicted flux drop (in flux, not mag: a
        predicted 13 mag would ask more than any noise-limited bottom shows), the larger.

        Returns:
            float: fraction 0..1.
        """
        from .steps import min_drop_fraction
        a = self.cfg['analysis']
        own = min_drop_fraction(float(a.get('step_min_drop_mag', 0.0) or 0.0))
        share = float(a.get('step_min_drop_predicted', 0.0) or 0.0)
        pred = (self._prediction or {}).get('drop_fraction')
        return max(own, share * pred) if pred and share > 0 else own

    def prediction_report(self) -> Optional[dict]:
        """prediction.compare of the last result's step fit with the PySyzygos prediction.

        Returns:
            dict | None: the comparison; None without a prediction or step fit.
        """
        if not self._prediction or not self._event_args:
            return None
        from . import prediction as pr
        from . import steps as st
        lc, *_, (fit, m0) = self._event_args
        date = next((d for d in lc.date if d), '')
        return pr.compare(self._prediction, st.event_report(fit, date, m0, self._mag_band))

    def prediction_lines(self) -> Optional[list[str]]:
        """The prediction and the observation with O-C (prediction.describe) for the figure.

        Returns:
            list[str] | None: two lines; None without a prediction.
        """
        from . import prediction as pr
        cmp = self.prediction_report()
        return pr.describe(cmp) if cmp else None

    def start_diffraction(self):
        """The diffraction-aware fit (diffraction.from_steps) of the step fit's main event, by [diffraction]
        mode, in the background (JPL Horizons gives distance and shadow speed unless the config does);
        then the <movie>-diffraction figure (step fit vs diffraction fit), event.json "diffraction_fit"
        and a status line with the time differences.

        Returns:
            None
        """
        dc = self.cfg.get('diffraction', {}) or {}
        mode = self.diffraction_mode()
        fit = self.step_fit
        if mode == 'off' or fit is None:
            return
        kinds = [tr.kind for tr in fit.transitions]
        if 'D' not in kinds or 'R' not in kinds:
            if mode == 'on':
                self.say_job('diffraction fit: the step fit found no D / R event')
            return
        from . import diffraction as dif
        double = dc.get('double_star', 'auto')
        double = 'auto' if str(double).lower() == 'auto' else str(double).lower() in ('true', '1', 'yes')
        try:
            ds, rs, double_pattern = dif.event_steps(fit, double)
        except ValueError as e:
            if mode == 'on':
                self.say_job(f'diffraction fit: {e}')
            return
        from .station import movie_format, station_of
        lc = self._lc
        meta = getattr(lc, 'metadata', {}) or {}
        site = station_of(meta, movie_format(self.path))['site']
        site = site if 'lat' in site else None
        asteroid = self.recorded_target()[2] or str(meta.get('OBJNAME') or meta.get('OBJECT') or '').strip()
        date = next((d for d in lc.date if d), '')
        mid = (min(x.time for x in ds) + max(x.time for x in rs)) / 2

        def work():
            """Geometry, band and the fit (background thread); 'auto' skips the fit when a sharp step is good
            enough.

            Returns:
                tuple: (DiffractionFit | None, compare rows | None, geometry dict).
            """
            dist = float(dc.get('distance_au') or 0)
            speed = float(dc.get('shadow_speed_km_s') or 0)
            geo = {'source': 'config'}
            if dist <= 0 or speed <= 0:
                from .wcs.asteroid import julian_day, parse_asteroid, shadow_geometry
                body = parse_asteroid(asteroid) if asteroid else None
                if body is None:
                    raise ValueError('no asteroid named in the recording: set [diffraction] distance_au '
                                     'and shadow_speed_km_s')
                jd = julian_day(date, plot.hms(mid))
                if jd is None:
                    raise ValueError('no recording date for JPL Horizons: set [diffraction] distance_au '
                                     'and shadow_speed_km_s')
                geo = shadow_geometry(body, jd, site)
                dist = dist if dist > 0 else geo['distance_au']
                speed = speed if speed > 0 else geo['speed_km_s']
            wl = float(dc.get('wavelength_nm') or 600.0)
            qe = str(dc.get('qe_table') or '').strip()
            teff = float(dc.get('star_teff') or 0) or None
            band = dif.Band.from_table(Path(qe).expanduser(), teff=teff) if qe else dif.Band.monochromatic(wl)
            dia = dif.star_diameter_km(float(dc.get('star_diameter_mas') or 0), dist)
            geo.update({'distance_au': dist, 'shadow_speed_km_s': speed})
            scale_s = (dif.fresnel_scale_km(band.effective_nm, dist) + dia) / speed
            geo['diffraction_scale_s'] = scale_s
            if mode == 'auto' and not double_pattern and scale_s < DIFFR_AUTO_FRACTION * fit.dt:
                return None, None, geo                  # auto: a sharp step is good enough here
            dfit = dif.from_steps(fit, dist, speed, band=band, double=double, diameter_km=dia,
                                  limb=float(dc.get('limb_darkening', 0.6)),
                                  fit_diameter=bool(dc.get('fit_star_diameter', False)))
            trials = int(dc.get('mc_trials', 100) or 0)
            if trials > 0:
                dif.monte_carlo(dfit, trials)
            return dfit, dif.compare(fit, dfit), geo

        def done(res, err):
            """Draw and record the diffraction fit, unless a newer result replaced its step fit (GUI thread).

            Args:
                res (tuple | None): work()'s result.
                err (Exception | None): its error.

            Returns:
                None
            """
            if err is not None:
                self.say_job(f'diffraction fit: {err}')
                return
            if self.step_fit is not fit:            # a newer result plot superseded this one
                return
            dfit, rows, geo = res
            if dfit is None:
                self._diffraction = None
                self.say_job(f"diffraction auto: not needed, Fresnel scale + star last "
                             f"{1000 * geo['diffraction_scale_s']:.1f} ms < {DIFFR_AUTO_FRACTION:.0%} of the "
                             f"{1000 * fit.dt:.0f} ms frame ({geo['distance_au']:.2f} au, "
                             f"{geo['shadow_speed_km_s']:.1f} km/s); 'diffr: on' fits anyway")
                return
            self._diffraction = (fit, dfit, rows, geo)
            self._draw_diffraction()
            if self._event_args:
                self.write_event(*self._event_args)
            self.say_job(self.diffraction_summary())
        self._background('diffraction', work, done)

    def _draw_diffraction(self):
        """The <movie>-diffraction figure of the last diffraction fit (plot.diffraction_compare, with the
        step fit's levels, DNR and the prediction), drawn again in its window if still open.

        Returns:
            None
        """
        fit, dfit, rows, _ = self._diffraction
        lc, target, *_, (_, m0) = self._event_args
        fig = self._diffraction_fig
        reuse = fig is not None and plt.fignum_exists(fig.number)
        pc = self.cfg['plot']
        with plot.style(**{'savefig.dpi': pc['dpi']}):
            title = self._result_title(target) + ': step fit vs diffraction fit'
            fig = plot.diffraction_compare(lc, fit, dfit, rows, title=title, fig=fig if reuse else None,
                                           m0=m0, band=self._mag_band, prediction=self.prediction_lines())
            plot.save(fig, str(self.path.with_name(self.path.stem + '-diffraction')), pc['formats'])
        if reuse:
            fig.canvas.draw_idle()
        else:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                fig.show()
        self._diffraction_fig = fig

    def diffraction_summary(self) -> str:
        """'diffraction fit: D +12.3 ms, R -8.1 ms vs the step fit (...)' of the last result.

        Returns:
            str: the summary ('' without a diffraction fit).
        """
        if not self._diffraction:
            return ''
        _, dfit, rows, geo = self._diffraction
        diffs = ', '.join(f"{r['kind']} {1000 * r['difference']:+.1f} ms" for r in rows)
        extra = f"; primary's share {dfit.flux_ratio[0]:.2f}" if dfit.flux_ratio else ''
        if dfit.flux_ratio is not None and dfit.components()[0]['ambiguous']:
            extra += ' (D-R pairing ambiguous, see figure)'
        if dfit.mc:
            extra += f"; MC {dfit.mc['trials']} trials"
        return (f"diffraction fit: {diffs} vs the step fit ({geo['distance_au']:.2f} au, "
                f"{geo['shadow_speed_km_s']:.2f} km/s from {geo['source']}{extra}; chi2/dof "
                f"{dfit.chi2 / max(dfit.dof, 1):.2f})")

    def event_path(self) -> Path:
        """The movie's event record, <movie>.event.json.

        Returns:
            Path: the file (it need not exist).
        """
        return self.path.with_name(self.path.stem + '.event.json')

    def write_event(self, lc, target, refs, checks, steps) -> dict:
        """<movie>.event.json: object, target star, references and check stars, and the step fit of the
        target (steps.event_report: levels in flux and magnitude, D/R times in UTC with errors,
        durations), with prediction, diffraction fit, station and photometry notes; also the IOTA-ES and
        JSON reports. Written with every result plot.

        Args:
            lc (LightCurves): the run.
            target (str): target aperture.
            refs (list of str): references used.
            checks (list of str): check stars used.
            steps (tuple): (StepFit, m0) of the target.

        Returns:
            dict: the record written.
        """
        from dataclasses import asdict
        from datetime import datetime, timezone

        from . import steps as st
        from .movie import object_name
        from .station import movie_format, station_of

        def clean(v):                       # JSON: no NaN, no numpy scalars
            """A value made JSON-safe: no NaN, no numpy scalars, unknown types as text; dicts, lists walked.

            Args:
                v: any value.

            Returns:
                the same structure with JSON-safe values.
            """
            if isinstance(v, dict):
                return {str(k): clean(x) for k, x in v.items()}
            if isinstance(v, (list, tuple)):
                return [clean(x) for x in v]
            if isinstance(v, (np.integer, int)) and not isinstance(v, bool):
                return int(v)
            if isinstance(v, (np.floating, float)):
                return float(v) if np.isfinite(v) else None
            if isinstance(v, (str, bool)) or v is None:
                return v
            return str(v)

        def star(name):
            """One aperture's entry: role, catalogue star, astrometry check.

            Args:
                name (str): aperture name.

            Returns:
                dict: the entry.
            """
            d = {'aperture': name, 'role': self._role_of(name)}
            fs = self.ap_stars.get(name)
            if fs is not None:
                d.update({k: getattr(fs, k) for k in ('name', 'ids', 'gmag', 'vmag', 'ra', 'dec', 'source',
                                                      'sep_arcsec')})
            ck = self.ap_checks.get(name)
            if ck is not None:
                d['astrometry'] = asdict(ck)
            return d
        fit, m0 = steps
        date = next((d for d in lc.date if d), '')
        t = plot.seconds(lc)
        meta = getattr(lc, 'metadata', {}) or {}
        station = station_of(meta, movie_format(self.path))
        if station['integrity'] == 'changed':
            print(f'{self.path.name}: station data changed after recording (STATION-DIGEST differs)')
        if station.get('warnings'):         # an odd / incomplete recording: say it every time
            msg = f"WARNING {self.path.name}: " + '; '.join(station['warnings'])
            print(msg)
            self.say_job(msg + ' (see event.json recording.station.warnings)')
        report = st.event_report(fit, date, m0, self._mag_band)
        tm = station['timing']
        base = {'time_base_accuracy_s': tm.get('accuracy_s'), 'time_source': tm.get('source', ''),
                'camera_delay_s': tm.get('camera_delay_s'),
                'camera_delay_applied': tm.get('delay_applied', False),
                'trigger_delay_applied': tm.get('trigger_delay_applied'),
                **getattr(self, '_time_base', {})}
        report['time_base'] = base
        for ev in report['events']:         # sigma_s / duration_sigma_s are the fit's alone
            ev.update(base)
        rec = {
            'software': f'PyStarLight {__version__}',
            'created_utc': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'movie': self.path.name,
            'object': object_name(meta, self.path),
            'target': star(target),
            'candidate': (self.ap_stars[target].name if target in self.ap_stars else '') or '',
            'marked_star': self.marker,
            'references': [star(r) for r in refs],
            'checks': [star(c) for c in checks],
            'recording': {'date': date, 'first_utc': plot.hms(np.nanmin(t)),
                          'last_utc': plot.hms(np.nanmax(t)), 'rows': len(t), 'metadata': meta,
                          'station': station, 'site_source': station['site'].get('source', 'none'),
                          **{k: station['site'][k] for k in ('gps_fix', 'satellites', 'hdop', 'position_utc')
                             if k in station['site']}},
            'light_curve': {'pyote_csv': self.path.with_suffix('.csv').name,
                            'all_columns_csv': self.path.with_suffix('.pystarlight.csv').name},
            'photometry': {'normalize_window': self.cfg['analysis']['normalize_window'],
                           'saturation': getattr(self, '_saturation', None),
                           'magnitudes': 'm = m0 - 2.5 log10(flux), flux = target signal / smoothed '
                                         'ensemble of the references',
                           'band': self._mag_band,
                           **({'choice': self._lc.photometry} if getattr(self._lc, 'photometry', None)
                              else {}),
                           **({'cloud_correction': self._cloud} if getattr(self, '_cloud', None) else {})},
            'step_fit': report,
            **({'prediction': self.prediction_report()} if self._prediction else {}),
            **({'diffraction_fit': self._diffraction_report(date)}
               if self._diffraction and self._diffraction[0] is fit else {}),
            'notes': ['times are mid-exposure: the time stamps as recorded, shifted by '
                      'step_fit.time_base.shift_to_mid_exposure_s (from timestamp_reference; the '
                      'CSV files keep the recorded stamps); the step fit takes the exposure as the '
                      'frame interval; no camera delay correction by the analysis',
                      'when the step fit finds no event, step_fit.events is empty (searched from '
                      'searched_start_utc to searched_end_utc)',
                      'step model is sharp: no diffraction or stellar diameter',
                      'sigma_s: the larger of the chi^2 + 1 half width and the Monte Carlo scatter'],
        }
        rec = clean(rec)
        try:
            with open(self.event_path(), 'w') as f:
                json.dump(rec, f, indent=1)
        except OSError as e:
            self.say_job(f'could not write {self.event_path().name}: {e}')
        self.write_iotaes(rec)
        self.write_json_report(rec, lc, target, refs, checks)
        self.write_iota_na(rec, lc, target, refs, checks)
        return rec

    def lc_info(self, lc, target, refs, checks) -> dict:
        """Facts of the light curve for the JSON report and the log: valid points of the target, the frames
        analysed (whole movie or a part), comparison stars, the time stamps' check.

        Args:
            lc (LightCurves): the run.
            target (str): target aperture.
            refs (list of str): references.
            checks (list of str): check stars.

        Returns:
            dict: the facts.
        """
        from .timestamps.timing import check_timing
        info: dict = {'comparison_stars': len(refs) + len(checks),
                      'from_overlay': any(s is not None for s in (lc.time_score or []))}
        col = lc[target] if target in lc.columns else {}
        sig = np.asarray(col.get('signal', []), dtype=float)
        info['points'] = int(np.isfinite(sig).sum())
        frames = np.asarray(col.get('frame', []))
        if frames.size:
            info['frames_from'], info['frames_to'] = int(frames.min()), int(frames.max())
            info['whole'] = info['frames_from'] == 0 and info['frames_to'] >= self.n - 1
        if lc.time:
            rep = check_timing(lc.time)
            info['time_base_ok'] = bool(rep.ok) if np.isfinite(rep.step) else None
            info['timing_summary'] = rep.summary()
        return info

    def write_json_report(self, rec: dict, lc, target, refs, checks):
        """[output] json_report: <movie>.report.json (Tangra's JSON report, json_report.build) and
        <movie>.analysis-log.txt (this analysis' log), rewritten with every event.json.

        Args:
            rec (dict): the event record.
            lc (LightCurves): the run.
            target (str): target aperture.
            refs (list of str): references used.
            checks (list of str): check stars used.
        """
        if not (self.cfg.get('output', {}) or {}).get('json_report', True):
            return
        from . import json_report as jr
        try:
            info = self.lc_info(lc, target, refs, checks)
            report = jr.build(rec, info, (self.cfg.get('output', {}) or {}).get('time_source_default', 'GPS'))
            jr.write(jr.report_path(self.path), report)
            jr.write_log(jr.log_path(self.path),
                         jr.log_text(rec, report, getattr(self, '_messages', []), info))
        except (OSError, ValueError, KeyError, TypeError) as e:
            self.say_job(f'could not write {jr.report_path(self.path).name}: {e}')

    def write_iota_na(self, rec: dict, lc, target, refs, checks):
        """[output] iota_na_package: the IOTA North America submission files in <movie folder>/<base>/
        (iotana.write_package: <base>.csv with at most 4 labelled curves, _normalized.csv, the result
        figure, notes, flash tag, this analysis' log and the NA Report Form entries), rewritten with every
        event.json.

        Args:
            rec (dict): the event record.
            lc (LightCurves): the run.
            target (str): target aperture.
            refs (list of str): references used.
            checks (list of str): check stars used.

        Returns:
            dict | None: iotana.write_package's result, None when off or failed.
        """
        oc = self.cfg.get('output', {}) or {}
        if not oc.get('iota_na_package', True):
            return None
        from . import iotana
        from . import json_report as jr
        from .timestamps.timing import check_timing
        fig = self.path.with_name(self.path.stem + '-summary-mag.png')
        try:
            timing = check_timing(lc.time).summary() if lc.time else ''
        except (ValueError, TypeError):
            timing = ''
        try:
            res = iotana.write_package(
                self.path, rec, lc, target, list(refs), list(checks), self.cfg.get('observer') or {},
                station=int(oc.get('iota_na_station', 0) or 0), normalized=getattr(self, '_fit_flux', None),
                figure=fig, log=jr.log_path(self.path),
                csv_kw={'at_frame': self.index, 'wcs': self.wcs, 'stars': self.all_stars(),
                        'notes': self.measure_saturation(lc)},
                timing_summary=timing, report=jr.report_path(self.path))
        except (OSError, ValueError, KeyError, TypeError) as e:
            self.say_job(f'could not write the IOTA-NA files: {e}')
            return None
        self._iota_na = res
        return res

    def write_iotaes(self, rec: dict):
        """[output] iotaes_report: <movie>.report.txt, the IOTA-ES report form drafted from the event
        record and the config's [observer] (iotaes.report_text); rewritten with every event.json.

        Args:
            rec (dict): the event record.
        """
        oc = self.cfg.get('output', {}) or {}
        if not oc.get('iotaes_report', True):
            return
        from . import iotaes
        path = iotaes.report_path(self.path)
        try:
            iotaes.write_report(path, rec, self.cfg.get('observer') or {},
                                float(oc.get('iotaes_acc_ci', 0.95)), oc.get('time_source_default', 'GPS'))
        except (OSError, ValueError) as e:
            self.say_job(f'could not write {path.name}: {e}')

    def _diffraction_report(self, date: str) -> dict:
        """event.json "diffraction_fit": times (UTC) of the diffraction-aware fit with 1 sigma and their
        difference to the step fit, levels, double-star share, settings and geometry.

        Args:
            date (str): YYYY-MM-DD of the times.

        Returns:
            dict: the entry ({} without a diffraction fit).
        """
        _, dfit, rows, geo = self._diffraction
        return {
            'model': 'Fresnel diffraction (bar model, incoherent band sum), limb-darkened star, box '
                     'exposure; double star: two components with own D/R (diffraction.py)',
            'events': [{'kind': r['kind'], 'utc': plot.hms(r['diffraction']), 'date': date,
                        'sigma_s': r['diffraction_sigma'], 'sigma_fit_s': r['diffraction_sigma_fit'],
                        'sigma_mc_s': r['diffraction_sigma_mc'], 'step_fit_utc': plot.hms(r['step']),
                        'step_fit_sigma_s': r['step_sigma'], 'difference_s': r['difference']}
                       for r in rows],
            'components': dfit.components(),
            'monte_carlo': dfit.mc,
            'baseline_flux': list(dfit.baseline), 'bottom_flux': list(dfit.bottom),
            'primary_light_share': list(dfit.flux_ratio) if dfit.flux_ratio else None,
            'star_diameter_km': list(dfit.diameter_km) if dfit.diameter_km else None,
            'chi2_per_dof': dfit.chi2 / max(dfit.dof, 1),
            'settings': dfit.settings,
            'geometry': geo,
            'notes': 'times mid-exposure as the step fit; sigma_s = max(sigma_fit_s: covariance scaled by '
                     'max(1, chi2/dof), sigma_mc_s: 16-84 % half width of refits of the model plus AR(1) '
                     'noise like the residuals); edges assumed perpendicular to the path (shadow speed = '
                     'v_perp); components: chord = duration x shadow speed; ambiguous: the light share is '
                     'too close to 0.5 to tell which R belongs to which D (alternative pairing given)',
        }

    def _magnitude_curves(self, lc, target, refs, window, others=()):
        """Magnitude curves and step fit for the magnitude summary: on the Gaia G scale of the identified
        references (V if none has G), else relative to the references (normalize.magnitudes). The step
        fit (steps.fit_steps, cloud check, optional single-event search, star labels) is of the target's
        flux relative to the same ensemble, so m = m0 - 2.5 log10(flux).

        Args:
            lc (LightCurves): the run (after set_time_base).
            target (str): target aperture.
            refs (list of str): references.
            window (int): smoothing window of the ensemble in rows.
            others (iterable of str): further apertures to include (check stars).

        Returns:
            tuple: ({name: magnitudes}, y-axis label, (StepFit, m0)).
        """
        from . import normalize as nz
        from . import steps as st
        ref_mags, band = self.reference_magnitudes(refs)
        self._mag_band = band
        a = self.cfg['analysis']
        signals, t = self.corrected_signals(lc, target, refs, others)
        mags, calibrated = nz.magnitudes(signals, refs, ref_mags, window=window)
        ens, m0, _ = nz.ensemble(signals, refs, ref_mags, window=window)
        flux = np.asarray(signals[target], dtype=float) / ens
        self._fit_flux = flux                   # the target as the step fit sees it (IOTA-NA normalized CSV)
        fit = st.fit_steps(t, flux, min_drop=self.step_min_drop())
        fit = self._check_steps(fit, t, signals, refs, window)
        if not fit.transitions and a.get('step_single_event', False):      # experimental
            one = st.single_event(t, flux, fap=float(a.get('step_single_fap', 0.01)),
                                  min_drop=self.step_min_drop())
            if one is not None:
                one.rejected = fit.rejected + one.rejected
                one = self._check_steps(one, t, signals, refs, window)
            if one is not None and one.transitions:
                fit = one
                s = one.single
                print(f"single-event search: z {s['z']:.1f}, false-alarm probability {s['fap']:.3f} "
                      f"({s['simulations']} AR(1) simulations), {s['width']} rows")
        self._label_stars(fit)
        label = f'{band} in mag' if calibrated else '\u0394mag to the references in mag'
        return mags, label, (fit, m0)

    @property
    def double_file(self) -> Path:
        """<movie>.double.json: hints on a double star and the D / R order by hand (doublestar).

        Returns:
            Path: the file (it need not exist).
        """
        return self.path.with_name(self.path.stem + '.double.json')

    def _label_stars(self, fit):
        """Which star each step belongs to (doublestar.label -> fit.stars, D1 / R2 ... in figures,
        event.json, the JSON report's secondStar): when the fit has more than one D or R, or
        <movie>.double.json gives hints or the order by hand. A plain D and R stays D / R.

        Args:
            fit (StepFit): the step fit (fit.stars set or left None).

        Returns:
            None
        """
        from . import doublestar
        kinds = [tr.kind for tr in fit.transitions]
        hints = None
        try:
            hints = doublestar.load_hints(self.double_file)
        except (OSError, ValueError) as e:
            self.say_job(f'{self.double_file.name}: {e}')
        if hints is None and kinds.count('D') < 2 and kinds.count('R') < 2:
            return
        try:
            fit.stars = doublestar.label(fit, hints)
        except ValueError as e:                 # an order by hand that does not fit the steps
            self.say_job(f'{self.double_file.name}: {e}')
            fit.stars = doublestar.label(fit, None) if len(kinds) > 2 else None
        lab = fit.stars
        if lab is not None and not lab.consistent and lab.source != 'user':
            fit.stars = None                    # plain D / R as before, the reason said
            msg = 'stars: ' + '; '.join(lab.notes)
            print(msg)
            self.say_job(msg)
        elif lab is not None:
            msg = plot.star_line(lab) + ''.join(f'; {n}' for n in lab.notes)
            print(msg)
            self.say_job(msg)

    def _check_steps(self, fit, t, signals, refs, window):
        """[analysis] step_cloud_check: the steps that look like clouds left out (clouds.check_steps);
        "auto": only when the references show clouds (clouds.cloudy).

        Args:
            fit (StepFit): the step fit.
            t (numpy.ndarray): row times in s.
            signals (dict): {name: signal per row}, the references included.
            refs (list of str): references.
            window (int): the ensemble's smoothing window in rows.

        Returns:
            StepFit: the fit, without the cloud steps when the check ran.
        """
        a = self.cfg['analysis']
        mode = str(a.get('step_cloud_check', 'auto')).lower()
        if mode in ('off', 'false', 'no', '0') or not fit.transitions:
            return fit
        from . import clouds
        if mode == 'auto' and not clouds.cloudy(signals, refs, fit.dt, window,
                                                float(a.get('step_cloudy_below', 0.8))):
            return fit
        fit = clouds.check_steps(fit, t, signals, refs, window=window,
                                 max_ramp_s=float(a.get('step_max_ramp_s', 1.0)),
                                 cloud_window_s=float(a.get('step_cloud_window_s', 60.0)),
                                 cloudy_below=float(a.get('step_cloudy_below', 0.8)),
                                 cloudy_min_dnr=float(a.get('step_cloudy_min_dnr', 2.5)),
                                 cloudy_min_drop=float(a.get('step_cloudy_min_drop', 0.5)))
        for r in fit.rejected:
            print(f"step left out: {r['kind']} {plot.hms(r['time'])} UTC, change "
                  f"{100 * r['change_fraction']:.0f} %, DNR {r['dnr']:.1f}: {'; '.join(r['reasons'])}")
        return fit

    def step_summary(self) -> str:
        """'step fit: D at 04:24:13.012 UTC +- 0.011 s (...); R at ...' of the last result plot.

        Returns:
            str: the summary ('' before a result).
        """
        fit = getattr(self, 'step_fit', None)
        if fit is None:
            return ''
        if not fit.transitions:
            return 'step fit: no event' + (f' ({len(fit.rejected)} step(s) left out as clouds)'
                                           if fit.rejected else '')
        m0 = self._event_args[4][1] if self._event_args and self._event_args[4][0] is fit else 0.0
        one = getattr(fit, 'single', None)
        how = (f"single-event search (experimental, false-alarm {one['fap']:.3f}, z {one['z']:.1f}): "
               if one else 'step fit: ')
        out = how + '; '.join(plot._event_text(fit, i, m0, self._mag_band)
                              for i in range(len(fit.transitions)))
        if fit.rejected:
            out += f'; left out {len(fit.rejected)} step(s) that look like clouds (see the figure)'
        return out


def main(argv=None):
    """Command line of `pystarlight analyze`: open the viewer on a movie, or run it without a window
    (--batch).

    Args:
        argv (list[str] | None): arguments without the program name (None: sys.argv).

    Returns:
        int | None: exit code: 1 when no window can open or no movie was chosen, with --batch that of
            `run_batch`; None after the window was closed.

    Raises:
        SystemExit: wrong arguments, or --help.
    """
    import argparse
    p = argparse.ArgumentParser(prog='pystarlight analyze', description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('movie', nargs='?', help='movie file or FITS folder (default: file dialog)')
    p.add_argument('--config', help='config file (default: see pystarlight-config path)')
    p.add_argument('--calibration', help='.npz from Calibration.save() (default: [calibration] in config)')
    p.add_argument('--auto', action='store_true',
                   help='plate solve, place the target and references ([auto] in the config), run')
    p.add_argument('--target', metavar='STAR',
                   help='the target star for --auto (implies it): a catalogue or SIMBAD name or RA Dec; '
                        "default: the viewer's star field, else the recording's TARGET-STAR")
    p.add_argument('--batch', action='store_true',
                   help='no window: run (with --auto or the saved apertures), write the results, exit')
    a = p.parse_args(argv)
    cfg = config_mod.load(a.config)
    if a.batch:
        if not a.movie:
            p.error('--batch needs a movie')
        plt.switch_backend('agg')
        Viewer.batch = True
    else:
        problem = gui_problem()
        if problem:                     # say it plainly instead of a silent fallback
            print(problem, file=sys.stderr)
            return 1
    # Qt backends on Wayland: silence a harmless focus warning (see capture/qt.py)
    os.environ['QT_LOGGING_RULES'] = ';'.join(
        r for r in (os.environ.get('QT_LOGGING_RULES'), 'qt.qpa.wayland.textinput=false') if r)
    movie = a.movie or ask_movie_path()
    if not movie:
        return 1
    # --calibration overrides the config; otherwise [calibration] clips are stacked on the first run
    v = Viewer(movie, cfg, Calibration.load(a.calibration) if a.calibration else None)
    if a.auto or a.target:
        v.request_auto(a.target, run=True)
    if a.batch:
        return v.run_batch()
    plt.show()


if __name__ == '__main__':
    sys.exit(main())
