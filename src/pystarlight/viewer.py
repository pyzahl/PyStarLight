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
<movie>.analysis-log.txt, ...
Settings come from the config file (pystarlight config init / show).
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import warnings
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.colors import PowerNorm
from matplotlib.patches import Rectangle
from matplotlib.widgets import Button, CheckButtons, RangeSlider, Slider, TextBox

from . import __version__, plot
from . import config as config_mod
from .calibrate import Calibration
from .movie import open_movie
from .photometry import PhotometryConfig, brightest_pixel, circular_mask
from .pipeline import analyze
from .tracking import Aperture

AP_FIELDS = ('name', 'x0', 'y0', 'size', 'color', 'thresh', 'default_mask_radius', 'role')
PYMOVIE_KEYS = {'Y': 'yellow', 'R': 'red', 'G': 'green', 'W': 'white'}
CURVE_COLORS = ('yellow', 'green', 'white')     # global mode: chosen curve colours (red = automatic)
MARKER_COLOR = '#ff3d7f'                        # the star entered in the star field
MOVIE_PATTERNS = '*.ravf *.ser *.adv *.aav *.avi *.mov *.fit *.fits *.fts'
FITS_SUFFIXES = ('.fit', '.fits', '.fts')
NAV_KEYS = ('left', 'right', 'pageup', 'pagedown', 'home', 'end', 'n', 'N', 'a', 's', 'l', 'p', 'i', 'u',
            'e', '1', '2', 'delete', 'backspace')


class QuickTextBox(TextBox):
    """matplotlib's TextBox, but redrawn when the GUI is idle instead of at every key: a full
    redraw of a large frame takes ~0.2 s, so typing stalled."""

    def _rendercursor(self):
        fig = self.ax.figure
        text = self.text_disp.get_text()
        widthtext = text[:self.cursor_index]
        bb_text = self.text_disp.get_window_extent(fig.canvas.get_renderer())
        self.text_disp.set_text(widthtext or ',')
        bb_widthtext = self.text_disp.get_window_extent(fig.canvas.get_renderer())
        if bb_text.y0 == bb_text.y1:                # no text: the cursor gets its height
            bb_text.y0 -= bb_widthtext.height / 2
            bb_text.y1 += bb_widthtext.height / 2
        elif not widthtext:
            bb_text.x1 = bb_text.x0
        else:
            bb_text.x1 = bb_text.x0 + bb_widthtext.width
        self.cursor.set(segments=[[(bb_text.x1, bb_text.y0), (bb_text.x1, bb_text.y1)]], visible=True)
        self.text_disp.set_text(text)
        fig.canvas.draw_idle()


def free_matplotlib_keys(keys):
    """Remove our keys from matplotlib's built-in key bindings (e.g. 'k' = log x axis,
    's' = save dialog, 'left' = back), so they reach the viewer. 'f' (full screen),
    'o' (zoom) and 'q' (quit) keep their matplotlib meaning unless the config uses them."""
    for name in [k for k in plt.rcParams if k.startswith('keymap.')]:
        plt.rcParams[name] = [k for k in plt.rcParams[name] if k not in keys]


_TK_DIALOG = r"""
import sys, tkinter as tk
from tkinter import filedialog
root = tk.Tk()
root.withdraw()
p = filedialog.askopenfilename(title='Open movie', initialdir=sys.argv[1] or None,
                               filetypes=[('Movies, FITS frames', sys.argv[2]), ('All files', '*')])
root.destroy()
print(p or '')
"""


TK_PACKAGES = """\
  Debian / Ubuntu / Raspberry Pi OS:  sudo apt install python3-tk
  Fedora:                             sudo dnf install python3-tkinter
  Arch:                               sudo pacman -S tk
  macOS, Homebrew Python:             brew install python-tk
  (python.org installers for macOS and Windows include Tk; on Windows keep "tcl/tk and IDLE" ticked)"""

UV_REBUILD = "rm -rf .venv && uv sync --python-preference only-managed --extra all"


def tk_hint() -> str:
    """Why there is no Tk, for the Python actually running: in a uv / venv environment built on
    the system's Python (uv takes it when it finds one) the fix is Tk for that Python, or the
    environment rebuilt on uv's own Python (which has Tk; `uv python install` alone does not
    switch an existing .venv)."""
    import platform
    import textwrap
    base = getattr(sys, '_base_executable', None) or sys.executable
    version = platform.python_version()
    in_venv = sys.prefix != sys.base_prefix
    uv_managed = '/uv/python/' in base.replace('\\', '/')
    head = ("PyStarLight's viewer needs Tk (Python's tkinter) for its window and file dialog.\n")
    if in_venv and not uv_managed:
        major_minor = '.'.join(version.split('.')[:2])
        return (head +
                f"This environment ({sys.prefix}) runs on {base} (Python {version}), a Python of the\n"
                "system that has no Tk; uv takes such a Python when it finds one. Either:\n"
                f"  1. add Tk to that Python (for the system's python3; for another version, e.g.\n"
                f"     python{major_minor}-tk), then start again:\n"
                + textwrap.indent(TK_PACKAGES, "     ") + "\n"
                "  2. or rebuild the environment on uv's own Python, which includes Tk (in the\n"
                "     PyStarLight folder; later `uv sync` runs keep it):\n"
                f"       {UV_REBUILD}")
    if uv_managed:
        return (head + f"This Python ({base}, {version}) is uv's own but has no Tk: reinstall it\n"
                f"  uv python install --reinstall {'.'.join(version.split('.')[:2])}\n"
                f"and rebuild the environment:\n  {UV_REBUILD}")
    return (head + f"This Python ({base}, {version}) has none. Install it, then start again:\n"
            + TK_PACKAGES + "\n  or run it from a uv environment on uv's own Python, which includes Tk:\n"
            f"    {UV_REBUILD}")


def gui_problem() -> Optional[str]:
    """Why no viewer window can open (None: one can): matplotlib fell back to a non-interactive
    backend, because tkinter is missing (the usual case on Linux) or there is no display."""
    import matplotlib
    backend = matplotlib.get_backend().lower()
    try:
        from matplotlib.backends import BackendFilter, backend_registry
        non_interactive = backend_registry.list_builtin(BackendFilter.NON_INTERACTIVE)
    except ImportError:                     # matplotlib < 3.9
        from matplotlib import rcsetup
        non_interactive = [b.lower() for b in rcsetup.non_interactive_bk]
    if backend not in non_interactive:
        return None
    if os.environ.get('MPLBACKEND', '').lower() == backend:
        return f'MPLBACKEND={backend} is a non-interactive matplotlib backend: no window'
    try:
        import tkinter  # noqa: F401
    except ImportError:
        return tk_hint()
    return ('no display to open a window on (DISPLAY / WAYLAND_DISPLAY not set: run it on the '
            'desktop, or with ssh -X)')


def ask_movie_path(initial_dir=None) -> Optional[str]:
    """File dialog for a movie; a FITS frame stands for its folder. None if cancelled.

    Qt's own dialog when the viewer runs on a Qt backend, otherwise Tk in a subprocess, so the
    dialog never fights the backend's event loop (Tk and Cocoa in one process hang on macOS)."""
    import matplotlib
    initial = str(initial_dir or '')
    path = ''
    app = None
    if 'qt' in matplotlib.get_backend().lower():
        from matplotlib.backends.qt_compat import QtWidgets
        app = QtWidgets.QApplication.instance()
    if app is not None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            None, 'Open movie', initial, f'Movies, FITS frames ({MOVIE_PATTERNS});;All files (*)')
    else:
        import subprocess
        try:
            r = subprocess.run([sys.executable, '-c', _TK_DIALOG, initial, MOVIE_PATTERNS],
                               capture_output=True, text=True, check=True)
        except (OSError, subprocess.CalledProcessError) as e:
            err = str(getattr(e, 'stderr', '') or e)
            print(tk_hint() if 'tkinter' in err else f'no file dialog: {err}', file=sys.stderr)
            return None
        path = r.stdout.strip()
    if not path:
        return None
    p = Path(path)
    return str(p.parent) if p.suffix.lower() in FITS_SUFFIXES else str(p)


def save_apertures(path, apertures, wcs=None, stars=None):
    """JSON list of apertures; with a plate solution also each centre's RA/Dec (deg, J2000),
    and with `stars` ({aperture name: FieldStar}) the catalogue identification."""
    from dataclasses import asdict
    out = []
    for a in apertures:
        d = {k: getattr(a, k) for k in AP_FIELDS}
        if wcs is not None:
            ra, dec = (float(v) for v in wcs.all_pix2world(*a.center, 0))
            d.update(ra=round(ra, 6), dec=round(dec, 6))
        if stars and a.name in stars:
            d['star'] = asdict(stars[a.name])
        out.append(d)
    with open(path, 'w') as f:
        json.dump(out, f, indent=1)


def load_apertures(path) -> list[Aperture]:
    with open(path) as f:
        return [Aperture(**{k: v for k, v in d.items() if k in AP_FIELDS}) for d in json.load(f)]


def load_aperture_stars(path) -> dict:
    """{aperture name: FieldStar} saved by save_apertures(..., stars=...)."""
    from .wcs.identify import FieldStar
    with open(path) as f:
        return {d['name']: FieldStar(**d['star']) for d in json.load(f) if d.get('star')}


STAR_APERTURE_ROLES = ('target', 'reference', 'check')
PHOT_LABELS = {'auto': 'phot: auto', 'aperture': 'phot: circle', 'optimal': 'phot: optimal'}
DIFFR_LABELS = {'off': 'diffr: off', 'auto': 'diffr: auto', 'on': 'diffr: on'}
# top bar (figure coordinates [left, bottom, width, height]): the star field and its buttons at the
# left, the analysis options at the right; the frame / UTC line (self.info) below it, over the image
TOP_Y, TOP_H = 0.958, 0.032
TOP_BAR = {
    'star': [0.07, TOP_Y, 0.17, TOP_H], 'Set target': [0.245, TOP_Y, 0.065, TOP_H],
    'Auto ap': [0.315, TOP_Y, 0.05, TOP_H], 'T-solve': [0.37, TOP_Y, 0.05, TOP_H],
    'Stack': [0.425, TOP_Y, 0.045, TOP_H],
    'rename': [0.48, TOP_Y, 0.14, TOP_H],                       # shown while renaming (n)
    'phot': [0.64, TOP_Y, 0.075, TOP_H], 'tgt phot': [0.72, TOP_Y, 0.075, TOP_H],
    '1-event': [0.80, TOP_Y, 0.065, TOP_H], 'diffr': [0.87, TOP_Y, 0.065, TOP_H],
}
TARGET_PHOT_LABELS = {'off': 'tgt phot: off', 'auto': 'tgt phot: auto'}        # experimental
SINGLE_LABELS = {False: '1-event: off', True: '1-event: on'}                   # experimental
DIFFR_AUTO_FRACTION = 0.1       # auto: fit when (Fresnel scale + star) / shadow speed >= this x frame
LIVE_ZOOM_INTERVAL = 0.5        # s between zoom-view updates while analysing


def readings_of(value) -> dict:
    """One aperture's measurement as a dict, from either analysis mode's progress values."""
    from .globaltrack import SKY_COLUMNS, STAR_COLUMNS
    if isinstance(value, dict):
        return value
    if isinstance(value, tuple):
        cols = STAR_COLUMNS if len(value) == len(STAR_COLUMNS) else SKY_COLUMNS
        return dict(zip(cols, value))
    return {k: getattr(value, k) for k in ('signal', 'bkavg', 'bkstd', 'mskpx', 'xc', 'yc')}


def readout_text(r: dict, frame=None) -> str:
    """Two short lines for a zoom view: frame and signal; fit (global) or background (PyMovie)."""
    def ok(v):
        return v is not None and np.isfinite(v)
    head = f'fr {frame:.0f}  ' if ok(frame) else ''
    if 'signal' not in r:                                   # sky aperture
        return head + f'sky {r.get("bkavg", np.nan):.0f} ± {r.get("bkstd", np.nan):.1f}'
    line1 = head + f'S {r["signal"]:,.0f}'
    if 'fwhm' in r:                                         # global mode: peak fit
        if ok(r.get('fwhm')):
            line2 = f'fit FWHM {r["fwhm"]:.1f}px  SNR {r["peak_snr"]:.0f}'
            if r.get('dimmed'):
                line2 += '  faded'
            elif not r.get('used'):
                line2 += '  not tracking'
        else:
            line2 = 'fit: no star (faded / lost)'
    else:                                                   # PyMovie mode
        line2 = f'bkg {r["bkavg"]:.0f} ± {r["bkstd"]:.1f}  px {r["mskpx"]:.0f}'
    return line1 + '\n' + line2


def run_analysis(movie_path, apertures, start, stop, cfg, calibration=None, progress=None):
    """Analysis as configured: 'global' when roles are set and mode is global, else PyMovie."""
    a = cfg['analysis']
    with open_movie(str(movie_path)) as mv:
        if a['mode'] == 'global' and any(ap.role in ('target', 'reference', 'check') for ap in apertures):
            from .globaltrack import TARGET_RADII_FWHM, analyze_global
            ret = analyze_global(mv, apertures, start, stop, radius=a['radius'] or None,
                                  radius_fwhm=a['radius_fwhm'],
                                  background=a['background'], search=a['search'],
                                  rotation=a['rotation'], min_snr=a['min_snr'],
                                  dim_fraction=a['dim_fraction'], target_drift=a['target_drift'],
                                  photometry=a['photometry'],
                                  optimal_radius_fwhm=a['optimal_radius_fwhm'],
                                  seeing_frames=a['seeing_frames'],
                                  target_photometry=a.get('target_photometry', 'off'),
                                  target_radii_fwhm=tuple(a.get('target_radii_fwhm') or TARGET_RADII_FWHM),
                                  calibration=calibration, progress=progress)
            mv.close ()
            return ret
        ret = analyze(mv, apertures, start, stop, cfg=PhotometryConfig(), calibration=calibration,
                       progress=progress)
        mv.close()
        return ret


class Viewer:
    def __init__(self, path: str, cfg: Optional[dict] = None, calibration: Optional[Calibration] = None):
        self.cfg = cfg or config_mod.load()
        self.roles = self.cfg['apertures']['roles']
        self.role_keys = {r['key']: name for name, r in self.roles.items()}
        from .wcs.solve import uses_local_solver
        self.local_solver = uses_local_solver(self.cfg['astrometry'])   # offline plate solving
        free_matplotlib_keys(set(self.role_keys) | set(PYMOVIE_KEYS) | set(NAV_KEYS))
        self.path = Path(path)
        self.movie = open_movie(str(path))
        self.n = len(self.movie)
        self.size = int(self.cfg['apertures']['size'])
        self.calibration = calibration
        self.apertures: list[Aperture] = []
        self.index = 0
        self._job: Optional[threading.Thread] = None
        self._jobs = {}               # _background: name -> job (star lookups, auto placement)
        self._progress = (0, 0)
        self._live = None             # (frame, {name: values}) latest result while analysing
        self._live_shown = 0.0
        self._live_frame = None
        self._lc = None               # last analysis result
        self._summary_fig = None      # its result plot (updated live by role / colour keys)
        self._summary_mag_fig = None  # the same in magnitudes
        self._hist_fig = None         # magnitude histograms of the target's levels and references
        self._mag_band = ''           # catalogue band of the magnitude plots ('G', 'V' or '')
        self.step_fit = None          # steps.StepFit of the target in the last result plot
        self._cloud = None            # clouds.sky_correction's outcome of the last result (no factors)
        self._diffraction = None      # (step fit, DiffractionFit, compare rows, geometry) when enabled
        self._diffraction_fig = None  # step fit vs diffraction fit figure
        self._prediction = None       # the PySyzygos favorite of this recording (prediction.lookup)
        self._prediction_state = ''   # '' not asked yet, 'pending', 'done'
        self._event_args = None       # write_event's arguments of the last result (re-written later)
        self._result = None
        self._error = None

        self.fig = plt.figure(figsize=(12, 7.5))
        self.fig.canvas.manager.set_window_title(f'PyStarLight {__version__} - {self.path.name}')
        self.ax = self.fig.add_axes([0.04, 0.24, 0.80, 0.68])     # right margin: key cheat sheet
        self.info = self.fig.text(0.04, 0.93, '', family='monospace', fontsize=10)    # below the top bar
        self.status = self.fig.text(0.04, 0.026, '', fontsize=9, color='0.3')   # own row below the buttons
        # background jobs (plate solve, identification, stacking): own line, never hiding `status`
        self.job_status = self.fig.text(0.04, 0.006, '', fontsize=8, color='0.45')

        frame = self.movie.read(0)
        self.image = frame.image
        self._movie_start = frame.time                 # zero of the figures' time axes (plot.time_zero)
        self._field = plot.field(frame.image)          # without an OSD band and the edges
        self._peak = self._movie_peak(frame.image)     # the levels slider's top end
        self.movie.close()
        self.jump = self.frames_per(10.0)
        # display: levels (auto = zscale, or manual), optional auto per frame, display gamma
        dc = self.cfg.get('display', {})
        self.gamma = float(dc.get('gamma', 1.0))
        self.levels_auto = not isinstance(dc.get('levels', 'auto'), list)
        self.per_frame = bool(dc.get('per_frame', False))
        self.show_names = bool(dc.get('star_names', True))     # star names on the image (N)
        self.lo, self.hi = (self._zscale(frame.image) if self.levels_auto
                            else (float(dc['levels'][0]), float(dc['levels'][1])))
        self.im = self.ax.imshow(frame.image, cmap='gray', interpolation='nearest',
                                 norm=PowerNorm(self.gamma, self.lo, self.hi, clip=True))
        self.patches = []

        vmin, vmax = self._useful_range(frame.image, self.lo, self.hi)
        self._setting_levels = False
        self._lev_range, self._lev_base = (vmin, vmax), vmin - 1.0
        # log scale ("mag"): slider units u = log10(level - base), base just below the field's darkest
        # pixels; the sky and faint stars get most of the length, the knobs stay apart on a faint movie
        self.levels = RangeSlider(self.fig.add_axes([0.12, 0.185, 0.36, 0.022]), 'levels',
                                  0.0, self._to_u(vmax), valinit=(self._to_u(self.lo), self._to_u(self.hi)),
                                  valfmt='%.3f')
        self.levels.on_changed(self._on_levels)
        self._levels_text()
        self.gamma_slider = Slider(self.fig.add_axes([0.12, 0.152, 0.36, 0.022]), 'gamma', 0.2, 3.0,
                                   valinit=self.gamma, valfmt='%.2f')
        self.gamma_slider.on_changed(self._on_gamma)
        self.aperture_size_text = self.fig.text(0.855, 0.5925, f'box {self.size}px', va='center', fontsize=8)
        self._size_minus = Button(self.fig.add_axes([0.912, 0.575, 0.029, 0.035]), '-')
        self._size_minus.on_clicked(lambda e: self.adjust_aperture_size(-2))
        self._size_plus = Button(self.fig.add_axes([0.947, 0.575, 0.029, 0.035]), '+')
        self._size_plus.on_clicked(lambda e: self.adjust_aperture_size(2))
        self._center_all_button = Button(self.fig.add_axes([0.87, 0.537, 0.10, 0.03]), 'Center all')
        self._center_all_button.on_clicked(lambda e: self.center_all_apertures())
        self._fit_frame_button = Button(self.fig.add_axes([0.87, 0.502, 0.10, 0.03]), 'Fit frame')
        self._fit_frame_button.on_clicked(lambda e: self.fit_frame())
        self._auto_button = Button(self.fig.add_axes([0.61, 0.172, 0.05, 0.036]), 'Auto')
        self._auto_button.on_clicked(lambda e: self.auto_levels())
        self._per_frame_box = CheckButtons(self.fig.add_axes([0.665, 0.165, 0.09, 0.05]), ['per frame'],
                                           [self.per_frame])
        self._per_frame_box.on_clicked(self._on_per_frame)
        # photometry for the next run: auto (the better of the two, by the references) / circle / optimal
        self._phot_button = Button(self.fig.add_axes(TOP_BAR['phot']),
                                   PHOT_LABELS.get(self.cfg['analysis']['photometry'], 'auto'))
        self._phot_button.on_clicked(lambda e: self.cycle_photometry())
        # diffraction-aware event fit after the step fit: off / auto (when it matters) / on
        self._diffr_button = Button(self.fig.add_axes(TOP_BAR['diffr']),
                                    DIFFR_LABELS[self.diffraction_mode()])
        self._diffr_button.on_clicked(lambda e: self.cycle_diffraction())
        # experimental: the target's own photometry (next run) and the single-event search (now)
        tp = self.cfg['analysis'].get('target_photometry', 'off')
        self._target_phot_button = Button(self.fig.add_axes(TOP_BAR['tgt phot']),
                                          TARGET_PHOT_LABELS.get(tp, TARGET_PHOT_LABELS['off']))
        self._target_phot_button.on_clicked(lambda e: self.toggle_target_photometry())
        single = bool(self.cfg['analysis'].get('step_single_event', False))
        self._single_button = Button(self.fig.add_axes(TOP_BAR['1-event']), SINGLE_LABELS[single])
        self._single_button.on_clicked(lambda e: self.toggle_single_event())

        self.slider = Slider(self.fig.add_axes([0.2, 0.115, 0.6, 0.025]), 'frame', 0, self.n - 1,
                             valinit=0, valstep=1, valfmt='%d')
        self.slider.on_changed(lambda v: self.show(int(v)))
        self._playing = False
        self._play_timer = self.fig.canvas.new_timer(interval=max(1, round(10000 / self.jump)))
        self._play_timer.add_callback(self.playback_step)
        buttons = [('Open', lambda e: self.open_other(), 0.065),
                   ('|<', lambda e: self.go(0), 0.065),
                   ('-10 s', lambda e: self.step(-self.jump), 0.065),
                   ('<', lambda e: self.step(-1), 0.065),
                   ('Play', lambda e: self.toggle_playback(), 0.075),
                   ('>', lambda e: self.step(1), 0.065),
                   ('+10 s', lambda e: self.step(self.jump), 0.065),
                   ('>|', lambda e: self.go(self.n - 1), 0.065),
                   ('Run', lambda e: self.run(), 0.065),
                   ('Send', lambda e: self.send_event(), 0.065),
                   (self._names_label(), lambda e: self.toggle_names(), 0.085)]
        gap = 0.01
        row_width = sum(width for _, _, width in buttons) + gap * (len(buttons) - 1)
        x = self.ax.get_position().x0 + (self.ax.get_position().width - row_width) / 2
        self._buttons = []
        for label, cb, width in buttons:
            b = Button(self.fig.add_axes([x, 0.055, width, 0.035]), label)
            b.on_clicked(cb)
            self._buttons.append(b)
            if label == 'Play':
                self._play_button = b
            elif label == self._names_label():
                self._names_button = b
            x += width + gap
        self.fig.add_artist(self.cheat_sheet())
        # rename (n): a text box at the top, shown while typing
        self._rename_ax = self.fig.add_axes(TOP_BAR['rename'])
        self._rename_box = QuickTextBox(self._rename_ax, 'new name ')
        self._rename_box.on_submit(self._rename_submit)
        self._rename_ax.set_visible(False)
        self._rename_box.set_active(False)
        self._renaming = None         # the aperture being renamed
        # star field (top): Gaia DR3 / UCAC4 / TYC / HIP name or RA/Dec -> marker; Set target puts
        # the target aperture there
        self._star_ax = self.fig.add_axes(TOP_BAR['star'])
        self._star_box = QuickTextBox(self._star_ax, 'star ')
        self._star_box.on_submit(self._star_submit)
        self._star_setting = False    # set_val submits too: not a lookup then
        self._set_target_ax = self.fig.add_axes(TOP_BAR['Set target'])
        self._set_target_button = Button(self._set_target_ax, 'Set target')
        self._set_target_button.on_clicked(lambda e: self.target_to_marker())
        # Auto: the star typed there as the target (Enter not needed) and references picked (A)
        self._auto_ap_ax = self.fig.add_axes(TOP_BAR['Auto ap'])
        self._auto_ap_button = Button(self._auto_ap_ax, 'Auto ap')
        self._auto_ap_button.on_clicked(lambda e: self.auto_from_field())
        # T-solve: plate solution from the target star in the star field (wcs/target_solve.py), at any
        # time; an empty field is filled with the target the recording names
        self._tsolve_ax = self.fig.add_axes(TOP_BAR['T-solve'])
        self._tsolve_button = Button(self._tsolve_ax, 'T-solve')
        self._tsolve_button.on_clicked(lambda e: self.solve_from_target())
        # Stack: a registered stack of [display] stack_frames frames from the one shown, as frame -1
        self._view_stack_button = Button(self.fig.add_axes(TOP_BAR['Stack']), 'Stack')
        self._view_stack_button.on_clicked(lambda e: self.make_view_stack())
        self.view_stack = None        # SimpleNamespace(image, start, frames, method) once stacked
        self.on_stack = False         # frame -1 shown
        self.marker = None            # the star entered: wcs.identify.find_star dict
        self._marker_artists = []
        self._solved_stack = None     # (wcs, median stack of the solved frames) for the drift
        self._marker_shift = {}       # frame -> (dx, dy) to the solved frames

        # two zoomed aperture views (keys 1 / 2 over an aperture), ~4-5x the main image
        self.zoom_names: list[Optional[str]] = ['target', 'ref1']
        self.zoom_axes, self.zoom_ims, self.zoom_marks = [], [], []
        # room above each view for its three-line title (name + star, star id, RA/Dec)
        for k, (y, hgt) in enumerate(((0.25, 0.18), (0.015, 0.17))):
            zax = self.fig.add_axes([0.855, y, 0.13, hgt])
            zax.set_xticks([])
            zax.set_yticks([])
            zax.set_title(f'{k + 1}: (press {k + 1} over an aperture)', fontsize=8, loc='left')
            self.zoom_axes.append(zax)
            self.zoom_ims.append(zax.imshow(np.zeros((2, 2)), cmap='gray', interpolation='nearest'))
            self.zoom_marks.append([])
        self._track = None            # tracked centres from the last run: {name: (frames, xc, yc)}

        self.fig.canvas.mpl_connect('button_press_event', self.on_click)
        self.fig.canvas.mpl_connect('key_press_event', self.on_key)
        self.timer = self.fig.canvas.new_timer(interval=250)
        self.timer.add_callback(self.poll)

        self.ap_stars = {}            # aperture name -> FieldStar (catalogue identification)
        self.reduction = None         # wcs.reduce.Reduction of the solved stack (local Gaia)
        self.ap_checks = {}           # aperture name -> wcs.reduce.ApertureCheck
        self.frame_mags = None        # wcs.reduce.FrameMags of the frame shown
        self._red_image = None        # the frame the reduction was made on
        if self.aperture_file.exists():
            self.load_aperture_file()
        self.wcs = self.orient = None
        self.stars = []               # brightest stars, identified (wcs.field_stars)
        self._star_marks = []
        self._ident_job = None
        self._ident_msg = ''
        self._skip_ident = False      # Esc: no more catalogue lookups until p / i
        self.load_marker()
        self.show(0)
        keys = ' '.join(f'{r["key"]}:{name}' for name, r in self.roles.items())
        if not self.status.get_text():           # keep a note from loading the apertures
            self.say(f'click: add aperture, right click / Del: remove, roles {keys}, a: run, s/l: save/load')

        # plate solution: RA/Dec under the cursor and field orientation
        self.ax.format_coord = self.format_coord
        self._solve_job = None
        self._solve_msg = ''
        self._auto = None             # request_auto: automatic apertures once solved
        # never uploads on its own: a cached solution is loaded, an offline solver (ASTAP + a star
        # database, or solve-field + index files) solves right away, an upload to nova needs key p
        from .wcs.solve import solution_path
        if self.cfg['astrometry'].get('auto_solve') and (solution_path(self.path).exists()
                                                         or self.local_solver):
            self.start_solve()
        elif self.local_solver:
            self.say_job('no plate solution yet: press p to solve (offline, ASTAP / solve-field)')
        else:
            self.say_job('no plate solution yet: press p to solve (uploads the stacked frames to '
                         'nova.astrometry.net, private)')

    # ---------------------------------------------------------------- display

    @property
    def aperture_file(self) -> Path:
        return self.path.with_suffix('.apertures.json')

    batch = False                     # --batch: no window, messages to the terminal

    STATUS_CHARS = 400          # a status line in the window: one line (the full text to the console)

    @classmethod
    def one_line(cls, msg) -> str:
        """The message as one line for the status rows (anchored at the bottom: more lines would
        grow upwards over the sliders), shortened with '...' to STATUS_CHARS."""
        text = ' '.join(line.strip() for line in str(msg or '').splitlines() if line.strip())
        return text if len(text) <= cls.STATUS_CHARS else text[:cls.STATUS_CHARS - 3].rstrip() + '...'

    def say(self, msg):
        self.status.set_text(self.one_line(msg))
        self.fig.canvas.draw_idle()
        self._print(msg)
        self._remember(msg)

    def _remember(self, msg):
        """The messages since Run, for the analysis log (json_report.log_text): each once, running
        counters left out."""
        text = ' '.join(str(msg or '').split())
        log = self.__dict__.setdefault('_messages', [])
        if not text or text.startswith(('analysing ...', 'starting ...')) or (log and log[-1][1] == text):
            return
        log.append((time.strftime('%H:%M:%S', time.gmtime()), text))
        del log[:-500]

    def _print(self, msg):
        """--batch: each new message once; running counters (elapsed time, frame) left out. A
        message the status row had to shorten: always (console; on Windows the launcher's log)."""
        shortened = msg and self.one_line(msg) != str(msg).strip()
        if not self.batch and shortened and msg != getattr(self, '_printed', None):
            self._printed = msg
            print(msg, flush=True)
            return
        if self.batch and msg and msg != getattr(self, '_printed', None) and not msg.startswith(
                ('analysing ...', 'plate solving (', 'naming stars (', 'identifying:', 'starting ...')):
            self._printed = msg
            print(msg, flush=True)

    def say_job(self, msg):
        """Background jobs (plate solve, identification, stacking): line below the status line."""
        self.job_status.set_text(self.one_line(msg))
        self.fig.canvas.draw_idle()
        self._print(msg)
        self._remember(msg)

    def frames_per(self, seconds: float) -> int:
        """Frames in `seconds`, from the timestamps (else the file's frame rate, else 6 fps,
        typical of the 4-10 fps occultation cameras)."""
        from .timestamps import parse_time
        k = min(10, self.n - 1)
        self.movie = open_movie(str(self.path))
        if k > 0:
            t0, t1 = parse_time(self.movie.read(0).time), parse_time(self.movie.read(k).time)
            if np.isfinite(t0) and np.isfinite(t1) and t1 > t0:
                self.movie.close()
                return max(1, round(seconds * k / (t1 - t0)))
        fps = getattr(self.movie, 'fps', None) or 6.0
        self.movie.close()
        return max(1, round(seconds * fps))

    def cheat_sheet(self):
        from matplotlib.offsetbox import AnchoredOffsetbox, HPacker, TextArea, VPacker

        text_props = {'family': 'monospace', 'fontsize': 8, 'color': '0.25'}
        rows = [TextArea(line, textprops=text_props) for line in (
            'click/r-click add/remove',
            'over an aperture:',
        )]
        for name, role in self.roles.items():
            color = plot.APERTURE_COLORS.get(role['color'], role['color'])
            key = TextArea(role['key'], textprops={
                **text_props,
                'color': color,
                'fontweight': 'bold',
                'bbox': {'boxstyle': 'square,pad=0.15', 'facecolor': 'none',
                         'edgecolor': color, 'linewidth': 0.8},
            })
            rows.append(HPacker(children=[TextArea('  ', textprops=text_props), key,
                                          TextArea(f'  {name}', textprops=text_props)],
                                align='baseline', pad=0, sep=0))
        rows.extend(TextArea(line, textprops=text_props) for line in (
            'u auto-center peak  Del remove',
            'n rename  1 2 zoom view',
            '<- ->  1 frame  PgUp/Dn 25',
            'a run  A auto  s/l save/load',
            'e send report',
            'p plate-solve' + (' (offline)' if self.local_solver else ' (upload)'),
            'i identify  N names',
            'star field: DR3/UCAC4/TYC',
            '  name or RA Dec -> marker',
            'Esc stop solve/naming',
            'ctrl+o open movie',
            'f full screen  o zoom',
            'Y G W R curve colour',
        ))
        content = VPacker(children=rows, align='left', pad=0, sep=1)
        return AnchoredOffsetbox(loc='upper left', child=content, pad=0, borderpad=0, frameon=False,
                                 bbox_to_anchor=(0.855, 0.94), bbox_transform=self.fig.transFigure)

    def step(self, d: int):
        """d frames on (buttons, arrow keys). From frame -1 (the stack) forward to the frame it is
        registered on and on; back from frame 0 to frame -1 when there is a stack."""
        if self.on_stack:
            if d > 0:
                self.go(self.index + d - 1)
            return
        self.go(self.index + d)

    def go(self, i):
        first = -1 if self.view_stack is not None else 0          # frame -1: the stack (Stack button)
        self.slider.set_val(int(np.clip(i, first, self.n - 1)))   # calls show()

    def toggle_playback(self):
        self._playing = not self._playing
        if self._playing:
            if self.index >= self.n - 1:
                self.go(0)
            self._play_button.label.set_text('Pause')
            self._play_timer.start()
        else:
            self._play_timer.stop()
            self._play_button.label.set_text('Play')
            self.update_frame_mags()
            self.draw_apertures()
        self.fig.canvas.draw_idle()

    def playback_step(self):
        if not self._playing:
            return
        if self.index >= self.n - 1:
            self.toggle_playback()
            return
        self.go(self.index + 1)
        if self.index >= self.n - 1:
            self.toggle_playback()

    # ---------------------------------------------------------------- display levels / gamma

    def _movie_peak(self, first, samples: int = 8) -> float:
        """The brightest star's peak (plot.peak) in the star field (no OSD, no edges) of up to
        `samples` frames spread over the movie (self.movie open); the first frame's if reading fails."""
        rows, cols = self._field
        best = plot.peak(first[rows, cols])
        try:
            n = len(self.movie)
            for i in sorted(set(np.linspace(0, n - 1, min(samples, n)).astype(int)) - {0}):
                best = max(best, plot.peak(self.movie.read(int(i)).image[rows, cols]))
        except Exception:                               # noqa: BLE001  a damaged frame: keep what we have
            pass
        return best

    def _zscale(self, image):
        """zscale levels of the star field (an OSD bar or bright text would pull them)."""
        field = getattr(self, '_field', (slice(None), slice(None)))
        try:
            return plot.zscale(image[field])
        except (IndexError, ValueError):                # a frame of another size
            return plot.zscale(image)

    def _useful_range(self, image, lo, hi):
        """Levels slider range: from the field's darkest 0.1 % to the brightest star's peak in the
        movie (_movie_peak; not the OSD's text or a hot pixel), so that on a faint recording the two
        knobs are not squeezed together at the bottom of a range up to the camera's full scale."""
        field = getattr(self, '_field', (slice(None), slice(None)))
        sub = image[field] if np.ndim(image) == 2 else image
        p_lo = float(np.percentile(sub[::2, ::2], 0.1))
        top = getattr(self, '_peak', None)
        if top is None or not np.isfinite(top):
            top = float(np.percentile(sub[::2, ::2], 99.9))
        span = max(hi - lo, 1.0)
        return min(p_lo, lo), max(top, hi + 0.25 * span)

    def _to_u(self, v) -> float:
        """Levels slider position (log scale) of the level v."""
        return float(np.log10(max(float(v) - self._lev_base, 1.0)))

    def _from_u(self, u) -> float:
        """Level at the levels slider position u."""
        return float(self._lev_base + 10.0 ** float(u))

    def _set_levels_range(self, vmin, vmax):
        """The levels slider from vmin to vmax (levels; log scale from just below vmin)."""
        self._lev_range, self._lev_base = (float(vmin), float(vmax)), float(vmin) - 1.0
        self.levels.valmin, self.levels.valmax = 0.0, self._to_u(vmax)
        self.levels.ax.set_xlim(self.levels.valmin, self.levels.valmax)

    def _levels_text(self):
        """The slider's value text in levels, not in its log units, and once stars are identified the
        magnitude of a star whose peak reaches the upper level ('(418, 1288) G10.5', _peak_mag)."""
        m = self._peak_mag(self.hi)
        self.levels.valtext.set_text(f'({self.lo:.0f}, {self.hi:.0f})' + (f' {m[0]}{m[1]:.1f}' if m else ''))

    def _peak_zero_point(self):
        """(band, zero point, sky) for _peak_mag from the identified stars on the frame shown:
        median of mag + 2.5 log10(peak - local sky) (plot.peak in a box around each star, sky the
        median of a larger box); G when any star has it, else V; saturated stars left out. None
        without identified stars. Cached per frame and star list."""
        stars = list(getattr(self, 'stars', []))
        for st in getattr(self, 'ap_stars', {}).values():          # as all_stars, before self.stars exists
            if not any(np.hypot(o.x - st.x, o.y - st.y) < 3 for o in stars):
                stars.append(st)
        stars = [st for st in stars if not st.saturated]
        band = 'G' if any(st.gmag is not None for st in stars) else 'V'
        stars = [st for st in stars if (st.gmag if band == 'G' else st.vmag) is not None]
        key = (id(self.image), len(stars), band)
        if getattr(self, '_zp_cache', (None,))[0] == key:
            return self._zp_cache[1]
        img = np.asarray(self.image, dtype=float)
        h, w = img.shape[:2]
        zps = []
        for st in stars:
            x, y = int(round(st.x)), int(round(st.y))
            if not (0 <= x < w and 0 <= y < h):
                continue
            core = img[max(0, y - 10):y + 11, max(0, x - 10):x + 11]
            sky = float(np.median(img[max(0, y - 25):y + 26, max(0, x - 25):x + 26]))
            p = plot.peak(core) - sky if core.size >= 4 else 0.0
            if p > 0:
                zps.append((st.gmag if band == 'G' else st.vmag) + 2.5 * np.log10(p))
        rows, cols = getattr(self, '_field', (slice(None), slice(None)))
        res = (band, float(np.median(zps)), float(np.median(img[rows, cols][::2, ::2]))) if zps else None
        self._zp_cache = (key, res)
        return res

    def _peak_mag(self, level):
        """(band, magnitude) of a star whose peak reaches `level` (counts), or None (no identified
        stars, or the level at or below the sky)."""
        zp = self._peak_zero_point()
        if zp is None or not level > zp[2]:
            return None
        return zp[0], zp[1] - 2.5 * float(np.log10(level - zp[2]))

    def _norm(self, lo, hi):
        return PowerNorm(self.gamma, lo, max(hi, lo + 1e-6), clip=True)

    def set_levels(self, lo, hi, manual=True):
        """Black / white point of the main image. manual=False: set by auto levels."""
        self.lo, self.hi = float(lo), float(hi)
        if manual:
            self.levels_auto = False
        self._setting_levels = True
        try:
            if hasattr(self, 'levels'):
                ax_min, ax_max = self._lev_range
                if self.lo < ax_min or self.hi > ax_max:      # grow the slider range if needed
                    self._set_levels_range(min(ax_min, self.lo), max(ax_max, self.hi))
                self.levels.set_val((self._to_u(self.lo), self._to_u(self.hi)))
                self._levels_text()
        finally:
            self._setting_levels = False
        self.im.set_norm(self._norm(self.lo, self.hi))
        self.fig.canvas.draw_idle()

    def auto_levels(self):
        """zscale levels of the current frame; back to automatic mode."""
        self.levels_auto = True
        lo, hi = self._zscale(self.image)
        if hasattr(self, 'levels'):                          # also reset a grown slider range
            self._set_levels_range(*self._useful_range(self.image, lo, hi))
        self.set_levels(lo, hi, manual=False)

    def _on_levels(self, val):
        if not self._setting_levels:                          # user dragged: manual levels
            self.set_levels(self._from_u(val[0]), self._from_u(val[1]), manual=True)

    def _on_gamma(self, g):
        self.gamma = float(g)
        self.im.set_norm(self._norm(self.lo, self.hi))
        self.update_zooms()

    def _on_per_frame(self, _label):
        self.per_frame = not self.per_frame
        if self.per_frame:
            self.auto_levels()

    def cycle_photometry(self):
        """Photometry button: the next run's (global mode) photometry, auto -> circle -> optimal.
        Fit frame uses the optimal extraction only when it is set."""
        a = self.cfg['analysis']
        order = list(PHOT_LABELS)
        cur = a['photometry'] if a['photometry'] in order else 'auto'
        a['photometry'] = order[(order.index(cur) + 1) % len(order)]
        self._phot_button.label.set_text(PHOT_LABELS[a['photometry']])
        self.say('photometry: ' + {'auto': 'auto: circle and optimal extraction both measured, the one '
                                           'whose references scatter less is kept',
                                   'aperture': 'circular aperture',
                                   'optimal': 'optimal extraction (Naylor), Gaussian weights of the seeing'
                                   }[a['photometry']])

    def toggle_target_photometry(self):
        """tgt phot button (EXPERIMENTAL): [analysis] target_photometry off <-> auto for the next run."""
        a = self.cfg['analysis']
        a['target_photometry'] = 'off' if a.get('target_photometry', 'off') == 'auto' else 'auto'
        self._target_phot_button.label.set_text(TARGET_PHOT_LABELS[a['target_photometry']])
        self.say('target photometry (experimental, next run): ' + (
            'auto: the target also measured with small circles of the seeing and the optimal extraction, '
            'the quietest kept (aperture correction from the references)' if a['target_photometry'] == 'auto'
            else 'off: the target measured as every star'))

    def toggle_single_event(self):
        """1-event button (EXPERIMENTAL): [analysis] step_single_event. When the step fit finds no event,
        search the strongest dip of any width and keep it as one D/R event when noise makes it less
        often than step_single_fap (steps.single_event). Applies at once to a result on screen."""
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
        """'off', 'auto' or 'on' from [diffraction] mode (an older enabled = true counts as 'on')."""
        dc = self.cfg.setdefault('diffraction', {})
        mode = dc.get('mode')
        if isinstance(mode, bool):
            mode = 'on' if mode else 'off'
        mode = str(mode or '').strip().lower()
        if mode not in DIFFR_LABELS:
            mode = 'on' if dc.get('enabled') else 'off'
        return mode

    def cycle_diffraction(self):
        """Diffraction button: off -> auto -> on. With a result on screen the new mode applies at once
        (the fit runs in the background)."""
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

    def show(self, i):
        if i < 0 and getattr(self, 'view_stack', None) is not None:
            self.show_view_stack()
            return
        self.on_stack = False
        self.index = i
        self.movie = open_movie(str(self.path))
        fr = self.movie.read(i)
        self.image = fr.image
        self.movie.close()
        self.im.set_data(fr.image)
        if self.per_frame and self.levels_auto and hasattr(self, 'levels'):
            self.set_levels(*self._zscale(fr.image), manual=False)
        self._frame_date = (fr.date, fr.time)
        t = f'{fr.date or ""} {fr.time or "(no timestamp)"}'.strip()
        self.info.set_text(f'frame {i:6d} / {self.n - 1}    UTC {t}')
        self.update_frame_mags()
        self.draw_apertures()
        self.update_zooms()

    # ---------------------------------------------------------------- view stack (frame -1)

    def make_view_stack(self, wait: bool = False):
        """Stack button: the mean of [display] stack_frames frames (60) from the frame shown, registered
        on it (stacking.stack_field: phase correlation, hot pixels removed, the calibration applied),
        in the background; then shown as frame -1 (show_view_stack) and kept until the next Stack.
        Deeper than a frame, for placing apertures and finding faint stars by hand. On frame -1 the
        viewer stands on the frame the stack is registered on (self.index): positions picked there
        are that frame's. wait: block until done (tests, --batch)."""
        from .stacking import stack_field
        start = self.view_stack.start if self.on_stack and self.view_stack is not None else self.index
        count = max(2, int(self.cfg.get('display', {}).get('stack_frames', 60) or 60))
        frames = list(range(start, min(self.n, start + count)))
        if len(frames) < 2:
            frames = list(range(max(0, self.n - count), self.n))
            start = frames[0]
        self.say_job(f'stacking {len(frames)} frames from {start} ...')

        def work():
            with open_movie(str(self.path)) as mv:
                st = stack_field(mv, frames=frames, max_frames=len(frames), calibration=self.calibration)
                mv.close()
            img = np.asarray(st.image, dtype=np.float32)
            img = np.where(np.isfinite(img), img, np.nanmedian(img))   # edges the drift left empty
            return SimpleNamespace(image=img, start=frames[0], frames=st.n, method=st.method)

        def done(res, err):
            if err is not None:
                self.say_job(f'stacking failed: {err!r}')
                return
            self.view_stack = res
            self.slider.valmin = -1
            self.slider.ax.set_xlim(-1, self.n - 1)
            self.go(-1)
            self.say_job(f'frame -1 = stack of {res.frames} frames from frame {res.start} '
                         f'({res.method}); > or the frame slider back to the frames')
        job = self._background('view stack', work, done)
        if wait:
            job.thread.join()
            job.poll()

    def show_view_stack(self):
        """Frame -1: the stack, on the frame it is registered on."""
        vs = self.view_stack
        self.on_stack = True
        self.index = vs.start
        self.image = vs.image
        self.im.set_data(vs.image)
        if self.per_frame and self.levels_auto and hasattr(self, 'levels'):
            self.set_levels(*self._zscale(vs.image), manual=False)
        self.info.set_text(f'frame     -1 = stack of {vs.frames} frames {vs.start}-{vs.start + vs.frames - 1}'
                           f' (registered on frame {vs.start})')
        self.update_frame_mags()
        self.draw_apertures()
        self.update_zooms()
        self.fig.canvas.draw_idle()

    def centre_of(self, a) -> tuple[float, float]:
        """Aperture centre in the current frame: tracked position after a run, else placed."""
        if self._track and a.name in self._track:
            frames, xc, yc = self._track[a.name]
            j = int(np.clip(np.searchsorted(frames, self.index), 0, len(frames) - 1))
            if frames[j] == self.index and np.isfinite(xc[j]):
                return float(xc[j]), float(yc[j])
        return a.x0 + a.size / 2 - 0.5, a.y0 + a.size / 2 - 0.5

    def _lc_readings(self, frame) -> dict:
        """{name: readings} of the last analysis at `frame` (empty if not analysed)."""
        lc = self._lc
        if lc is None:
            return {}
        out = {}
        for n in lc.names:
            fr = lc[n]['frame']
            j = int(np.searchsorted(fr, frame))
            if j < len(fr) and fr[j] == frame:
                out[n] = {c: float(v[j]) for c, v in lc[n].items()}
        return out

    def update_zooms(self, image=None, readings=None, frame=None, radius=None):
        """Redraw the zoom views. image/readings/frame: a frame being analysed (live view);
        default: the displayed frame and, after a run, its stored readings. radius: the
        photometry circle to draw (default: the last run's)."""
        if not hasattr(self, 'zoom_axes'):
            return
        live = image is not None
        image = self.image if image is None else image
        frame = self.index if frame is None else frame
        readings = self._lc_readings(frame) if readings is None else readings
        fi = self._lc.frame_info if self._lc is not None else {}
        if radius is None and len(fi.get('radius', ())):
            radius = float(self._lc.frame_info['radius'][0])
        h, w = image.shape
        by_name = {a.name: a for a in self.apertures}
        for k, zax in enumerate(self.zoom_axes):
            for m in self.zoom_marks[k]:
                m.remove()
            self.zoom_marks[k] = []
            a = by_name.get(self.zoom_names[k])
            if a is None and k == 0 and self.zoom_names[k] == 'target':
                a = next((ap for ap in self.apertures if ap.role == 'target'), None)
                if a is None:
                    a = next((ap for ap in self.apertures if ap.color in ('red', 'green')), None)
                if a is None:
                    a = next((ap for ap in self.apertures if ap.role != 'sky'), None)
            if a is None:                       # unassigned, or the aperture was removed
                self.zoom_ims[k].set_data(np.zeros((2, 2)))
                zax.set_title(f'{k + 1}: (press {k + 1} over an aperture)', fontsize=8, loc='left',
                              color='0.3')
                continue
            r = readings.get(a.name, {})
            if np.isfinite(r.get('xc', np.nan)) and np.isfinite(r.get('yc', np.nan)):
                cx, cy = r['xc'], r['yc']
            else:
                cx, cy = self.centre_of(a)
            half = a.size // 2
            x0 = int(np.clip(round(cx) - half, 0, w - a.size))
            y0 = int(np.clip(round(cy) - half, 0, h - a.size))
            cut = image[y0:y0 + a.size, x0:x0 + a.size]
            lo, hi = plot.zscale(cut)
            hi = max(hi, float(np.percentile(cut, 99.5)))      # keep the star's core visible
            im = self.zoom_ims[k]
            im.set_data(cut)
            im.set_norm(PowerNorm(self.gamma, lo, max(hi, lo + 1e-6), clip=True))
            im.set_extent((x0 - 0.5, x0 + a.size - 0.5, y0 + a.size - 0.5, y0 - 0.5))
            zax.set_xlim(x0 - 0.5, x0 + a.size - 0.5)
            zax.set_ylim(y0 + a.size - 0.5, y0 - 0.5)
            col = self.color_of(a)
            self.zoom_marks[k] += [zax.axhline(cy, color=col, lw=0.5, alpha=0.7),
                                   zax.axvline(cx, color=col, lw=0.5, alpha=0.7)]
            if radius and a.role != 'sky':
                from matplotlib.patches import Circle
                self.zoom_marks[k].append(zax.add_patch(Circle((cx, cy), radius, fill=False, ec=col,
                                                               lw=0.6, alpha=0.8)))
            if np.isfinite(r.get('x_fit', np.nan)):             # where the peak fit found the star
                self.zoom_marks[k] += zax.plot([r['x_fit']], [r['y_fit']], '+', color='cyan', ms=7, mew=1)
            if r:
                self.zoom_marks[k].append(zax.text(
                    0.02, 0.02, readout_text(r, frame), transform=zax.transAxes, fontsize=7,
                    color='white', va='bottom', family='monospace',
                    bbox=dict(boxstyle='square,pad=0.2', fc='black', ec='none', alpha=0.6)))
            if live:
                self.zoom_marks[k].append(zax.text(0.98, 0.98, 'live', transform=zax.transAxes, fontsize=7,
                                                   color='orange', ha='right', va='top'))
            if self.wcs is None:
                title = f'{k + 1}: {a.name}  ({cx:.1f}, {cy:.1f})'
            else:       # name (+ star id) / RA Dec; the pixel position is in the cursor readout
                st = self.ap_stars.get(a.name) or next(
                    (st for st in self.stars if np.hypot(st.x - cx, st.y - cy) < max(5, 2 * st.fwhm)), None)
                title = f'{k + 1}: {a.name}'
                if st is not None:
                    title += f' {st.mag_text()}{self.frame_mag_text(a.name)}' + f'\n{st.name or "?"}'
                # the solution belongs to the solved (first) frames: for an identified star show its
                # fixed position; otherwise the aperture centre is only right before the field drifts
                title += '\n' + (st.radec if st is not None and np.isfinite(st.ra) else self.sky_of(cx, cy))
            zax.set_title(title, fontsize=7.5, loc='left', color=col)
        self.fig.canvas.draw_idle()

    def color_of(self, a) -> str:
        if a.role in self.roles:
            c = self.roles[a.role]['color']
            return plot.APERTURE_COLORS.get(c, c)
        return plot.APERTURE_COLORS.get(a.color, a.color)

    def draw_apertures(self):
        for p in self.patches:
            p.remove()
        self.patches = []
        self.draw_marker()
        for a in self.apertures:
            col = self.color_of(a)
            self.patches.append(self.ax.add_patch(
                Rectangle((a.x0 - 0.5, a.y0 - 0.5), a.size, a.size, fill=False, ec=col, lw=1)))
            st = getattr(self, 'ap_stars', {}).get(a.name)
            label = a.name + (f' [{a.color[0].upper()}]' if a.role and a.color in CURVE_COLORS else '')
            label += f'  {st.label()}' if self.show_names and st is not None and st.name else ''
            label += self.frame_mag_text(a.name, full=a.role == 'target')
            label += '  SAT' if a.role != 'sky' and self.is_saturated(a) else ''
            self.patches.append(self.ax.text(a.x0 + a.size + 2, a.y0, label, color=col,
                                             fontsize=8, va='top'))
        self.fig.canvas.draw_idle()

    # ---------------------------------------------------------------- plate solution

    def solve_from_target(self):
        """T-solve button: plate-solve now from the target star (solve_movie method 'target'): the
        star in the star field, or, when it is empty, the target the recording names (TARGET-STAR,
        OBJNAME '... occ. TYC ...'), which is put into the field. Needs the plate scale
        ([astrometry] scale_arcsec, the recording's or the fallback optics) and the local Gaia
        catalogue. Replaces a solution there is."""
        from .wcs.target_solve import target_name
        if self._solve_job is not None:
            self.say('a plate solve is running (Esc stops it)')
            return
        text = self._star_box.text.strip()
        if not text:
            text = target_name(getattr(self.movie, 'metadata', {}) or {})
            if not text:
                self.say('T-solve: type the target star into the star field (UCAC4 / TYC / Gaia DR3 name): '
                         'the recording names none')
                return
            self._star_setting = True
            self._star_box.set_val(text)
            self._star_setting = False
            self.say(f'T-solve: target {text} from the recording')
        m = self.marker or {}
        same = text in (m.get('query'), m.get('name'))
        radec = (m['ra'], m['dec']) if same and m.get('ra') is not None and m.get('dec') is not None else None
        self._before_tsolve = (self.wcs, self.orient, self.stars) if self.orient is not None else None
        self.wcs = self.orient = None
        self.stars = []
        self.start_solve(force=True, method='target', target=text, target_radec=radec)

    def start_solve(self, force: bool = False, method: str = 'auto', target: str = '',
                    target_radec=None):
        from .wcs.solve import solve_movie
        self._skip_ident = False
        cancel = self._solve_cancel = threading.Event()

        def work():       # after Esc (stop_jobs) the results of this thread are dropped
            try:
                wcs, orient = solve_movie(str(self.path), self.cfg, log=self._solve_log,
                                          force=force, cancel=cancel, method=method, target=target,
                                          target_radec=target_radec)
                if cancel.is_set():
                    return
                self.wcs, self.orient = wcs, orient
                from .wcs.solve import field_stars
                try:
                    stars = field_stars(str(self.path), self.wcs, self.cfg, n=3,
                                        log=self._solve_log, force=force)
                    if not cancel.is_set():
                        self.stars = stars
                except Exception as e:      # names are a bonus
                    self._solve_msg = f'star identification failed: {e}'
            except Exception as e:
                if not cancel.is_set():
                    self._solve_msg = f'plate solve failed: {e}'
        self._solve_t0 = time.monotonic()
        self._solve_job = threading.Thread(target=work, daemon=True)
        self._solve_job.start()
        self._solve_timer = self.fig.canvas.new_timer(interval=500)
        self._solve_timer.add_callback(self._poll_solve)
        self._solve_timer.start()

    def _solve_log(self, msg):
        self._solve_msg = msg

    def _poll_solve(self):
        if self._solve_job is not None and self._solve_job.is_alive():
            elapsed = time.monotonic() - self._solve_t0
            stage = 'naming stars' if self.orient is not None else 'plate solving'
            self.say_job(f'{stage} ({elapsed:.0f} s, Esc stops): {self._solve_msg}')
            return
        self._solve_timer.stop()
        self._solve_job = None
        before, self._before_tsolve = getattr(self, '_before_tsolve', None), None
        if self.orient is None and before is not None:      # a failed T-solve keeps the old solution
            self.wcs, self.orient, self.stars = before
            self.say_job(f'{self._solve_msg} (the previous plate solution is kept)')
            return
        if self.orient is None:
            self.say_job(self._solve_msg)
            self._auto_now()                        # references only (no names without a solution)
            return
        self._show_solution()
        self._auto_now()
        if self._unidentified() and not self._skip_ident:
            self.start_identify()

    def _show_solution(self, note: str = ''):
        self._solved_stack, self._marker_shift = None, {}
        self.draw_marker()
        self.draw_compass()
        self.draw_stars()
        names = '; '.join(s.label() for s in self.stars)
        self.say_job('plate solved: ' + self.orient.describe()
                     + (f'   |   brightest: {names}' if names else '') + note)
        self.update_zooms()
        self._mark_recorded_target()

    def stop_jobs(self):
        """Esc: stop plate solving and star identification (SIMBAD can hang without network).
        A solution already found is kept; Run then goes ahead without looking up names."""
        self._skip_ident = True
        solving, naming = self._solve_job is not None, self._ident_job is not None
        if solving:                 # the thread may sit in a network request: it is left behind
            self._solve_cancel.set()
            self._solve_timer.stop()
            self._solve_job = None
        if naming:
            self._ident_timer.stop()
            self._ident_job = None
        if solving and self.orient is not None:
            self._show_solution('   |   star names skipped')
        elif solving:
            self.say_job('plate solve stopped (p: solve again)')
        elif naming:
            self.say_job('identification stopped (i: try again)')

    # ---------------------------------------------------------------- catalogue identification

    def _star_apertures(self):
        return [a for a in self.apertures
                if a.role in STAR_APERTURE_ROLES or (not a.role and a.color != 'white')]

    def _unidentified(self):
        if self.wcs is None:
            return []
        # a lookup that found nothing (e.g. offline) is saved without a name: try those again
        return [a for a in self._star_apertures()
                if a.name not in self.ap_stars or not self.ap_stars[a.name].name]

    def identify_apertures(self, apertures=None, frame=None, log=None):
        """Name the stars in the apertures (blocking; called from worker threads).

        The plate solution belongs to the stacked first frames, so the drift between that stack
        and the frame the apertures sit on is measured first (phase correlation)."""
        from skimage.registration import phase_cross_correlation

        from .wcs.identify import identify_positions
        from .wcs.solve import solution_path, stack_frames
        log = log or self._ident_log
        apertures = apertures if apertures is not None else self._star_apertures()
        frame = self.index if frame is None else frame
        if self.wcs is None or not apertures:
            return {}
        meta_p = solution_path(self.path).with_suffix('.json')
        meta = json.loads(meta_p.read_text()) if meta_p.exists() else {}
        with open_movie(str(self.path)) as mv:
            stack = stack_frames(mv, int(meta.get('stack_start', 0)),
                                 int(self.cfg['astrometry']['stack_frames']))
            cur = mv.read(frame).image.astype(np.float32)
            mv.close()
        (dy, dx), _, _ = phase_cross_correlation(stack, cur, upsample_factor=10, normalization=None)
        log(f'field shift to the solved frames: dx={dx:+.1f} dy={dy:+.1f} px')
        pos = {}
        for a in apertures:
            cx, cy = self.centre_of(a) if frame == self.index else (a.center[0], a.center[1])
            pos[a.name] = (cx + dx, cy + dy)
        found = identify_positions(stack, self.wcs, pos, job_id=meta.get('job_id'), log=log)
        self.ap_stars.update(found)
        if hasattr(self, 'levels'):
            self._levels_text()                 # identified aperture stars: the upper level as a magnitude
        here = {a.name: (self.centre_of(a) if frame == self.index else a.center) for a in apertures}
        self.reduce_astrometry(cur, frame, here, (dx, dy), log)
        return found

    def reduce_astrometry(self, image, frame, positions, shift, log):
        """With the local Gaia catalogue: PRAIA-style reduction of `image` (frame `frame`; the
        plate solution moved by `shift`, the drift to the solved frames), the apertures' offsets
        from their catalogue stars and the magnitudes of all matched stars and apertures on the
        Gaia G scale (wcs.reduce), saved as <movie>.astrometry.json. Never fails the
        identification."""
        from .wcs import reduce as rd
        from .wcs.localcat import local_catalog
        try:
            catalog = local_catalog(self.cfg)
            if catalog is None:
                return
            log(f'Gaia DR3 reduction of frame {frame}')
            with open_movie(str(self.path)) as mv:
                f = mv.read(frame)
            red = rd.reduce_field(image, rd.shifted_wcs(self.wcs, *shift), catalog,
                                  rd.decimal_year(f.date, f.time), frame=frame, log=log)
            checks = rd.check_positions(image, red, catalog, positions)
            rd.measure_mags(image, red, checks)
            self.reduction, self.ap_checks = red, checks
            self._red_image = np.asarray(image, dtype=np.float32)
            self.frame_mags = rd.FrameMags(frame, red.photometry, checks) if red.photometry else None
            rd.save_reduction(self.path, red, checks)
        except Exception as e:
            self.reduction, self.ap_checks, self.frame_mags = None, {}, None
            log(f'Gaia reduction failed: {e}')

    def update_frame_mags(self):
        """Magnitudes of all Gaia stars and apertures on the frame shown (wcs.reduce.remeasure):
        the field shift to the reduced frame by phase correlation; apertures at their tracked
        centres after a run, else shifted along. Not while playing (too slow per frame)."""
        from .wcs.reduce import FrameMags, remeasure
        red = self.reduction
        if red is None or red.photometry is None or self._red_image is None or self._playing:
            return
        if self.index == red.frame:
            self.frame_mags = FrameMags(red.frame, red.photometry, self.ap_checks)
        else:
            from skimage.registration import phase_cross_correlation
            cur = np.asarray(self.image, dtype=np.float32)
            try:
                (dy, dx), _, _ = phase_cross_correlation(self._red_image, cur, upsample_factor=10,
                                                         normalization=None)
            except ValueError:          # other frame size
                return
            tracked = {}
            for a in self.apertures:
                if a.name in self.ap_checks and self._track and a.name in self._track:
                    frames = self._track[a.name][0]
                    j = int(np.clip(np.searchsorted(frames, self.index), 0, len(frames) - 1))
                    if frames[j] == self.index:
                        tracked[a.name] = self.centre_of(a)
            self.frame_mags = remeasure(self.image, red, self.ap_checks, (-dx, -dy), tracked, self.index)
        if self._ident_job is None and self._solve_job is None:
            self.say_job(self.frame_mag_summary())

    def frame_mag_text(self, name: str, full: bool = False) -> str:
        """' m=13.45' for an aperture on the frame shown; full: with error, difference from G and
        sigma (of the field's scatter of m - G)."""
        fm = self.frame_mags
        if fm is None or fm.frame != self.index or name not in fm.mags:
            return ''
        c = fm.mags[name]
        if c.mag is None:
            return ' m=- (no flux)'
        s = f' m={c.mag:.2f}'
        if full:
            s += f'\u00b1{c.mag_err:.2f}'
            if c.g is not None:
                s += f' ({c.mag - c.g:+.2f}, {c.mag_significance:.1f}\u03c3)'
        return s

    def frame_mag_summary(self) -> str:
        fm = self.frame_mags
        if fm is None or fm.frame != self.index:
            return ''
        s = f'frame {fm.frame}: mag zero point {fm.scale.zero_point:.2f}, scatter {fm.scale.sigma:.2f} ' \
            f'({fm.scale.n_used} Gaia stars)'
        for name, c in fm.mags.items():
            if self._role_of(name) == 'target':
                s += f'; {name} ' + c.mag_text()
        return s

    def astrometry_summary(self) -> str:
        """'frame 12: Gaia O-C 0.55"/0.45" (49 stars), mag scatter 0.05 (40); target 0.49" (0.7 sigma)
        mag 9.87+-0.02 (G 9.89, -0.02 = 0.1 sigma of 0.20)', and a warning for any aperture more
        than 3 sigma off its catalogue star (wrong star or blend)."""
        red = self.reduction
        if red is None:
            return ''
        s = f'frame {red.frame}: ' if red.frame is not None else ''
        s += f'Gaia O-C {red.sigma_ra:.2f}"/{red.sigma_dec:.2f}" ({red.n_used} stars)'
        p = red.photometry
        if p is not None:
            s += f', mag scatter {p.sigma:.2f} ({p.n_used})'
        for name, c in self.ap_checks.items():
            target = self._role_of(name) == 'target'
            if c.offset is None:
                s += f'; {name}: no Gaia star'
            elif c.significance > 3 or target:
                s += f'; {name} {c.offset:.2f}" ({c.significance:.1f} sigma)'
                if target and c.mag is not None:
                    s += ' ' + c.mag_text()
                if c.significance > 3:
                    s += ' OFF - check the star'
        return s

    def _role_of(self, name):
        return next((a.role for a in self.apertures if a.name == name), None)

    def start_identify(self):
        if self._ident_job is not None or self.wcs is None:
            return

        def work():
            try:
                found = self.identify_apertures()
                self._ident_msg = '; '.join(f'{n}: {st.label()}' for n, st in found.items()) or 'no apertures'
                if self.astrometry_summary():       # first: the names list is long
                    self._ident_msg = self.astrometry_summary() + ' | ' + self._ident_msg
            except Exception as e:
                self._ident_msg = f'identification failed: {e}'
        self._ident_job = threading.Thread(target=work, daemon=True)
        self._ident_job.start()
        self._ident_timer = self.fig.canvas.new_timer(interval=500)
        self._ident_timer.add_callback(self._poll_identify)
        self._ident_timer.start()

    def _ident_log(self, msg):
        self._ident_msg = msg

    def _poll_identify(self):
        if self._ident_job is not None and self._ident_job.is_alive():
            self.say_job(f'identifying: {self._ident_msg}')
            return
        self._ident_timer.stop()
        self._ident_job = None
        if self.ap_stars:
            save_apertures(self.aperture_file, self.apertures, self.wcs, self.ap_stars)
        self.draw_apertures()
        self.draw_stars()
        self.update_zooms()
        self.say_job(f'identified: {self._ident_msg}')

    def all_stars(self):
        """Brightest stars plus the identified aperture stars (no duplicates), for the exports."""
        out = list(self.stars)
        for st in self.ap_stars.values():
            if not any(np.hypot(o.x - st.x, o.y - st.y) < 3 for o in out):
                out.append(st)
        return out

    def format_coord(self, x, y):
        s = f'x={x:.1f} y={y:.1f}'
        sky = self.sky_of(x, y)
        return f'{s}   {sky}' if sky else s

    def draw_stars(self):
        """Label the identified brightest stars on the image (and the levels text: the upper level as a
        magnitude, once stars with magnitudes are known)."""
        for m in self._star_marks:
            m.remove()
        self._star_marks = []
        if hasattr(self, 'levels'):
            self._levels_text()
        if not self.show_names:
            self.fig.canvas.draw_idle()
            return
        named = [self.ap_stars[a.name] for a in self.apertures if a.name in self.ap_stars]
        for k, st in enumerate(self.stars, 1):
            if any(np.hypot(n.x - st.x, n.y - st.y) < 3 for n in named):
                continue                # the aperture label already names it
            self._star_marks.append(self.ax.annotate(
                f'{k}: {st.label()}', (st.x, st.y), xytext=(12, 12), textcoords='offset points',
                color='orange', fontsize=8, arrowprops=dict(arrowstyle='-', color='orange', lw=0.6)))
        self.fig.canvas.draw_idle()

    def _names_label(self) -> str:
        return 'Names on' if self.show_names else 'Names off'

    def toggle_names(self):
        """Names button / N: star names on the image on or off (aperture names stay)."""
        self.show_names = not self.show_names
        self._names_button.label.set_text(self._names_label())
        self.draw_apertures()
        self.draw_stars()

    def sky_of(self, x, y) -> str:
        if self.wcs is None:
            return ''
        from .wcs.identify import radec_text
        return radec_text(*(float(v) for v in self.wcs.all_pix2world(x, y, 0)))

    def draw_compass(self):
        """N and E arrows in the upper-left corner, from the plate solution."""
        if self.wcs is None:
            return
        h, w = self.image.shape
        x0, y0 = 0.08 * w, 0.12 * h
        ra, dec = (float(v) for v in self.wcs.all_pix2world(x0, y0, 0))
        L = 0.06 * w
        for lab, (r, d) in (('N', (ra, dec + 1 / 60)), ('E', (ra + 1 / 60 / np.cos(np.radians(dec)), dec))):
            xe, ye = (float(v) for v in self.wcs.all_world2pix(r, d, 0))
            v = np.array([xe - x0, ye - y0])
            v = v / np.hypot(*v) * L
            self.ax.annotate('', (x0 + v[0], y0 + v[1]), (x0, y0),
                             arrowprops=dict(arrowstyle='->', color='orange', lw=1.2))
            self.ax.text(x0 + 1.25 * v[0], y0 + 1.25 * v[1], lab, color='orange', ha='center', va='center')
        self.fig.canvas.draw_idle()

    # ---------------------------------------------------------------- editing

    def load_aperture_file(self):
        """<movie>.apertures.json. All boxes share one size: the most common one in the file
        (older files may mix sizes), which new apertures and +/- then use."""
        self.apertures = load_apertures(self.aperture_file)
        self.ap_stars = load_aperture_stars(self.aperture_file)
        if hasattr(self, 'levels'):
            self._levels_text()                 # identified aperture stars: the upper level as a magnitude
        sizes = [a.size for a in self.apertures]
        if sizes:
            self.size = max(set(sizes), key=sizes.count)
            self.aperture_size_text.set_text(f'box {self.size}px')
            odd = [a.name for a in self.apertures if a.size != self.size]
            for a in self.apertures:
                self._resize(a, self.size)
            if odd:
                self.say(f'box size {self.size}px for all apertures (was different: {", ".join(odd)})')

    def _resize(self, aperture, size: int):
        """New box size, centre kept (to the pixel for odd size changes)."""
        delta = size - aperture.size
        if delta:
            aperture.x0 -= delta // 2
            aperture.y0 -= delta // 2
            aperture.size = size
            aperture.default_mask, _ = circular_mask(size, aperture.default_mask_radius)
            aperture.clamp(self.image.shape[1], self.image.shape[0])

    def adjust_aperture_size(self, delta: int):
        """Resize all aperture boxes by two pixels while keeping their centres fixed."""
        if delta not in (-2, 2):
            raise ValueError('aperture size changes must be 2 pixels')
        if not 2 <= self.size + delta <= min(self.image.shape):
            return
        self.size += delta
        for aperture in self.apertures:
            self._resize(aperture, self.size)
        self.aperture_size_text.set_text(f'box {self.size}px')
        self.draw_apertures()
        self.update_zooms()

    def nearest(self, x, y) -> Optional[Aperture]:
        if not self.apertures:
            return None
        return min(self.apertures, key=lambda a: np.hypot(a.center[0] - x, a.center[1] - y))

    def center_aperture(self, aperture: Aperture) -> bool:
        """Move one non-sky aperture to the fitted peak in the displayed frame."""
        if aperture.role == 'sky':
            return False
        from .globaltrack import fit_peak

        fit = fit_peak(self.image, *aperture.center, search=min(15, aperture.size / 2),
                       calibration=self.calibration)
        if not fit.ok:
            return False
        aperture.x0 = int(round(fit.x)) - aperture.size // 2
        aperture.y0 = int(round(fit.y)) - aperture.size // 2
        aperture.clamp(self.image.shape[1], self.image.shape[0])
        return True

    def center_nearest_aperture(self, x: float, y: float):
        aperture = self.nearest(x, y)
        if aperture is None:
            return
        if self.center_aperture(aperture):
            self.draw_apertures()
            self.update_zooms()
            self.say(f'centered {aperture.name} on fitted peak')
        else:
            self.say(f'could not center {aperture.name}')

    def center_all_apertures(self):
        candidates = [a for a in self.apertures if a.role != 'sky']
        centered = sum(self.center_aperture(a) for a in candidates)
        self.draw_apertures()
        self.update_zooms()
        self.say(f'auto-centered {centered}/{len(candidates)} apertures')

    def fit_frame(self) -> dict:
        """Peak fit on every star aperture in the displayed frame, plus photometry at each
        fitted centre: a circle, or optimal extraction (as the checkbox) with the median FWHM.
        Apertures do not move. Results go to the zoom views, cyan + marks and the status line;
        returns them."""
        from .globaltrack import (
            auto_radius,
            box_background,
            circle_stats,
            fit_peak,
            optimal_stats,
            seeing_fwhm,
        )

        a_cfg = self.cfg['analysis']
        optimal = a_cfg['photometry'] == 'optimal'
        fitter = fit_peak
        stars = [a for a in self.apertures if a.role != 'sky']
        if not stars:
            self.say('fit: no star apertures')
            return {}
        fits = {a.name: fitter(self.image, *self.centre_of(a), search=min(15, a.size / 2),
                               calibration=self.calibration) for a in stars}
        fw = seeing_fwhm(fits.values())
        if optimal:
            radius = fw if fw is not None else 3.0               # the profile FWHM (drawn in the zooms)
        else:
            radius = a_cfg['radius'] or auto_radius([fw] if fw is not None else [], a_cfg['radius_fwhm'])
        readings = {}
        for a in stars:
            f = fits[a.name]
            cx, cy = (f.x, f.y) if f.ok else self.centre_of(a)
            if optimal:
                s, area, maxpx, hits = optimal_stats(self.image, cx, cy, radius, a_cfg['optimal_radius_fwhm'],
                                                     self.calibration)
            else:
                s, area, maxpx, hits = circle_stats(self.image, cx, cy, radius, self.calibration)
            bk, bs = box_background(self.image, cx, cy, a.size, self.calibration)
            fit = (f.x, f.y, f.fwhm, f.snr) if f.ok else (np.nan,) * 4
            readings[a.name] = dict(zip(
                ('signal', 'sum', 'area', 'bkavg', 'bkstd', 'xc', 'yc', 'x_fit', 'y_fit', 'fwhm',
                 'peak_snr', 'used', 'dimmed', 'maxpx'),
                (s - area * bk, s, area, bk, bs, cx, cy, *fit, float(f.ok), 0.0, maxpx)))
        self.draw_apertures()
        for a in stars:
            if fits[a.name].ok:
                self.patches += self.ax.plot([fits[a.name].x], [fits[a.name].y], '+', color='cyan',
                                             ms=9, mew=1)
        self.update_zooms(readings=readings, radius=radius)
        kind = f'optimal, FWHM {radius:.1f}px' if optimal else f'r {radius:.1f}px'
        parts = [f'{n} ' + (f'FWHM {fits[n].fwhm:.1f} SNR {fits[n].snr:.0f} S {r["signal"]:,.0f}'
                            if fits[n].ok else 'no fit') for n, r in readings.items()]
        self.say(f'fit fr {self.index} ({kind}): ' + ' | '.join(parts))
        return readings

    def _free_name(self, base: str, numbered: bool = True) -> str:
        names = {a.name for a in self.apertures}
        if not numbered and base not in names:
            return base
        k = 1
        while f'{base}{k}' in names:
            k += 1
        return f'{base}{k}'

    def add(self, x, y):
        """New aperture centred on the star's brightest pixels near the click. The first one (no
        target yet) is the target, every later one a reference (t r c k change it)."""
        c = self.size // 2
        h, w = self.image.shape
        x0 = int(np.clip(round(x) - c, 0, w - self.size))
        y0 = int(np.clip(round(y) - c, 0, h - self.size))
        mask, _ = circular_mask(self.size, 8)
        try:
            cx, cy = brightest_pixel(mask * self.image[y0:y0 + self.size, x0:x0 + self.size], 5)
            x0 = int(np.clip(round(x0 + cx) - c, 0, w - self.size))
            y0 = int(np.clip(round(y0 + cy) - c, 0, h - self.size))
        except ValueError:
            pass
        pm = self.cfg['pymovie']
        role = next((r for r in ('target', 'reference') if r in self.roles
                     and not (r == 'target' and any(a.role == 'target' for a in self.apertures))), '')
        if role:
            r = self.roles[role]
            name = self._free_name(r['name'], numbered=r['max'] != 1)
        else:
            name = self._free_name('ap')
        self.apertures.append(Aperture(name, x0, y0, self.size, role=role,
                                       color={'target': 'red', 'reference': 'yellow'}.get(role, 'red'),
                                       thresh=pm['threshold'], default_mask_radius=pm['default_mask_radius']))
        self.draw_apertures()
        self.update_zooms()
        self.warn_if_saturated(self.apertures[-1])

    def place_sky(self, x, y):
        """Sky apertures go exactly where clicked (no snapping onto stars)."""
        c = self.size // 2
        h, w = self.image.shape
        x0 = int(np.clip(round(x) - c, 0, w - self.size))
        y0 = int(np.clip(round(y) - c, 0, h - self.size))
        return x0, y0

    DOUBLE_PX = 4.0                   # two star apertures closer than this measure the same star

    def drop_doubles(self) -> list[str]:
        """Remove star apertures on the same star as another one (centres within DOUBLE_PX): the
        target is kept before a reference, a reference before a check star, the older before the
        newer. A reference on the target's star puts the target into its own normalisation and
        hides the event. Returns the names removed (and says so)."""
        rank = {'target': 0, 'reference': 1, 'check': 2}
        stars = sorted((a for a in self.apertures if a.role in rank or (not a.role and a.color != 'white')),
                       key=lambda a: rank.get(a.role, 3))
        kept, gone = [], []
        for a in stars:
            cx, cy = self.centre_of(a)
            twin = next((k for k in kept if np.hypot(cx - self.centre_of(k)[0], cy - self.centre_of(k)[1])
                         < self.DOUBLE_PX), None)
            if twin is None:
                kept.append(a)
            else:
                gone.append((a, twin))
        for a, _ in gone:
            self.apertures.remove(a)
            self.ap_stars.pop(a.name, None)
            self.ap_checks.pop(a.name, None)
        if gone:
            self.draw_apertures()
            self.say('removed ' + ', '.join(f'{a.name} (on the same star as {t.name})' for a, t in gone))
        return [a.name for a, _ in gone]

    def set_role(self, x, y, role):
        a = self.nearest(x, y)
        if a is None:
            return
        r = self.roles[role]
        if a.role == role and role != 'sky':    # already that role: keep its name (no 'target1')
            return
        holders = [b for b in self.apertures if b.role == role and b is not a]
        if r['max'] and len(holders) >= r['max']:
            if r['max'] == 1:                       # move the single role (e.g. target) here
                for b in holders:
                    b.role = ''
                    self._rename(b, self._free_name('ap'))
            else:
                self.say(f'at most {r["max"]} {role} apertures')
                return
        a.role = role
        self._rename(a, self._free_name(r['name'], numbered=r['max'] != 1))
        if role == 'sky':
            a.x0, a.y0 = self.place_sky(x, y)
        self.draw_apertures()
        if role == 'target' and self.drop_doubles():
            return
        self.warn_if_saturated(a)
        self.update_zooms()
        self.update_result()

    def set_color(self, x, y, color):
        """Y G W R over an aperture. Global mode: the colour of its curve in the result plot
        (red, the target's colour, means automatic). PyMovie mode: PyMovie's colours (yellow =
        tracking, at most two; the first red/green is the target)."""
        a = self.nearest(x, y)
        if a is None:
            return
        pymovie = self.cfg['analysis'].get('mode') == 'pymovie'
        if pymovie and color == 'yellow' and a.color != 'yellow':
            if sum(b.color == 'yellow' for b in self.apertures) >= 2:
                self.say('at most two yellow (tracking) apertures')
                return
        a.color = color
        a.primary_yellow = False
        self.draw_apertures()
        self.update_result()

    # ---------------------------------------------------------------- star marker

    @property
    def marker_file(self) -> Path:
        return self.path.with_name(self.path.stem + '.target.json')

    def load_marker(self):
        try:
            self.marker = json.loads(self.marker_file.read_text()) if self.marker_file.exists() else None
        except (OSError, ValueError):
            self.marker = None
        if self.marker:
            self._star_setting = True
            self._star_box.set_val(self.marker.get('query') or self.marker.get('name', ''))
            self._star_setting = False
        else:
            self.fill_recorded_target()

    def fill_recorded_target(self) -> str:
        """An empty star field gets the target the recording names (recorded_target: TARGET-STAR, the
        star of OBJNAME '(140521) 2001 TS170 occ. UCAC4 355-198133' as DVTI / OccuRec write it, else
        TARGET-RA / -DEC); it is looked up and marked as if typed once there is a plate solution
        (_show_solution). Returns the text put in ('' if none)."""
        if self.marker is not None or self._star_box.text.strip():
            return ''
        name, radec, _ = self.recorded_target()
        text = name or (f'{radec[0]:.6f} {radec[1]:+.6f}' if radec else '')
        if not text:
            return ''
        self._star_setting = True
        self._star_box.set_val(text)
        self._star_setting = False
        self._recorded_fill = text
        self.say_job(f'star field: {text}, the target the recording names (marked once plate solved)')
        return text

    def _mark_recorded_target(self):
        """After a plate solution: look up and mark the star field's text that fill_recorded_target put
        in, unless it was changed or a marker exists meanwhile."""
        text, self._recorded_fill = getattr(self, '_recorded_fill', None), None
        if text and self.marker is None and self._star_box.text.strip() == text and self.wcs is not None:
            self._star_submit(text)

    def _star_submit(self, text):
        """Enter in the star field (or leaving it): look the star up in the background
        (lookup_star) and mark it. An empty field removes the marker."""
        if self._star_setting:
            return
        text = text.strip()
        if not text:
            self.marker = None
            self.marker_file.unlink(missing_ok=True)
            self.draw_marker()
            self.say('star marker removed')
            return
        if self.wcs is None:
            self.say('the star marker needs the plate solution: press p first')
            return
        if self.marker is not None and text == self.marker.get('query'):
            return                                  # marked already (leaving the field submits)
        self.say(f'looking up {text} ...')
        ctx = self._lookup_context()
        self._background('lookup', lambda: self.lookup_star(text, ctx),
                         lambda st, err: self._lookup_done(text, st, err))

    def _lookup_context(self) -> dict:
        """What a star lookup needs, taken on the GUI thread (lookup_star runs in a worker)."""
        from .wcs.reduce import decimal_year
        date, tm = getattr(self, '_frame_date', (None, None))
        return {'wcs': self.wcs, 'shape': self.image.shape, 'epoch': decimal_year(date, tm),
                'simbad': not self._skip_ident, 'times': self.recording_jd(), 'site': self.recording_site()}

    def lookup_star(self, text: str, ctx: dict) -> Optional[dict]:
        """The star field's entry for `text` (wcs.identify.find_star: catalogue names in the local
        Gaia DR3 of the solved field, RA/Dec, an asteroid's occulted star via JPL Horizons, else
        SIMBAD), with 'query'; None if not found. Blocking (network): worker threads only."""
        from .wcs.identify import find_star
        from .wcs.localcat import local_catalog
        try:
            catalog = local_catalog(self.cfg)
        except Exception:
            catalog = None
        st = find_star(text, ctx['wcs'], ctx['shape'], catalog, ctx['epoch'], simbad=ctx['simbad'],
                       log=lambda m: setattr(self, '_lookup_msg', m), times=ctx['times'], site=ctx['site'])
        return None if st is None else {**st, 'query': text}

    def _lookup_done(self, text, st, err):
        if err is not None or st is None:
            why = getattr(self, '_lookup_msg', '') or (f'{err!r}' if err is not None else '')
            self._lookup_msg = ''
            self.say(f'{text}: not found (DR3, UCAC4, TYC, HIP name in the field, RA Dec, an asteroid '
                     f'such as (476) Hedwig, or a SIMBAD name)' + (f'; {why}' if why else ''))
            return
        self.set_marker(st)
        xy = self.marker_xy()
        where = (f'at x={xy[0]:.1f} y={xy[1]:.1f}' if xy is not None and self._inside(*xy)
                 else 'outside this frame')
        self.say(f'marked {self.marker_label()} {where}{self._asteroid_note()}; '
                 'Set target puts the target aperture there')

    def set_marker(self, st: dict):
        """The star field's marker (kept in <movie>.target.json), its text in the field."""
        self.marker = st
        try:
            self.marker_file.write_text(json.dumps(self.marker, indent=1))
        except OSError:
            pass
        self._star_setting = True
        self._star_box.set_val(st.get('query') or st.get('name', ''))
        self._star_setting = False
        self.draw_marker()

    def _asteroid_note(self) -> str:
        m = self.marker or {}
        if not m.get('asteroid'):
            return ''
        if m.get('path_offset_arcsec') is not None:
            return f' ({m["path_offset_arcsec"]:.1f}" from the path of {m["asteroid"]})'
        return ' (the asteroid itself: no catalogue star on its path)'

    def recording_jd(self) -> Optional[tuple[float, float]]:
        """(first, last) frame time of the recording as Julian days; None without time stamps."""
        if not hasattr(self, '_recording_jd'):
            from .wcs.asteroid import julian_day
            try:
                with open_movie(str(self.path)) as mv:
                    a, b = mv.read(0), mv.read(self.n - 1)
                    mv.close()
                jds = (julian_day(a.date, a.time), julian_day(b.date, b.time))
                self._recording_jd = jds if None not in jds else None
            except Exception:
                self._recording_jd = None
        return self._recording_jd

    def recording_site(self) -> Optional[dict]:
        """{'lat', 'lon', 'alt_m'} of the recording (its LATITUDE / LONGITUDE / ALTITUDE), else the
        config's [observer]; None if neither (geocentric asteroid positions then)."""
        m = {str(k).upper(): v for k, v in (getattr(self.movie, 'metadata', {}) or {}).items()}
        obs = self.cfg.get('observer') or {}
        for lat, lon, alt in ((m.get('LATITUDE'), m.get('LONGITUDE'), m.get('ALTITUDE')),
                              (obs.get('latitude'), obs.get('longitude'), obs.get('altitude'))):
            try:
                lat, lon = float(lat), float(lon)
            except (TypeError, ValueError):
                continue
            if np.isfinite(lat) and np.isfinite(lon) and (lat or lon):
                try:
                    alt = float(alt) if alt is not None and np.isfinite(float(alt)) else 0.0
                except (TypeError, ValueError):
                    alt = 0.0
                return {'lat': lat, 'lon': lon, 'alt_m': alt}
        return None

    # ---------------------------------------------------------------- background jobs

    def _background(self, name: str, work, done, interval: int = 200):
        """work() in a thread, then done(result, error) on the GUI thread (a timer polls). A new
        job of the same name supersedes the old one: its result is dropped."""
        box = {}

        def run():
            try:
                box['result'] = work()
            except Exception as e:          # shown by done()
                box['error'] = e
        thread = threading.Thread(target=run, daemon=True)
        timer = self.fig.canvas.new_timer(interval=interval)

        def poll():
            if thread.is_alive():
                return
            timer.stop()
            if self._jobs.get(name) is job:
                del self._jobs[name]
                done(box.get('result'), box.get('error'))
        job = SimpleNamespace(thread=thread, poll=poll)
        self._jobs[name] = job
        thread.start()
        timer.add_callback(poll)
        timer.start()
        return job

    def finish_jobs(self):
        """Wait for the background lookups and placements and finish them (--batch, tests: the
        Agg backend's timers never fire)."""
        while self._jobs:
            for job in list(self._jobs.values()):
                job.thread.join()
                job.poll()

    def marker_label(self) -> str:
        m = self.marker or {}
        mag = (f"  G {m['gmag']:.1f}" if m.get('gmag') is not None
               else f"  V {m['vmag']:.1f}" if m.get('vmag') is not None
               else f"  {m.get('band') or 'mag'} {m['mag']:.1f}" if m.get('mag') is not None else '')
        return f"{m.get('name', '')}{mag}"

    def _inside(self, x, y) -> bool:
        h, w = self.image.shape[:2]
        return -0.5 <= x < w - 0.5 and -0.5 <= y < h - 0.5

    def _shift_to_solved(self) -> tuple[float, float]:
        """(dx, dy): a star at pixel p of the frame shown is at p + (dx, dy) in the solved stack
        (phase correlation, cached per frame; while playing the last one)."""
        if self.index in self._marker_shift:
            return self._marker_shift[self.index]
        if self._playing and self._marker_shift:
            return next(reversed(self._marker_shift.values()))
        from skimage.registration import phase_cross_correlation

        from .wcs.solve import solution_path, stack_frames
        if self._solved_stack is None or self._solved_stack[0] is not self.wcs:
            meta_p = solution_path(self.path).with_suffix('.json')
            meta = json.loads(meta_p.read_text()) if meta_p.exists() else {}
            with open_movie(str(self.path)) as mv:
                stack = stack_frames(mv, int(meta.get('stack_start', 0)),
                                     int(self.cfg['astrometry']['stack_frames']))
                mv.close()
            self._solved_stack = (self.wcs, stack)
        try:
            cur = np.asarray(self.image, np.float32)
            (dy, dx), _, _ = phase_cross_correlation(self._solved_stack[1], cur, upsample_factor=10,
                                                     normalization=None)
        except ValueError:
            dx = dy = 0.0
        self._marker_shift[self.index] = (float(dx), float(dy))
        return self._marker_shift[self.index]

    def marker_xy(self) -> Optional[tuple[float, float]]:
        """The marked star's pixel on the frame shown (plate solution, drift removed)."""
        if self.marker is None or self.wcs is None:
            return None
        x, y = self.wcs.world_to_pixel_values(self.marker['ra'], self.marker['dec'])
        dx, dy = self._shift_to_solved()
        return float(x) - dx, float(y) - dy

    def draw_marker(self):
        """Four ticks around the marked star, open in the middle (the star stays visible), and
        its name on a dark label."""
        for art in getattr(self, '_marker_artists', []):
            art.remove()
        self._marker_artists = []
        xy = self.marker_xy() if getattr(self, 'marker', None) else None
        if xy is None or not self._inside(*xy):
            return
        x, y = xy
        col, r1, r2 = MARKER_COLOR, 6, 16
        for ux, uy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            self._marker_artists += self.ax.plot([x + ux * r1, x + ux * r2], [y + uy * r1, y + uy * r2],
                                                 '-', color=col, lw=1.3, scalex=False, scaley=False)
        self._marker_artists.append(self.ax.annotate(
            f'T {self.marker_label()}', (x + r1, y - r1), xytext=(4, 4), textcoords='offset points',
            color=col, fontsize=8, va='bottom', ha='left', clip_on=True,
            bbox={'boxstyle': 'square,pad=0.2', 'fc': '0.1', 'ec': 'none', 'alpha': 0.75}))
        self.fig.canvas.draw_idle()

    def target_to_marker(self):
        """Set target: the target aperture (new, or the existing one moved) centred on the marked
        star, which also becomes its identification."""
        from .wcs.identify import FieldStar
        xy = self.marker_xy()
        if xy is None:
            self.say('enter a star in the star field first (needs the plate solution)')
            return
        x, y = xy
        if not self._inside(x, y):
            self.say(f'{self.marker_label()} is outside this frame')
            return
        x0, y0 = self.place_sky(x, y)               # exactly there: the star may be faint
        t = next((a for a in self.apertures if a.role == 'target'), None)
        if t is None:
            pm = self.cfg['pymovie']
            t = Aperture(self._free_name('ap'), x0, y0, self.size,
                         thresh=pm['threshold'], default_mask_radius=pm['default_mask_radius'])
            self.apertures.append(t)
            self.set_role(x, y, 'target')
        else:
            t.x0, t.y0 = x0, y0
        m = self.marker
        self.ap_stars[t.name] = FieldStar(x, y, float('nan'), float('nan'), False, m['ra'], m['dec'],
                                          m.get('name', ''), dict(m.get('ids') or {}), m.get('vmag'),
                                          m.get('source', ''), None, m.get('gmag'))
        self.ap_checks.pop(t.name, None)            # the astrometric check was of the old place
        self.draw_apertures()
        self.update_zooms()
        gone = self.drop_doubles()
        self.say(f'target aperture on {self.marker_label()}'
                 + (f' ({", ".join(gone)} was on that star: removed)' if gone else '')
                 + '; u over it centres on the peak, s saves')

    # ---------------------------------------------------------------- automatic apertures

    def recorded_target(self) -> tuple[str, Optional[tuple[float, float]], str]:
        """(star name, (ra, dec) or None, asteroid) the recording names: the camera's TARGET-STAR,
        TARGET-RA / -DEC; from OBJNAME the star of '(476) Hedwig occ. UCAC4 442-124351' (as
        OccuRec writes it) when there is no TARGET-STAR, and the asteroid; '' / None if not."""
        import re

        from .wcs.asteroid import parse_asteroid
        from .wcs.localcat import parse_star_id
        m = {str(k).upper(): v for k, v in (getattr(self.movie, 'metadata', {}) or {}).items()}
        name = str(m.get('TARGET-STAR') or '').strip()
        try:
            radec = (float(m['TARGET-RA']), float(m['TARGET-DEC']))
            radec = radec if all(np.isfinite(radec)) else None
        except (KeyError, TypeError, ValueError):
            radec = None
        obj = str(m.get('OBJNAME') or '').strip()
        occ = re.fullmatch(r'(.*?)\s+occ(?:\.|ults?|ulting)?\s+(.+)', obj, re.I)
        if occ:
            obj = occ.group(1)
            if not name and parse_star_id(occ.group(2)) is not None:
                name = occ.group(2).strip()
        return name, radec, obj if obj != name and parse_asteroid(obj) is not None else ''

    def request_auto(self, target: Optional[str] = None, run: bool = False, solve: bool = True):
        """Automatic apertures (auto_apertures) as soon as the plate solution is there.
        solve: solve first when there is none (with an online solver this uploads the stacked
        frames, private); else go ahead without (references only, the target as placed).
        run: start the analysis right after."""
        self._auto = {'target': target, 'run': run}
        if self._solve_job is not None:
            return                                  # _poll_solve goes on
        if self.wcs is None and solve:
            self.start_solve()
            return
        self._auto_now()

    def auto_from_field(self):
        """Auto button / A: automatic apertures with the star typed in the star field as the target
        (Enter not needed; empty: the field's marker, else the recording's). Solves first only
        offline (p uploads)."""
        text = self._star_box.text.strip()
        marked = self.marker is not None and text == (self.marker.get('query') or self.marker.get('name'))
        self.request_auto(text if text and not marked else None, solve=self.local_solver)

    def _auto_now(self):
        req, self._auto = self._auto, None
        if req is not None:
            self.auto_apertures(req['target'], run=req['run'])

    def _drift(self, index: int) -> tuple[float, float]:
        """How far the field moves from frame `index` to the end of the recording (phase
        correlation of stacks there and of the last frames): a star at p ends at p - (dx, dy)."""
        from skimage.registration import phase_cross_correlation

        from .wcs.solve import stack_frames
        count = int(self.cfg['astrometry']['stack_frames'])
        with open_movie(str(self.path)) as mv:
            here = stack_frames(mv, index, count)
            last = stack_frames(mv, max(0, self.n - count), count)
            mv.close()
        try:
            (dy, dx), _, _ = phase_cross_correlation(here.astype(np.float64), last.astype(np.float64),
                                                     upsample_factor=4, normalization=None)
        except ValueError:
            return 0.0, 0.0
        return float(dx), float(dy)

    def auto_apertures(self, target: Optional[str] = None, run: bool = False):
        """A / Auto (and --auto): replace the apertures by a target and references picked from
        the field. The lookups and the star search run in the background (_auto_done places them);
        run: then analyse. self._auto_ok: None while busy, then whether a target and references
        were set.

        The target is the first of: `target` (a name, RA/Dec or an asteroid), the star field's
        marker, the recording's TARGET-STAR (else its TARGET-RA / -DEC, else an asteroid in
        OBJNAME), the target aperture already there. Names and RA/Dec need the plate solution. The
        target aperture sits where the solution puts the star, even when it is faint (the tracking
        fits it from there). References: autopick.pick_references on the frame shown, [auto]
        settings, the drift over the recording kept inside the frame."""
        from . import autopick
        from .wcs.solve import stamp_rows
        rec_name, rec_radec, rec_asteroid = self.recorded_target()
        queries = [q for q in (target,) if q]
        if not queries and self.marker is None:
            radec_text = f'{rec_radec[0]:.6f} {rec_radec[1]:.6f}' if rec_radec else ''
            queries = [q for q in (rec_name, radec_text, rec_asteroid) if q]
        note = ''
        if queries and self.wcs is None:
            note, queries = f'; {queries[0]}: needs the plate solution (p)', []
        self._jobs.pop('lookup', None)              # a star-field lookup still going: superseded
        ctx = self._lookup_context() if queries else None
        index, image = self.index, np.asarray(self.image, np.float64)
        self._auto_ok = None
        self.say('auto: ' + (f'looking up {queries[0]}, ' if queries else '') + 'finding the stars ...')

        def work():
            found = None
            for q in queries:
                found = self.lookup_star(q, ctx)
                if found is not None:
                    if q == queries[0] or found.get('ids') or found.get('asteroid'):
                        break
                    found['name'] = rec_name or found.get('name', '')   # by the recorded RA/Dec
                    break
            stamp = stamp_rows(image)                # one frame: sharp stars, their true peaks
            return found, autopick.candidates(image, stamp=stamp), stamp, self._drift(index)
        self._background('auto', work, lambda res, err: self._auto_done(res, err, queries, note, index, run))

    def _auto_done(self, res, err, queries, note, index, run):
        if err is not None:
            self._auto_ok = False
            self.say(f'auto failed: {err!r}')
            return
        found, stars, stamp, drift = res
        if index != self.index:
            self.go(index)                           # the stars were found on that frame
        if queries and found is None:
            why = getattr(self, '_lookup_msg', '')
            self._lookup_msg = ''
            note = f'; {queries[0]}: not found' + (f' ({why})' if why else '') + note
        if found is not None:
            self.set_marker(found)
        self._placing = True                        # no result plot redraw half way (update_result)
        try:
            self._place_auto(found, queries, note, stars, stamp, drift, run)
        finally:
            self._placing = False

    def _place_auto(self, found, queries, note, stars, stamp, drift, run):
        from . import autopick
        old_target = next((a for a in self.apertures if a.role == 'target'), None)
        use_marker = found is not None or (not queries and self.marker is not None)
        keep = [old_target] if old_target is not None and not use_marker else []
        for a in self.apertures:
            if a not in keep:
                self.ap_stars.pop(a.name, None)
                self.ap_checks.pop(a.name, None)
        self.apertures = keep
        self._track = None                          # tracks of the last run: other apertures now
        if use_marker:
            self.target_to_marker()
        t = next((a for a in self.apertures if a.role == 'target'), None)
        ac = self.cfg.get('auto', {})
        avoid = (self.centre_of(t),) if t is not None else ()
        level, _ = self.saturation_level()
        refs = autopick.pick_references(stars, self.image.shape, n=int(ac.get('references', 5)),
                                        box=self.size, full_scale=level,
                                        max_peak=float(ac.get('max_peak', 0.8)),
                                        min_snr=float(ac.get('min_snr', 20.0)), drift=drift,
                                        avoid=avoid, stamp=stamp)
        pm, r = self.cfg['pymovie'], self.roles['reference']
        for c in refs:
            x0, y0 = self.place_sky(c.x, c.y)
            name = self._free_name(r['name'], numbered=r['max'] != 1)
            self.apertures.append(Aperture(name, x0, y0, self.size, role='reference', color='yellow',
                                           thresh=pm['threshold'],
                                           default_mask_radius=pm['default_mask_radius']))
        self.draw_apertures()
        self.update_zooms()
        left = {}
        for c in stars:
            if c.note and c.note not in ('spare', 'the target'):
                left[c.note] = left.get(c.note, 0) + 1
        why = ', '.join(f'{v} {k}' for k, v in sorted(left.items(), key=lambda kv: -kv[1]))
        what = (f'target {self.marker_label() if self.marker is not None else t.name}'
                + (self._asteroid_note() if self.marker is not None else '')
                if t is not None else 'NO target (enter the star, or click it and press t)')
        self.say(f'auto: {what}; {len(refs)} references of {len(stars)} stars'
                 + (f' (left out: {why})' if why else '') + note + '; a runs, s saves')
        self._auto_ok = t is not None and bool(refs)
        if self._auto_ok and run:
            self.run()

    def start_rename(self, a):
        """n: type the new name in the text box at the top; Enter applies, Esc cancels."""
        self._renaming = None               # set_val submits: not a rename yet
        self._rename_box.label.set_text(f'new name for {a.name} ')
        self._rename_box.set_val(a.name)
        self._rename_ax.set_visible(True)
        self._star_ax.set_visible(False)        # the rename label runs over them
        self._set_target_ax.set_visible(False)
        self._auto_ap_ax.set_visible(False)
        self._rename_box.set_active(True)
        self._rename_box.begin_typing()
        self._rename_box.cursor_index = len(a.name)
        self._rename_box._rendercursor()
        self._renaming = a
        self.say('rename: type the new name, Enter applies, Esc cancels')

    def _close_rename(self):
        self._renaming = None
        self._rename_box.stop_typing()      # gives the keys back (submit is ignored now)
        self._rename_box.set_active(False)
        self._rename_ax.set_visible(False)
        self._star_ax.set_visible(True)
        self._set_target_ax.set_visible(True)
        self._auto_ap_ax.set_visible(True)
        self.fig.canvas.draw_idle()

    def _rename_submit(self, text):
        a = self._renaming
        if a is None:
            return
        self._close_rename()
        new = text.strip()
        if not new or new == a.name:
            self.say('name unchanged')
            return
        if any(b.name == new for b in self.apertures if b is not a):
            self.say(f'there is already an aperture {new}')
            return
        self._rename(a, new)
        self.say(f'renamed to {new}')
        self.draw_apertures()
        self.update_zooms()
        self.update_result()

    def _rename(self, a, new: str):
        """Rename an aperture; star name, zoom view and the last run's columns go along."""
        old = a.name
        if new == old:
            return
        a.name = new
        for d in (self.ap_stars, self._track or {}):
            if old in d:
                d[new] = d.pop(old)
        self.zoom_names = [new if z == old else z for z in self.zoom_names]
        lc = self._lc
        if lc is not None and old in lc.columns:
            cols = {k: v for k, v in lc.columns.items() if k != new}     # a removed aperture's leftover
            lc.columns = {new if k == old else k: v for k, v in cols.items()}
            if old in lc.roles:
                lc.roles[new] = lc.roles.pop(old)

    def update_result(self):
        """After a run: draw the result plot again with the current target, references and curve
        colours (keys t r c k, Y G W R), and save it again. The CSV files stay as written by Run."""
        if self._lc is None or self._job is not None or getattr(self, '_placing', False):
            return
        self.show_result()

    def on_click(self, ev):
        if self._renaming is not None:      # a click elsewhere ends the rename (the text box applies it)
            return
        toolbar = getattr(self.fig.canvas, 'toolbar', None)
        if ev.inaxes is not self.ax or (toolbar is not None and toolbar.mode):
            return   # ignore clicks while zooming / panning
        if ev.button == 1:
            self.add(ev.xdata, ev.ydata)
        elif ev.button == 3:
            self.remove_nearest(ev.xdata, ev.ydata)

    def remove_nearest(self, x, y):
        """Right click or Delete / Backspace (macOS has no right click on some setups)."""
        a = self.nearest(x, y)
        if a:
            self.apertures.remove(a)
            self.ap_stars.pop(a.name, None)
            self.draw_apertures()
            self.update_zooms()

    def on_key(self, ev):
        k = ev.key
        if self._renaming is not None:      # the text box has the keys; Esc cancels
            if k == 'escape':
                self._close_rename()
            return
        if self._star_box.capturekeystrokes:    # typing a star name
            if k == 'escape':
                self._star_box.stop_typing()
            return
        steps = {'right': 1, 'left': -1, 'pagedown': 25, 'pageup': -25}
        if k in steps:
            self.step(steps[k])
        elif k == 'home':
            self.go(0)
        elif k == 'end':
            self.go(self.n - 1)
        elif k in self.role_keys and ev.inaxes is self.ax:
            self.set_role(ev.xdata, ev.ydata, self.role_keys[k])
        elif k in PYMOVIE_KEYS and ev.inaxes is self.ax:
            self.set_color(ev.xdata, ev.ydata, PYMOVIE_KEYS[k])
        elif k in ('delete', 'backspace') and ev.inaxes is self.ax:
            self.remove_nearest(ev.xdata, ev.ydata)
        elif k == 'u' and ev.inaxes is self.ax:
            self.center_nearest_aperture(ev.xdata, ev.ydata)
        elif k == 'n' and ev.inaxes is self.ax:
            a = self.nearest(ev.xdata, ev.ydata)
            if a:
                self.start_rename(a)
        elif k == 's':
            save_apertures(self.aperture_file, self.apertures, self.wcs, self.ap_stars)
            self.say(f'saved {self.aperture_file.name}')
        elif k == 'l' and self.aperture_file.exists():
            self.load_aperture_file()
            self.draw_apertures()
            self.update_zooms()
        elif k == 'a':
            self.run()
        elif k == 'A':
            self.auto_from_field()
        elif k in ('1', '2') and ev.inaxes is self.ax:
            a = self.nearest(ev.xdata, ev.ydata)
            if a:
                self.zoom_names[int(k) - 1] = a.name
                self.update_zooms()
        elif k == 'i':
            self._skip_ident = False
            if not self._unidentified():    # everything named: look all of them up again
                self.ap_stars.clear()
            self.start_identify()
        elif k == 'p' and self._solve_job is None:
            self.start_solve(force=True)
        elif k in ('ctrl+o', 'cmd+o'):
            self.open_other()
        elif k == 'escape':
            self.stop_jobs()
        elif k == 'N':
            self.toggle_names()
        elif k == 'e':
            self.send_event()

    # ---------------------------------------------------------------- open another movie

    def open_other(self, path: Optional[str] = None) -> Optional['Viewer']:
        """Open button / ctrl+o: another movie in a new window (same config and calibration);
        this one closes. Apertures are not saved on the way (s saves them)."""
        if self._job is not None:
            self.say('analysis running: open another movie when it is done')
            return None
        path = path or ask_movie_path(self.path.parent)
        if not path:
            return None
        try:
            new = Viewer(path, self.cfg, self.calibration)
        except Exception as e:
            self.say(f'cannot open {Path(path).name}: {e}')
            return None
        self.close()
        with warnings.catch_warnings():    # non-GUI backends (tests) warn that they cannot show
            warnings.simplefilter('ignore')
            new.fig.show()
        return new

    def close(self):
        for name in ('timer', '_play_timer', '_solve_timer', '_ident_timer', '_stack_timer', '_send_timer'):
            t = getattr(self, name, None)
            if t is not None:
                t.stop()
        plt.close(self.fig)

    # ---------------------------------------------------------------- analysis

    def ensure_target(self) -> Optional[str]:
        """The target aperture's name. When none has the target role (an aperture file of PyMovie,
        or one saved by PyStarLight 0.1, which lost it), the first red / green aperture without a
        role, else the only aperture without one, gets it, with a WARNING; an aperture with another
        role (reference, check, sky) never does. None (nothing to analyse) when no such aperture."""
        t = next((a for a in self.apertures if a.role == 'target'), None)
        if t is not None:
            return t.name
        free = [a for a in self.apertures if not a.role]
        pick = (next((a for a in free if a.color in ('red', 'green')), None)
                or (free[0] if len(free) == 1 else None))
        if pick is None:
            self.say('no target: none of the apertures has the target role; t over the occulted star, '
                     'then run again')
            return None
        pick.role = 'target'
        star = self.ap_stars.get(pick.name)
        msg = (f'WARNING no aperture had the target role: {pick.name}'
               + (f' ({star.name})' if star is not None and star.name else '')
               + ' taken as the target (the first red / green aperture without a role); t over another '
               'star changes it')
        print(msg, flush=True)
        self.say_job(msg)
        return pick.name

    def run(self):
        if self._job is not None or not self.apertures:
            return
        if self.ensure_target() is None:
            return
        self.drop_doubles()                         # one star, two apertures: never analysed so
        aps = [Aperture(**{k: getattr(a, k) for k in AP_FIELDS}) for a in self.apertures]
        start = self.index
        # names are a bonus: not while a solve / identification still runs, or after Esc
        busy = self._solve_job is not None or self._ident_job is not None
        missing = [] if busy or self._skip_ident else self._unidentified()
        self._result = self._error = None
        self._messages = []

        def work():
            try:
                if missing:
                    try:
                        self.identify_apertures(missing, frame=start,
                                                log=lambda m: setattr(self, '_progress', (0, self.n - 1)))
                    except Exception as e:   # names are a bonus
                        print(f'identification failed: {e}')
                save_apertures(self.aperture_file, self.apertures, self.wcs, self.ap_stars)
                if self.calibration is None:          # dark/flat clips from the config (cached)
                    from .calibrate import from_config
                    self.calibration = from_config(self.cfg, log=lambda m: setattr(self, '_cal_msg', m))
                self._result = run_analysis(self.path, aps, start, self.n - 1, self.cfg, self.calibration,
                                            progress=self._on_progress)
            except Exception as e:   # shown in the status line; the GUI keeps running
                self._error = e
        self._live = None
        self._live_frame = None
        self._job = threading.Thread(target=work, daemon=True)
        self._job.start()
        self.timer.start()

    def _on_progress(self, frame, values):
        """Called by the worker for every frame: only remember the latest (cheap)."""
        self._progress = (frame, self.n - 1)
        self._live = (frame, values)

    def poll(self):
        i, last = self._progress
        if self._job is not None and self._job.is_alive():
            cal = getattr(self, '_cal_msg', '')
            self.say(f'analysing ... frame {i} / {last}' if i else (cal or 'starting ...'))
            live = self._live
            now = time.monotonic()
            if (live is not None and now - self._live_shown >= LIVE_ZOOM_INTERVAL and any(self.zoom_names)
                    and live[0] != self._live_frame):
                self._live_shown = now
                fr, values = live
                self._live_frame = fr
                self.movie = open_movie(str(self.path))
                self.update_zooms(image=self.movie.read(fr).image,
                                  readings={n: readings_of(v) for n, v in values.items()}, frame=fr)
                self.movie.close()
            return
        self.timer.stop()
        self._job = None
        lc = self._result
        if lc is None:
            self.say(f'analysis failed: {self._error!r}')
            return
        self.set_time_base(lc)
        csv = self.path.with_suffix('.csv')
        stars = self.all_stars()
        notes = self.measure_saturation(lc)
        lc.to_pymovie_csv(str(csv), at_frame=self.index, wcs=self.wcs, stars=stars, notes=notes)  # PyOTE
        lc.to_csv(str(self.path.with_suffix('.pystarlight.csv')), wcs=self.wcs, stars=stars, notes=notes)
        self._track = {n: (lc[n]['frame'], lc[n]['xc'], lc[n]['yc']) for n in lc.names
                       if 'xc' in lc[n]}
        self._lc = lc
        self.update_zooms()
        if self.show_result() is False:              # it said why (e.g. no references)
            return
        formats = ", ".join(self.cfg["plot"]["formats"])
        self.say(f'wrote {csv.name}, {self.event_path().name}, {self.path.stem}.report.json / .txt, '
                 f'{self.path.stem}-summary[-mag], '
                 f'-mag-hist ({formats}); {self.photometry_summary(lc)}'
                 f'roles and Y G W R now update the plot; {self.step_summary()}')
        print(self.step_summary())
        if self.cfg.get('output', {}).get('stack_image'):
            self.start_stack(lc)
        self.start_exports(lc)
        if (self.cfg.get('pysyzygos_observations') or {}).get('auto_send'):
            self.send_event()

    def run_batch(self) -> int:
        """--batch: plate solve, apertures (request_auto, or the saved ones), analysis and its
        files, the field stack and the send as configured; then return (0: results written).
        Agg timers never fire, so the jobs are polled here."""
        def wait(job, poll):
            while getattr(self, job, None) is not None and getattr(self, job).is_alive():
                time.sleep(0.2)
                poll()
        wait('_solve_job', self._poll_solve)
        if self._solve_job is not None:
            self._poll_solve()
        self.finish_jobs()                          # the automatic apertures (and run)
        if getattr(self, '_auto_ok', None) is False:
            print('auto: no target or no references found: nothing analysed')
            return 1
        if self._job is None and self._lc is None:
            wait('_ident_job', self._poll_identify)
            if self._ident_job is not None:
                self._poll_identify()
            if not self.apertures:
                print('no apertures: --auto places them, or save some in the viewer (s)')
                return 1
            self.run()
        wait('_job', self.poll)
        if self._job is not None:
            self.poll()
        if self._lc is None:
            return 1
        wait('_stack_job', lambda: None)
        if getattr(self, '_stack_job', None) is not None:
            self._poll_stack()
        wait('_send_job', lambda: None)
        if getattr(self, '_send_job', None) is not None:
            self._poll_send()
        self.finish_jobs()                          # Tangra .lc, movie copy
        return 0

    # ---------------------------------------------------------------- Tangra .lc, movie copy

    def start_exports(self, lc):
        """[output] tangra_lc / movie: <movie>.lc (Tangra 3, re-measurable) and a compressed
        copy of the movie (.mp4 / .mkv), each in the background (both read the whole movie)."""
        from . import tangra
        oc = self.cfg.get('output', {})
        frames = lc[lc.names[0]]['frame']
        start, stop = int(frames[0]), int(frames[-1])
        if oc.get('tangra_lc'):
            out = self.path.with_suffix('.lc')
            level = (getattr(self, '_saturation', None) or {}).get('level')

            def work_lc():
                from .station import movie_format, station_of
                eq = station_of(lc.metadata or {}, movie_format(self.path)).get('equipment', {})
                with open_movie(str(self.path)) as mv:
                    return tangra.write_lc(lc, mv, out, camera=str(eq.get('camera') or ''),
                                           full_scale=level)

            def done_lc(res, err):
                msg = (f'Tangra .lc failed: {err}' if err else
                       f'wrote {out.name} for Tangra ({", ".join(res["objects"])}; {res["frames"]} frames)')
                print(msg)
                self.say(msg)
            self._background('tangra_lc', work_lc, done_lc)
        kind = str(oc.get('movie') or '').lower().lstrip('.')
        if kind in ('mp4', 'mkv'):
            out_mv = self.path.with_suffix('.' + kind)
            if out_mv.resolve() == self.path.resolve():
                return

            def work_movie():
                with open_movie(str(self.path)) as mv:
                    return tangra.write_movie(mv, out_mv, start, stop, lossless=kind == 'mkv',
                                              crf=int(oc.get('movie_crf', 23)),
                                              bin_factor=int(oc.get('movie_bin', 2)),
                                              min_width=int(oc.get('movie_min_width', 640)),
                                              target=bool(oc.get('movie_target', True)),
                                              curve=bool(oc.get('movie_curve', True)))

            def done_movie(res, err):
                msg = (f'movie copy failed: {err}' if err else
                       f'wrote {out_mv.name} ({res["frames"]} frames, {res["bytes"] / 1e6:.1f} MB)')
                print(msg)
                self.say(msg)
            self._background('movie', work_movie, done_movie)
        elif kind:
            print(f'[output] movie = "{kind}": use "mp4", "mkv" or ""')

    # ---------------------------------------------------------------- stacked field image

    def start_stack(self, lc):
        """Registered stack of the analysed frames, annotated, in the background."""
        from .stacking import attach_wcs, stack_field
        from .wcs.solve import solution_path, stack_frames
        oc = self.cfg['output']
        self._stack_msg = 'stacking ...'
        self._stack_done = None
        self._stack_result = None
        apertures = list(self.apertures)
        stars, ap_stars = self.all_stars(), dict(self.ap_stars)

        def work():
            try:
                with open_movie(str(self.path)) as mv:
                    st = stack_field(mv, lc, max_frames=int(oc.get('stack_max_frames') or 0),
                                     calibration=self.calibration,
                                     progress=lambda k, n: setattr(self, '_stack_msg', f'stacking {k}/{n}'))
                    if self.wcs is not None:
                        meta_p = solution_path(self.path).with_suffix('.json')
                        meta = json.loads(meta_p.read_text()) if meta_p.exists() else {}
                        solved = stack_frames(mv, int(meta.get('stack_start', 0)),
                                              int(self.cfg['astrometry']['stack_frames']))
                        attach_wcs(st, self.wcs, solved)
                    mv.close()
                stem = str(self.path.with_name(self.path.stem + '-stack'))
                self._stack_result = (st, stem, apertures, lc, stars, ap_stars, self.path.stem,
                                      tuple(oc.get('stack_formats', ('svg', 'png'))))
            except Exception as e:
                self._stack_msg = f'stacking failed: {e!r}'
        self._stack_job = threading.Thread(target=work, daemon=True)
        self._stack_job.start()
        self._stack_timer = self.fig.canvas.new_timer(interval=500)
        self._stack_timer.add_callback(self._poll_stack)
        self._stack_timer.start()

    def _poll_stack(self):
        if self._stack_job.is_alive():
            self.say_job(self._stack_msg)
            return
        self._stack_timer.stop()
        if self._stack_result is not None:
            st, stem, apertures, lc, stars, ap_stars, title, formats = self._stack_result
            try:
                from .stacking import save_field_stack
                self._stack_done = save_field_stack(st, stem, apertures, lc, stars=stars, ap_stars=ap_stars,
                                                    title=title, formats=formats)
            except Exception as e:
                self._stack_msg = f'stacking failed: {e!r}'
        if self._stack_done:
            names = sorted({Path(p).name for p in self._stack_done})
            self.say_job('stacked field: ' + ', '.join(names))
        else:
            self.say_job(self._stack_msg)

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

    # ---------------------------------------------------------------- saturated stars

    def saturation_level(self) -> tuple[Optional[float], str]:
        """Full scale of the recording's pixels (saturation.full_scale), else the data type's."""
        from . import saturation as sat
        level, how = sat.full_scale(getattr(self.movie, 'metadata', {}),
                                    getattr(self.movie, 'max_pixel_value', None))
        if level is None and self.image is not None and self.image.dtype.kind == 'u':
            level, how = float(np.iinfo(self.image.dtype).max), f'{self.image.dtype.itemsize * 8}-bit data'
        return level, how

    def is_saturated(self, a) -> bool:
        """The star in aperture a is saturated on the frame shown (centre +- 6 px, >= 90 % of full
        scale)."""
        from . import saturation as sat
        if self.image is None:
            return False
        level, _ = self.saturation_level()
        if not level:
            return False
        cx, cy = a.center
        x0, y0 = max(0, int(round(cx)) - 6), max(0, int(round(cy)) - 6)
        cut = self.image[y0:int(round(cy)) + 7, x0:int(round(cx)) + 7]
        return bool(cut.size) and float(cut.max()) >= sat.FRACTION * level

    def warn_if_saturated(self, a):
        if a.role in ('reference', 'check', 'target') and self.is_saturated(a):
            self.say(f'{a.name}: SATURATED star (brightest pixel >= 90 % of full scale): '
                     + ('its depth and magnitudes are not reliable' if a.role == 'target' else
                        'it is left out of the evaluation; pick a fainter star'))

    def measure_saturation(self, lc) -> list[str]:
        """After a run: the fraction of frames each aperture is saturated in (self._saturation);
        header lines for the CSV files."""
        from . import saturation as sat
        level, how = sat.level_of(lc, getattr(lc, 'metadata', None),
                                  dtype=self.image.dtype if self.image is not None else None,
                                  max_value=getattr(self.movie, 'max_pixel_value', None))
        stars = [n for n in lc.names if lc.roles.get(n) != 'sky']
        rep = sat.report(lc, level, stars)
        self._saturation = {'level': level, 'level_from': how, 'fraction': sat.FRACTION,
                            'max_fraction_of_frames': sat.MAX_FRACTION, 'frames_saturated': rep}
        hit = sat.describe(rep)
        if level is None:
            return ['saturation: full scale not known, not checked']
        return [f'saturation: >= {sat.FRACTION:.0%} of {level:g} ({how}); '
                + (f'saturated frames: {hit}; references and check stars saturated in more than '
                   f'{sat.MAX_FRACTION:.0%} of the frames are left out' if hit else 'no star saturated')]

    def unsaturated(self, target, refs, checks):
        """References and check stars without saturation (saturation.split); the ones left out
        and a warning go to self._saturation and the job line."""
        from . import saturation as sat
        info = getattr(self, '_saturation', None)
        rep = (info or {}).get('frames_saturated') or {}
        good_refs, bad_refs = sat.split(refs, rep)
        good_checks, bad_checks = sat.split(checks, rep)
        warn = []
        if bad_refs:
            if good_refs:
                warn.append(f'saturated references left out: {", ".join(bad_refs)}')
            else:                               # nothing else to normalise with: keep, say so
                good_refs = refs
                warn.append('ALL references are saturated: normalisation and magnitudes are not '
                            'reliable; pick fainter references')
        if bad_checks:
            warn.append(f'saturated check stars left out: {", ".join(bad_checks)}')
        if rep.get(target, 0) > sat.MAX_FRACTION:
            warn.append(f'the target {target} is saturated in {100 * rep[target]:.0f} % of the frames: '
                        'event depth and magnitudes are not reliable (the timing is)')
        if info is not None:
            info.update(excluded_references=[r for r in bad_refs if r not in good_refs],
                        excluded_checks=bad_checks, warnings=warn)
        if warn:
            msg = 'WARNING: ' + '; '.join(warn)
            print(msg)
            self.say_job(msg)
        return good_refs, good_checks

    def set_time_base(self, lc):
        """Figures and the step fit on mid-exposure times: lc.time_shift_s from where the
        recording's time stamps sit in the exposure (station.time_reference); the CSV files keep
        the time stamps as recorded."""
        from .station import mid_exposure_shift_s, movie_format, station_of
        lc.movie_start = getattr(self, '_movie_start', None)   # the time axes start at the movie's frame 0
        lc.time_shift_s = 0.0
        t = plot.seconds(lc)
        dt = np.diff(t[np.isfinite(t)])
        interval = float(np.median(dt)) if dt.size else None
        timing = station_of(getattr(lc, 'metadata', {}) or {}, movie_format(self.path))['timing']
        lc.time_shift_s, how = mid_exposure_shift_s(timing, interval)
        self._time_base = {'timestamp_reference': timing.get('timestamp_reference'),
                           'timestamp_reference_source': timing.get('timestamp_reference_source'),
                           'shift_to_mid_exposure_s': lc.time_shift_s, 'time_shift': how}
        print(f'{self.path.name}: {how} ({timing.get("timestamp_reference_source")})')
        return lc.time_shift_s

    def show_result(self):
        """The summary figure of the last run (drawn again in its window if that is still open)
        and its saved files."""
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
        """One summary figure of the last result (plot.summary), drawn again in its window if that is
        still open, saved as <movie><suffix>; the magnitude one with the step fit and the prediction."""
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
        prediction box), event.json "prediction" and a status line with observed - predicted."""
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
        """The step fit's minimum drop as a fraction of the flux: [analysis] step_min_drop_mag, or
        with a PySyzygos prediction step_min_drop_predicted x its predicted flux drop (in flux, not
        mag: a predicted 13 mag would ask more than any noise-limited bottom shows), the larger."""
        from .steps import min_drop_fraction
        a = self.cfg['analysis']
        own = min_drop_fraction(float(a.get('step_min_drop_mag', 0.0) or 0.0))
        share = float(a.get('step_min_drop_predicted', 0.0) or 0.0)
        pred = (self._prediction or {}).get('drop_fraction')
        return max(own, share * pred) if pred and share > 0 else own

    def prediction_report(self) -> Optional[dict]:
        """prediction.compare of the last result's step fit with the PySyzygos prediction (None: none)."""
        if not self._prediction or not self._event_args:
            return None
        from . import prediction as pr
        from . import steps as st
        lc, *_, (fit, m0) = self._event_args
        date = next((d for d in lc.date if d), '')
        return pr.compare(self._prediction, st.event_report(fit, date, m0, self._mag_band))

    def prediction_lines(self) -> Optional[list[str]]:
        """Two lines (prediction.describe): the prediction, the observation with O-C; None without one."""
        from . import prediction as pr
        cmp = self.prediction_report()
        return pr.describe(cmp) if cmp else None

    def start_diffraction(self):
        """[diffraction] enabled: the diffraction-aware fit (diffraction.from_steps) of the step fit's
        main event, in the background (JPL Horizons gives distance and shadow speed unless the config
        does); then the <movie>-diffraction figure (step fit vs diffraction fit), event.json
        "diffraction_fit" and a status line with the time differences."""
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
        """The <movie>-diffraction figure of the last diffraction fit (plot.diffraction_compare, with
        the step fit's levels, DNR and the prediction), drawn again in its window if still open."""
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
        """'diffraction fit: D +12.3 ms, R -8.1 ms vs the step fit (...)' of the last result."""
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
        return self.path.with_name(self.path.stem + '.event.json')

    def write_event(self, lc, target, refs, checks, steps) -> dict:
        """<movie>.event.json: object, target star, references and check stars, and the step fit
        of the target (steps.event_report: levels in flux and magnitude, D/R times in UTC with
        errors, durations). Written with every result plot."""
        from dataclasses import asdict
        from datetime import datetime, timezone

        from . import steps as st
        from .movie import object_name
        from .station import movie_format, station_of

        def clean(v):                       # JSON: no NaN, no numpy scalars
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
        return rec

    def lc_info(self, lc, target, refs, checks) -> dict:
        """Facts of the light curve for the JSON report and the log: valid points of the target,
        the frames analysed (whole movie or a part), comparison stars, the time stamps' check."""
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
        <movie>.analysis-log.txt (this analysis' log), rewritten with every event.json."""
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

    def write_iotaes(self, rec: dict):
        """[output] iotaes_report: <movie>.report.txt, the IOTA-ES report form drafted from the event
        record and the config's [observer] (iotaes.report_text); rewritten with every event.json."""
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
        difference to the step fit, levels, double-star share, settings and geometry."""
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

    def _result_title(self, target) -> str:
        """'<movie> - candidate TYC 3574-1718-1': the identified star in the target aperture."""
        st = self.ap_stars.get(target)
        return self.path.stem + (f' - candidate {st.name}' if st is not None and st.name else '')

    def _magnitude_curves(self, lc, target, refs, window, others=()):
        """({name: magnitudes} of the target, references and others, y label, (step fit, m0)) for the
        magnitude summary: on the Gaia G scale of the identified references (V if none has G),
        else relative to the references (normalize.magnitudes). The step fit (steps.fit_steps)
        is of the target's flux relative to the same ensemble, so m = m0 - 2.5 log10(flux)."""
        from . import normalize as nz
        from . import steps as st
        stars = {r: self.ap_stars.get(r) for r in refs}
        g = {r: st.gmag for r, st in stars.items() if st is not None and st.gmag is not None}
        v = {r: st.vmag for r, st in stars.items() if st is not None and st.vmag is not None}
        ref_mags, band = (g, 'G') if g else ((v, 'V') if v else ({}, ''))
        self._mag_band = band
        signals = {n: lc[n]['signal'] for n in [target, *refs, *others]}
        a = self.cfg['analysis']
        t = plot.seconds(lc)
        signals = self._cloud_corrected(lc, signals, target, refs, t)
        mags, calibrated = nz.magnitudes(signals, refs, ref_mags, window=window)
        ens, m0, _ = nz.ensemble(signals, refs, ref_mags, window=window)
        flux = np.asarray(signals[target], dtype=float) / ens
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

    def _cloud_corrected(self, lc, signals: dict, target, refs, t) -> dict:
        """[analysis] cloud_correction = "auto" with sky apertures (k): the signals divided by each
        star's transmission traced by the background beside it (clouds.sky_correction), when the sky
        aperture's signal is fit for it; else unchanged. The outcome in self._cloud (event.json, log)."""
        a = self.cfg['analysis']
        self._cloud = None
        sky = [ap.name for ap in self.apertures if ap.role == 'sky' and ap.name in lc.columns]
        if not sky or str(a.get('cloud_correction', 'auto')).lower() == 'off':
            return signals
        from . import clouds
        dt = float(np.nanmedian(np.diff(t))) if len(t) > 1 else 1.0
        res = clouds.sky_correction(lc, list(signals), refs, sky, target, dt,
                                    smooth_s=float(a.get('cloud_smooth_s', 5.0)),
                                    min_r=float(a.get('cloud_min_r', 0.5)),
                                    min_gain=float(a.get('cloud_min_gain', 0.1)))
        factors = res.pop('factors', None)
        self._cloud = res
        msg = f"cloud correction from the sky aperture: {'applied' if res['applied'] else 'not applied'}, " \
              f"{res['why']}"
        print(msg)
        self.say_job(msg)
        if not factors:
            return signals
        return {n: np.asarray(v, dtype=float) / factors[n] for n, v in signals.items()}

    @property
    def double_file(self) -> Path:
        """<movie>.double.json: hints on a double star and the D / R order by hand (doublestar)."""
        return self.path.with_name(self.path.stem + '.double.json')

    def _label_stars(self, fit):
        """Which star each step belongs to (doublestar.label -> fit.stars, D1 / R2 ... in figures,
        event.json, the JSON report's secondStar): when the fit has more than one D or R, or
        <movie>.double.json gives hints or the order by hand. A plain D and R stays D / R."""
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
        "auto": only when the references show clouds (clouds.cloudy)."""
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

    @staticmethod
    def photometry_summary(lc) -> str:
        """'photometry auto: circle (references 3.8 % vs optimal 6.7 %); ' after a run."""
        p = getattr(lc, 'photometry', None) or {}
        t = p.get('target') or {}
        tgt = ''
        if t.get('chosen') and t['chosen'] != 'run':
            tgt = (f"target (experimental): {t['chosen']}, noise {100 * t['noise'][t['chosen']]:.1f} % vs "
                   f"{100 * t['run_noise']:.1f} %, aperture correction {t['aperture_correction']:.3f}; ")
        elif t:
            tgt = 'target (experimental): as the stars; '
        if p.get('requested') != 'auto':
            return tgt
        sc = p.get('reference_scatter', {})
        name = {'aperture': 'circle', 'optimal': 'optimal'}
        other = next((m for m in sc if m != p['method']), None)
        if p['method'] not in sc or other is None:
            return f'photometry auto: {name[p["method"]]} ({p.get("why", "")}); ' + tgt
        return (f'photometry auto: {name[p["method"]]} (references {sc[p["method"]] * 100:.1f} % vs '
                f'{name[other]} {sc[other] * 100:.1f} %); ' + tgt)

    def step_summary(self) -> str:
        """'events: D at 04:24:13.012 UTC +- 0.011 s (...); R at ...' of the last result plot."""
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

    def _target_and_refs(self):
        norm = {n for n, r in self.roles.items() if r['normalize']}
        target = next((a.name for a in self.apertures if a.role == 'target'), None)
        refs = [a.name for a in self.apertures if a.role in norm]
        if target is None:          # PyMovie colours: first red/green is the target, yellows are refs
            free = [a for a in self.apertures if not a.role]      # never a reference / check / sky star
            reds = [a.name for a in free if a.color in ('red', 'green')]
            target = reds[0] if reds else (free[0].name if len(free) == 1 else None)
            refs = refs or [a.name for a in self.apertures if a.color == 'yellow']
        return target, refs


def main(argv=None):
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
