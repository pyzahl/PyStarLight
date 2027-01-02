"""Player: step through a recording (RAVF, SER, ADV/AAV, AVI, FITS folder), check its
time stamps and per-frame status, stack a frame range and plate-solve it.

    uv run pystarlight player FILE      (or: pystarlight-player FILE,
                                         python -m pystarlight.capture.player FILE)

The camera app's "Play last clip" button starts it on the file just recorded.

  - Image: the frame, levels auto (zscale, optionally per frame) or manual black / white
    point as in pystarlight-view, display gamma, zoom/pan as in the camera app.
  - Timing: UTC of every frame, the step to the previous one against the typical step, a plot
    of the steps over the whole file (click to jump; red: problems), dropped / duplicated /
    irregular frames (timestamps.timing.check_timing); RAVF also sequence-number gaps,
    exposure, GPS satellites, fix and almanac status per frame.
  - Test clock (panel "Test clock", key t): reads the LED test clock (camera-test-clock/ in the
    repo) on each frame: its time against the frame's stamp, to its 0.1 ms step, and with one
    0.1 ms LED switching in the exposure the exposure start to a few µs; LEDs marked on the
    image; "All frames": offset, drift, scatter and the exposure that fits (capture.testclock).
  - Stack & plate solve a frame range ([ and ] set it): frames aligned on the stars and
    averaged (capture.stacker), solved (wcs.solve_stack: local astrometry.net or nova),
    brightest stars named; optionally saved as the movie's plate solution for
    pystarlight-view (<movie>.wcs.fit, .wcs.json, .stars.json).

Keys: Space play/pause, Left/Right frame, PgUp/PgDn 10 frames, Home/End, n/b next/previous
problem, [ / ] stack range from/to here, a auto levels, d/D gamma, s stack & solve,
c back to the frames, t test clock, q quit.
"""
import argparse
import json
import math
import os
import shutil
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from . import testclock
from .cameras import pixel_um
from .imageview import ImageView
from .playdata import TICKS_UNIX_EPOCH, frame_time_s, load_analysis, load_timing, ravf_headers  # noqa: F401
from .qt import QShortcut, QtCore, QtGui, QtWidgets, Signal, event_pos, exec_app, fix_cv2_qt_env
from .stacker import LiveStacker
from .version import PLAYER_VERSION
from .widgets import CollapsibleBox, LevelsBox, grid_box, zscale

FIX_NAMES = {0: "no fix", 1: "time kept", 2: "time fix", 3: "time + position"}
DISPLAY_STEPS = 4095                       # black..white in this many steps before the gamma LUT


# ---------------------------------------------------------------------------
# Time stamps and per-frame status of a whole file (playdata.py: load_timing)
# ---------------------------------------------------------------------------
def problems(times, info):
    """Timing problems of a recording: check_timing on the stamps, RAVF sequence gaps.

    Args:
        times (numpy.ndarray): time stamp of each frame, s (nan: none).
        info (list[dict]): per-frame status (playdata.load_timing); [] without.

    Returns:
        tuple[dict[int, str], object]: text by frame index, in order, and check_timing's report (None
            with fewer than two time stamps).
    """
    from ..timestamps.timing import check_timing
    out = {}
    rep = check_timing(times) if np.isfinite(times).sum() >= 2 else None
    if rep is not None:
        for r, k in rep.dropped:
            out[r] = f"{k} frame(s) missing before (time step)"
        for r in rep.duplicates:
            out[r] = "same time as the previous frame"
        for r in rep.backwards:
            out[r] = "earlier than the previous frame"
        for r in rep.irregular:
            out[r] = "irregular step"
        for r in rep.unreadable:
            out[r] = "no time stamp"
    seq = [d.get("sequence") for d in info]
    if info and all(s is not None for s in seq):
        gaps = np.diff(np.asarray(seq, dtype=np.int64))
        for r in np.flatnonzero(gaps != 1):
            text = (f"sequence +{gaps[r]}: {gaps[r] - 1} frame(s) dropped" if gaps[r] > 1
                    else f"sequence step {gaps[r]}")
            out[int(r) + 1] = out.get(int(r) + 1, "") + ("; " if int(r) + 1 in out else "") + text
    return dict(sorted(out.items())), rep


def utc_text(t):
    """A frame's time as text.

    Args:
        t (float): Unix time or seconds of the day, s (nan: none).

    Returns:
        str: date and time to the µs; only the time of day when t has no date; '-' without a time.
    """
    if not np.isfinite(t):
        return "-"
    if t < 86400 * 2:                                       # seconds of the day only
        return time.strftime("%H:%M:%S", time.gmtime(t)) + f".{t % 1:.6f}"[2:]
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


# ---------------------------------------------------------------------------
# Step plot
# ---------------------------------------------------------------------------
class StepPlot(QtWidgets.QWidget):
    """Time step to the previous frame (ms) over the whole file; the current frame is a
    vertical line, problem frames are red ticks. Click / drag jumps there. With an analysis
    (set_curve) a second track below: the target's light curve, its step-fit levels and D/R."""

    clicked = Signal(int)

    def __init__(self):
        """An empty plot ("time steps: loading...")."""
        super().__init__()
        self.setMinimumHeight(90)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        self.dt = None              # ms per frame (nan for the first / unknown)
        self.flags = []
        self.current = 0
        self.step = None
        self.curve = None           # load_analysis(): the target's light curve
        self.setToolTip(
            "Frame timing: the time step from each frame to the next one before it, in ms, over "
            "the whole file (light blue; each pixel column spans its frames' smallest to largest "
            "step). Dashed: the typical step. Red ticks: dropped / duplicated / irregular frames. "
            "Yellow: the frame shown. Click or drag to jump.\n"
            "Below, if the recording was analysed: the target's flux (target / reference "
            "ensemble), the step fit's levels (green) and D / R times (magenta).")

    def set_curve(self, curve):
        """Show an analysis' light curve as a second track.

        Args:
            curve (dict | None): playdata.load_analysis' result; None: the time steps only.
        """
        self.curve = curve
        self.setMinimumHeight(180 if curve else 90)
        self.update()

    def set_data(self, times, flags, step_s):
        """Show the time steps of a recording.

        Args:
            times (numpy.ndarray): time stamp of each frame, s (nan: none).
            flags (Iterable[int]): frames with a timing problem (red ticks).
            step_s (float | None): the typical step, s; None or nan: not drawn.
        """
        self.dt = np.concatenate([[np.nan], np.diff(times) * 1000.0]) if len(times) else None
        self.flags = list(flags)
        self.step = step_s * 1000 if step_s and np.isfinite(step_s) else None
        self.update()

    def set_current(self, i):
        """Move the line of the current frame.

        Args:
            i (int): the frame's index.
        """
        self.current = i
        self.update()

    def _x(self, i, n):
        return 4 + (self.width() - 8) * i / max(1, n - 1)

    def paintEvent(self, event):
        """Paint the time steps, the problem ticks, the light curve (if any) and the current frame's line.

        Args:
            event (QtGui.QPaintEvent): the paint event.
        """
        p = QtGui.QPainter(self)
        p.fillRect(self.rect(), QtGui.QColor("#1e1e1e"))
        dt = self.dt
        if dt is None or not np.isfinite(dt).any():
            p.setPen(QtCore.Qt.gray)
            p.drawText(self.rect(), QtCore.Qt.AlignCenter, "time steps: loading..." if dt is None
                       else "no time stamps")
            p.end()
            return
        n, w, H = len(dt), self.width(), self.height()
        h = int(H * 0.45) if self.curve else H          # the timing track; the light curve below
        ok = dt[np.isfinite(dt)]
        lo, hi = np.percentile(ok, (0.5, 99.5)) if len(ok) > 10 else (ok.min(), ok.max())
        if self.step:
            lo, hi = min(lo, 0.5 * self.step), max(hi, 1.5 * self.step)
        span = max(hi - lo, 1e-6)

        def y(v):
            return h - 14 - (h - 22) * (min(max(v, lo), hi) - lo) / span

        if self.step:
            p.setPen(QtGui.QPen(QtGui.QColor("#555555"), 1, QtCore.Qt.DashLine))
            p.drawLine(QtCore.QPointF(4, y(self.step)), QtCore.QPointF(w - 4, y(self.step)))
        # min/max per pixel column
        cols = max(1, w - 8)
        edges = np.linspace(0, n, cols + 1).astype(int)
        p.setPen(QtGui.QColor("#4fc3f7"))
        for c in range(cols):
            seg = dt[edges[c]:max(edges[c + 1], edges[c] + 1)]
            seg = seg[np.isfinite(seg)]
            if len(seg):
                p.drawLine(QtCore.QPointF(4 + c, y(seg.min())), QtCore.QPointF(4 + c, y(seg.max())))
        p.setPen(QtGui.QColor("#ff5252"))
        for i in self.flags:
            x = self._x(i, n)
            p.drawLine(QtCore.QPointF(x, h - 10), QtCore.QPointF(x, h - 2))
        p.setPen(QtCore.Qt.lightGray)
        p.drawText(6, 12, f"frame step, max {hi:.1f} ms")
        p.drawText(6, h - 14, f"min {lo:.1f} ms")
        if self.step:
            p.setPen(QtGui.QColor("#9e9e9e"))
            p.drawText(QtCore.QRectF(0, y(self.step) - 13, w - 8, 12), QtCore.Qt.AlignRight,
                       f"typical {self.step:.2f} ms")
        if self.curve:
            self._paint_curve(p, n, w, h, H)
        p.setPen(QtGui.QColor("#ffd600"))
        x = self._x(self.current, n)
        p.drawLine(QtCore.QPointF(x, 0), QtCore.QPointF(x, H))
        p.end()

    def _paint_curve(self, p, n, w, top, H):
        """The light-curve track (top .. H): flux per frame (min / max per pixel column), the
        step fit's levels and D / R."""
        c = self.curve
        frames, flux = c["frames"], c["flux"]
        p.setPen(QtGui.QPen(QtGui.QColor("#444444")))
        p.drawLine(QtCore.QPointF(0, top), QtCore.QPointF(w, top))
        ok = np.isfinite(flux)
        if not ok.any():
            return
        lo, hi = np.percentile(flux[ok], (0.2, 99.8))           # the target's own range ...
        for _, _, f in c["levels"]:                             # ... and its fitted levels
            lo, hi = min(lo, f), max(hi, f)
        pad = 0.06 * max(hi - lo, 1e-6)
        lo, hi = lo - pad, hi + pad
        span = max(hi - lo, 1e-9)
        y0, y1 = top + 30, H - 6

        def y(v):
            return y1 - (y1 - y0) * (min(max(v, lo), hi) - lo) / span
        cols = max(1, w - 8)
        col = np.clip(((frames / max(1, n - 1)) * (cols - 1)).astype(int), 0, cols - 1)
        p.setPen(QtGui.QColor("#ffb74d"))
        for k in np.unique(col[ok]):
            seg = flux[ok & (col == k)]
            p.drawLine(QtCore.QPointF(4 + k, y(seg.min())), QtCore.QPointF(4 + k, y(seg.max())))
        p.setPen(QtGui.QPen(QtGui.QColor("#66bb6a"), 2))
        for i0, i1, f in c["levels"]:
            p.drawLine(QtCore.QPointF(self._x(i0, n), y(f)), QtCore.QPointF(self._x(i1, n), y(f)))
        p.setPen(QtGui.QPen(QtGui.QColor("#e040fb"), 1))
        for k, (i, kind, txt) in enumerate(c["marks"]):
            x = self._x(i, n)
            p.drawLine(QtCore.QPointF(x, y0 - 12), QtCore.QPointF(x, y1))
            # labels on two rows, so close D / R do not overlap
            p.drawText(QtCore.QPointF(x + 3, top + (26 if k % 2 else 14)), f"{kind} {txt}")
        p.setPen(QtCore.Qt.lightGray)
        p.drawText(6, top + 14, f"{c['target']}: flux relative to its median  ({c['source']})")
        p.setPen(QtGui.QColor("#9e9e9e"))
        for v in (0.0, 1.0):                                    # only where they fall in its range
            if lo <= v <= hi:
                p.drawText(QtCore.QRectF(0, y(v) - 13, w - 8, 12), QtCore.Qt.AlignRight, f"{v:g}")

    def mousePressEvent(self, e):
        """A click (or drag): emit clicked with the frame at that place.

        Args:
            e (QtGui.QMouseEvent): the mouse event.
        """
        if self.dt is not None and len(self.dt):
            n = len(self.dt)
            i = round((event_pos(e).x() - 4) / max(1, self.width() - 8) * (n - 1))
            self.clicked.emit(int(min(max(i, 0), n - 1)))

    mouseMoveEvent = mousePressEvent


# ---------------------------------------------------------------------------
# Window
# ---------------------------------------------------------------------------
def label_grid(grid, rows, start=0):
    """Fill two columns of a grid: a name and a value label per row.

    Args:
        grid (QtWidgets.QGridLayout): the grid.
        rows (Iterable[tuple[str, str]]): (key, name) of each row.
        start (int): the first row's number in the grid.

    Returns:
        dict[str, QtWidgets.QLabel]: the value labels by key.
    """
    labels = {}
    mono = QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont)
    for r, (key, name) in enumerate(rows, start):
        grid.addWidget(QtWidgets.QLabel(name), r, 0)
        lab = QtWidgets.QLabel("-", wordWrap=True)
        lab.setFont(mono)
        lab.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        grid.addWidget(lab, r, 1)
        labels[key] = lab
    return labels


RECORDINGS = (".ravf", ".ser", ".adv", ".aav", ".avi", ".mov", ".fits", ".fit", ".fts")
FITS_EXT = (".fits", ".fit", ".fts")


def dropped_path(mime):
    """The recording in a drag's data (Thunar, Nautilus, Dolphin ... send file URLs).

    The first local file with a recording's extension (a FITS frame: its folder), or a folder (of FITS
    frames).

    Args:
        mime (QtCore.QMimeData | None): the drag's data.

    Returns:
        str | None: the path, None when there is none.
    """
    if mime is None or not mime.hasUrls():
        return None
    for url in mime.urls():
        if not url.isLocalFile():
            continue
        p = url.toLocalFile()
        if os.path.isdir(p):
            return p
        if p.lower().endswith(RECORDINGS) and os.path.isfile(p):
            return os.path.dirname(p) if p.lower().endswith(FITS_EXT) else p
    return None


class PlayerWindow(QtWidgets.QMainWindow):
    timing_ready = Signal()
    clock_ready = Signal()

    def __init__(self, path=None, focal_mm=None, pixel_um_=None):
        """Build the player window, its keys and timers, and open a recording if given.

        Args:
            path (str | None): the recording to open.
            focal_mm (float | None): focal length for the plate-scale hint, mm; None: the recording's.
            pixel_um_ (float | None): pixel size for the hint, um; None: the recording's.
        """
        super().__init__()
        self.settings = QtCore.QSettings("PyStarLight", "review")   # its name before: keeps the layout
        self.setAcceptDrops(True)           # a recording dropped from a file manager opens
        self.mv = None
        self.path = None
        self.index = 0
        self.img = None
        self.times = np.zeros(0)
        self.info = []
        self.flags = {}
        self.report = None
        self.timing_note = ""
        self.focal_arg, self.pixel_arg = focal_mm, pixel_um_
        # stack & solve
        self.stacker = None
        self.stack_thread = None
        self.cancel = None
        self.job_log = ""
        self.solution = None
        self.stack_view = None              # stretched stack while it is shown
        self.stack_seen = -1
        self.timing_ready.connect(self.on_timing_ready)
        # LED test clock
        self.clock_layout = None            # testclock.Layout of this file
        self.clock_levels = None
        self.clock_reading = None           # testclock.Reading of the frame shown
        self.clock_thread = None
        self.clock_gen = 0                  # bumped on open: a late result of another file is dropped
        self.clock_note = ""
        self.clock_ready.connect(self.on_clock_ready)

        self.view = ImageView()
        self.view.changed.connect(self.redraw)
        self.plot = StepPlot()
        self.plot.clicked.connect(self.goto)
        self.slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.slider.valueChanged.connect(self.goto)
        self.frame_spin = QtWidgets.QSpinBox(keyboardTracking=False)
        self.frame_spin.valueChanged.connect(self.goto)
        self.play_button = QtWidgets.QPushButton("▶ Play")
        self.play_button.clicked.connect(self.toggle_play)
        self.fps_spin = QtWidgets.QDoubleSpinBox(decimals=1, minimum=0.5, maximum=100.0,
                                                 suffix=" fps", value=10.0)
        self.fps_spin.valueChanged.connect(lambda v: self.play_timer.setInterval(int(1000 / v)))
        prev_b = QtWidgets.QPushButton("◀ problem (b)")
        prev_b.clicked.connect(lambda: self.next_problem(-1))
        next_b = QtWidgets.QPushButton("problem (n) ▶")
        next_b.clicked.connect(lambda: self.next_problem(1))
        # open crosshair on the target where the recording was analysed (pystarlight analyze)
        self.target_check = QtWidgets.QCheckBox("Target")
        self.target_check.setChecked(self.settings.value("target_marker", True, type=bool))
        self.target_check.setToolTip("mark the analysis' target on each frame (its tracked "
                                     "centre), open in the middle so the star stays visible")
        self.target_check.setVisible(False)                 # until an analysis is found
        self.target_check.toggled.connect(lambda on: (self.settings.setValue("target_marker", on),
                                                      self.redraw()))
        bar = QtWidgets.QHBoxLayout()
        for w in (self.play_button, self.fps_spin, self.slider, self.frame_spin, prev_b, next_b,
                  self.target_check):
            bar.addWidget(w)
        bar.setStretch(2, 1)
        left = QtWidgets.QWidget()
        lcol = QtWidgets.QVBoxLayout(left)
        lcol.setContentsMargins(0, 0, 0, 0)
        lcol.addWidget(self.view, 1)
        lcol.addLayout(bar)
        lcol.addWidget(self.plot)

        panel = QtWidgets.QWidget()
        col = QtWidgets.QVBoxLayout(panel)
        col.addWidget(self.make_frame_box())
        col.addWidget(self.make_display_box())
        col.addWidget(self.make_stack_box())
        col.addWidget(self.make_clock_box())
        col.addWidget(self.make_file_box())
        col.addStretch(1)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidget(panel)
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(360)
        self.splitter = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        self.splitter.addWidget(left)
        self.splitter.addWidget(scroll)
        self.splitter.setStretchFactor(0, 1)
        self.setCentralWidget(self.splitter)
        self.status = QtWidgets.QLabel()
        self.statusBar().addWidget(self.status, 1)
        open_b = QtWidgets.QToolButton(text="Open…")
        open_b.clicked.connect(self.open_dialog)
        self.statusBar().addPermanentWidget(open_b)
        self.resize(1500, 950)
        self.splitter.setSizes([1100, 420])

        self.play_timer = QtCore.QTimer(self, interval=100)
        self.play_timer.timeout.connect(lambda: self.step(1, wrap=False))
        self.ui_timer = QtCore.QTimer(self, interval=250)
        self.ui_timer.timeout.connect(self.on_ui_timer)
        self.ui_timer.start()
        for key, fn in (("Space", self.toggle_play), ("Right", lambda: self.step(1)),
                        ("Left", lambda: self.step(-1)), ("PgDown", lambda: self.step(10)),
                        ("PgUp", lambda: self.step(-10)), ("Home", lambda: self.goto(0)),
                        ("End", lambda: self.goto(len(self.mv) - 1 if self.mv else 0)),
                        ("n", lambda: self.next_problem(1)), ("b", lambda: self.next_problem(-1)),
                        ("[", lambda: self.from_spin.setValue(self.index)),
                        ("]", lambda: self.to_spin.setValue(self.index)),
                        ("s", self.on_stack_button), ("a", self.levels.auto_levels),
                        ("d", lambda: self.levels.gamma_spin.setValue(self.levels.gamma - 0.1)),
                        ("Shift+D", lambda: self.levels.gamma_spin.setValue(self.levels.gamma + 0.1)),
                        ("c", self.show_frames), ("t", self.clock_check.toggle),
                        ("Esc", self.show_frames), ("q", self.close)):
            QShortcut(QtGui.QKeySequence(key), self, fn)
        if path:
            self.open(path)

    # ---- panels ----
    def make_frame_box(self):
        """Build the Frame panel: number, UTC, step, problem and status of the frame shown.

        Returns:
            QtWidgets.QGroupBox: the panel.
        """
        box, g = grid_box("Frame")
        self.F = label_grid(g, [("frame", "Frame"), ("utc", "UTC"), ("step", "Step"),
                                ("problem", "Problem"), ("status", "Status")])
        self.F["problem"].setStyleSheet("color: #d32f2f;")
        return box

    def make_display_box(self):
        """Build the Display panel: levels as in pystarlight-view (and the camera app), widgets.LevelsBox.

        Returns:
            LevelsBox: the panel.
        """
        self.levels = LevelsBox(self.shown_image)
        self.levels.changed.connect(self.redraw)
        return self.levels

    def make_stack_box(self):
        """Build the Stack & plate solve panel: frame range, optics, star names, buttons.

        Returns:
            CollapsibleBox: the panel.
        """
        box = CollapsibleBox("Stack & plate solve")
        g = box.grid
        self.from_spin = QtWidgets.QSpinBox(prefix="from ", keyboardTracking=False)
        self.to_spin = QtWidgets.QSpinBox(prefix="to ", keyboardTracking=False)
        from_b = QtWidgets.QPushButton("[ here")
        from_b.clicked.connect(lambda: self.from_spin.setValue(self.index))
        to_b = QtWidgets.QPushButton("] here")
        to_b.clicked.connect(lambda: self.to_spin.setValue(self.index))
        self.align_check = QtWidgets.QCheckBox("Align on the stars", checked=True)
        self.focal_spin = QtWidgets.QDoubleSpinBox(decimals=1, maximum=10_000.0, suffix=" mm")
        self.focal_spin.setSpecialValueText("unknown")
        self.pixel_spin = QtWidgets.QDoubleSpinBox(decimals=2, maximum=50.0, suffix=" µm")
        self.pixel_spin.setSpecialValueText("unknown")
        self.focal_spin.valueChanged.connect(self.show_scale)
        self.pixel_spin.valueChanged.connect(self.show_scale)
        self.scale_label = QtWidgets.QLabel()
        self.stars_spin = QtWidgets.QSpinBox(minimum=0, maximum=30, value=5, prefix="name the ",
                                             suffix=" brightest stars")
        self.simbad_check = QtWidgets.QCheckBox("SIMBAD names", checked=True)
        self.save_check = QtWidgets.QCheckBox("Save as the movie's plate solution")
        self.save_check.setToolTip("<movie>.wcs.fit / .wcs.json / .stars.json, as pystarlight-view "
                                   "writes them (it then uses this solution)")
        self.stack_button = QtWidgets.QPushButton("Stack && solve  (s)")
        self.stack_button.setMinimumHeight(32)
        self.stack_button.clicked.connect(self.on_stack_button)
        self.show_check = QtWidgets.QCheckBox("Show stack")
        self.show_check.toggled.connect(self.on_show_stack)
        self.back_button = QtWidgets.QPushButton("▶ Back to the frames  (c)")
        self.back_button.clicked.connect(self.show_frames)
        self.back_button.setVisible(False)
        self.stack_info = QtWidgets.QLabel(wordWrap=True)
        self.stack_info.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
        self.stack_info.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        g.addWidget(self.from_spin, 0, 0)
        g.addWidget(from_b, 0, 1)
        g.addWidget(self.to_spin, 1, 0)
        g.addWidget(to_b, 1, 1)
        g.addWidget(self.align_check, 2, 0, 1, 2)
        g.addWidget(QtWidgets.QLabel("Focal length"), 3, 0)
        g.addWidget(self.focal_spin, 3, 1)
        g.addWidget(QtWidgets.QLabel("Pixel"), 4, 0)
        g.addWidget(self.pixel_spin, 4, 1)
        g.addWidget(self.scale_label, 5, 0, 1, 2)
        g.addWidget(self.stars_spin, 6, 0, 1, 2)
        g.addWidget(self.simbad_check, 7, 0)
        g.addWidget(self.save_check, 8, 0, 1, 2)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addWidget(self.stack_button)
        buttons.addWidget(self.show_check)
        g.addLayout(buttons, 9, 0, 1, 2)
        g.addWidget(self.back_button, 10, 0, 1, 2)
        g.addWidget(self.stack_info, 11, 0, 1, 2)
        return box

    def make_clock_box(self):
        """The LED test clock (camera-test-clock/): its time on each frame against the stamp.

        Returns:
            CollapsibleBox: the panel.
        """
        box = CollapsibleBox("Test clock", False)
        g = box.grid
        self.clock_check = QtWidgets.QCheckBox("Decode the LED test clock  (t)")
        self.clock_check.setToolTip("find the clock's two LED strips in the frames, then read the "
                                    "clock on each frame shown and compare it with the stamp")
        self.clock_check.toggled.connect(self.on_clock_check)
        find_b = QtWidgets.QPushButton("Find LEDs")
        find_b.setToolTip("find the strips again (after the clock moved)")
        find_b.clicked.connect(lambda: self.start_clock_job("locate"))
        self.clock_all_b = QtWidgets.QPushButton("All frames")
        self.clock_all_b.setToolTip("read every frame: clock - stamp, drift, scatter, exposure")
        self.clock_all_b.clicked.connect(lambda: self.start_clock_job("all"))
        row = QtWidgets.QHBoxLayout()
        row.addWidget(find_b)
        row.addWidget(self.clock_all_b)
        g.addWidget(self.clock_check, 0, 0, 1, 2)
        g.addLayout(row, 1, 0, 1, 2)
        self.C = label_grid(g, [("leds", "LEDs"), ("clock", "Clock"), ("start", "Exp. start"),
                                ("end", "Exp. end"), ("center", "Exp. center"), ("length", "Exposure"),
                                ("offset", "Clock - stamp"), ("gps", "Clock GPS"), ("note", "Note")],
                            start=2)
        self.clock_text = QtWidgets.QLabel(wordWrap=True)
        self.clock_text.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
        self.clock_text.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        g.addWidget(self.clock_text, 11, 0, 1, 2)
        return box

    def make_file_box(self):
        """Build the File panel: file, image, timing summary and the recording's header.

        Returns:
            CollapsibleBox: the panel.
        """
        box = CollapsibleBox("File", True)
        g = box.grid
        self.D = label_grid(g, [("file", "File"), ("image", "Image"), ("frames", "Frames"),
                                ("timing", "Timing"), ("problems", "Problems")])
        self.meta_text = QtWidgets.QPlainTextEdit(readOnly=True)
        self.meta_text.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
        self.meta_text.setMinimumHeight(180)
        g.addWidget(QtWidgets.QLabel("Header"), 5, 0, 1, 2)
        g.addWidget(self.meta_text, 6, 0, 1, 2)
        return box

    # ---- opening ----
    def open_dialog(self):
        """The Open… button: pick a recording (a FITS frame stands for its folder).

        Starts in the last folder used.

        Returns:
            bool: True when one was opened, False on Cancel.
        """
        start = (os.path.dirname(self.path) if self.path else
                 self.settings.value("last_dir", "", type=str) or os.path.expanduser("~/data"))
        p, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Open recording", start,
            "Recordings (" + " ".join(f"*{e}" for e in RECORDINGS) + ");;All files (*)")
        if not p:
            return False
        if p.lower().endswith(FITS_EXT):
            p = os.path.dirname(p)              # a FITS folder: one frame per file
        self.open(p)
        return True

    # ---- drag and drop from a file manager ----
    def dragEnterEvent(self, e):
        """Something is dragged onto the window: accept it when it holds a recording.

        Args:
            e (QtGui.QDragEnterEvent): the drag event.
        """
        if dropped_path(e.mimeData()) is not None:
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        """The drag moves over the window: accept as on entering.

        Args:
            e (QtGui.QDragMoveEvent): the drag event.
        """
        self.dragEnterEvent(e)

    def dropEvent(self, e):
        """A recording was dropped: open it; if it does not open, say so and keep the old one.

        Args:
            e (QtGui.QDropEvent): the drop event.
        """
        path = dropped_path(e.mimeData())
        if path is None:
            e.ignore()
            return
        e.acceptProposedAction()
        try:
            self.open(path)
        except Exception as ex:                 # not a recording after all: say so, keep the old one
            self.statusBar().showMessage(f"cannot open {os.path.basename(path)}: {ex}", 10000)

    def open(self, path):
        """Open a recording and show its first frame; the time stamps are read in a thread.

        A file that does not open raises and changes nothing.

        Args:
            path (str | os.PathLike): RAVF, SER, ADV / AAV, AVI / MOV file or a folder of FITS frames.
        """
        from ..movie import open_movie
        new = open_movie(str(path))             # first: a file that does not open changes nothing
        self.stop_play()
        if self.mv is not None:
            self.mv.close()
        self.path = str(path)
        self.mv = new
        self.settings.setValue("last_dir", os.path.dirname(os.path.abspath(self.path)))   # the next dialog
        n = len(self.mv)
        self.setWindowTitle(f"PyStarLight player {PLAYER_VERSION} - {os.path.basename(self.path)}")
        self.times, self.info, self.flags, self.report = np.zeros(0), [], {}, None
        self.plot.dt = None
        self.plot.update()
        for w in (self.slider, self.frame_spin, self.from_spin, self.to_spin):
            w.blockSignals(True)
            w.setRange(0, max(0, n - 1))
            w.blockSignals(False)
        self.from_spin.setValue(0)
        self.to_spin.setValue(min(n - 1, 15))
        self.solution = None
        self.show_check.setChecked(False)
        self.clock_gen += 1
        self.clock_layout = self.clock_levels = self.clock_reading = None
        self.clock_note = ""
        self.clock_text.setText("")
        if self.clock_check.isChecked():
            self.start_clock_job("locate")
        self.fill_file_info()
        self.preset_optics()
        self.timing_note = "reading time stamps..."
        threading.Thread(target=self._load_timing, args=(self.path,), daemon=True).start()
        self.index = -1
        self.goto(0)
        lv = self.levels
        if lv.auto:
            lv.auto_levels()
        else:
            lv.set_levels(lv.lo, lv.hi, manual=True, reset_range=True)

    def _load_timing(self, path):
        def progress(done, total):
            self.timing_note = f"reading time stamps... {done}/{total}"
        try:
            times, info = load_timing(path, progress)
            if path == self.path:
                self.times, self.info = times, info
                self.timing_note = ""
        except Exception as e:
            self.timing_note = f"time stamps not read: {e}"
        self.timing_ready.emit()

    def on_timing_ready(self):
        """The time stamps were read: find the problems, fill plots and panels, look for an analysis."""
        if len(self.times):
            self.flags, self.report = problems(self.times, self.info)
            step = self.report.step if self.report else float("nan")
            self.plot.set_data(self.times, self.flags, step)
            if np.isfinite(step) and step > 0:
                self.fps_spin.setValue(min(100.0, max(0.5, round(1 / step, 1))))
        # an analysis of this recording (pystarlight analyze): its target light curve as a track,
        # and the target's position for the crosshair
        self.plot.set_curve(load_analysis(self.path, self.times if len(self.times) else None))
        self.target_check.setVisible(bool(self.plot.curve and self.plot.curve.get("xy")))
        self.redraw()
        self.fill_file_info()
        self.show_frame_info()

    def fill_file_info(self):
        """Fill the File panel from the recording and what is known of its timing."""
        mv, D = self.mv, self.D
        meta = dict(getattr(mv, "metadata", {}) or {})
        h, w = mv.shape
        D["file"].setText(self.path)
        size = os.path.getsize(self.path) / 1e6 if os.path.isfile(self.path) else 0
        D["image"].setText(f"{w} x {h}, {self.depth()} bit, {size:.0f} MB"
                           + ("  (unfinished: recovered)" if getattr(mv, "recovered", False) else ""))
        t = self.times[np.isfinite(self.times)] if len(self.times) else self.times
        dur = f", {t[-1] - t[0]:.2f} s" if len(t) > 1 else ""
        D["frames"].setText(f"{len(mv)}{dur}")
        rep = self.report
        if rep is not None and np.isfinite(rep.step):
            D["timing"].setText(f"step {rep.step * 1000:.3f} ms ({1 / rep.step:.3f} fps)"
                                if rep.step > 0 else "no steps")
        else:
            D["timing"].setText(self.timing_note or "-")
        drops = sum(1 for v in self.flags.values() if "dropped" in v or "missing" in v)
        D["problems"].setText("none" if rep is not None and not self.flags else
                              f"{len(self.flags)} frames ({drops} with dropped frames)"
                              if self.flags else "-")
        D["problems"].setStyleSheet("color: #d32f2f;" if self.flags else "")
        self.meta_text.setPlainText("\n".join(f"{k}: {v}" for k, v in meta.items()))

    def depth(self):
        """Bit depth of the recording, from its header.

        Returns:
            int: bits per pixel, 16 when the header does not say.
        """
        meta = getattr(self.mv, "metadata", {}) or {}
        for k in ("IMAGE-BIT-DEPTH", "PixelDepthPerPlane", "BITPIX"):
            if meta.get(k):
                return abs(int(meta[k]))
        return 16

    def preset_optics(self):
        """Focal length and pixel size: command line, else the recording's own (effective focal
        length, the sensor of its camera model), else the config's [fallback_equipment] (a video
        without its optics; the status line warns)."""
        meta = getattr(self.mv, "metadata", {}) or {}
        upper = {str(k).upper(): v for k, v in meta.items()}
        pix = self.pixel_arg or pixel_um(" ".join(str(meta.get(k, "")) for k in
                                                  ("INSTRUMENT", "INSTRUMENT-SENSOR", "Instrument")))
        focal = self.focal_arg
        for key, scale in (("FOCAL-LENGTH-MM", 1), ("FOCAL-LENGTH-CM", 10)):
            try:
                focal = focal or float(upper.get(key) or 0) * scale
            except (TypeError, ValueError):
                pass
        if not focal or not pix:
            try:
                from ..config import load
                fe = load().get("fallback_equipment") or {}
            except Exception:
                fe = {}
            if not focal and float(fe.get("focal_length_mm") or 0):
                focal = float(fe["focal_length_mm"])
                print("WARNING: the recording carries no focal length: [fallback_equipment]'s")
            if not pix and float(fe.get("pixel_um") or 0):
                pix = float(fe["pixel_um"]) * int(fe.get("binning") or 1)
                print("WARNING: the recording's sensor is not known: [fallback_equipment]'s pixel size")
        self.focal_spin.setValue(focal or 0.0)
        self.pixel_spin.setValue(pix or 0.0)
        self.show_scale()

    def show_scale(self):
        """Focal length or pixel size changed: show the plate scale they give, the solver's hint."""
        f, p = self.focal_spin.value(), self.pixel_spin.value()
        self.scale_label.setText(f"plate scale {206.265 * p / f:.2f}\"/px" if f and p
                                 else "no plate-scale hint (blind solve)")

    # ---- navigation ----
    def goto(self, i):
        """Show a frame.

        Args:
            i (int): its index (kept within the recording).
        """
        if self.mv is None:
            return
        i = int(min(max(i, 0), len(self.mv) - 1))
        if i == self.index:
            return
        self.index = i
        for w in (self.slider, self.frame_spin):
            w.blockSignals(True)
            w.setValue(i)
            w.blockSignals(False)
        self.plot.set_current(i)
        self.img = self.mv.read(i).image
        self.show_frame_info()
        if not self.show_check.isChecked():
            if not self.levels.new_image():
                self.redraw()

    def step(self, k, wrap=True):
        """Go some frames on or back.

        Args:
            k (int): number of frames, negative: back.
            wrap (bool): False (playing): at the end stop the playback instead of staying at the last
                frame.
        """
        if self.mv is None:
            return
        if not wrap and self.index + k >= len(self.mv):
            self.stop_play()
            return
        self.goto(self.index + k)

    def toggle_play(self):
        """The Play / Pause button and the Space key."""
        if self.play_timer.isActive():
            self.stop_play()
        else:
            self.show_check.setChecked(False)
            self.play_timer.start(int(1000 / self.fps_spin.value()))
            self.play_button.setText("⏸ Pause")

    def stop_play(self):
        """Stop playing."""
        self.play_timer.stop()
        self.play_button.setText("▶ Play")

    def next_problem(self, direction):
        """The problem buttons (keys n, b): go to the next or previous frame with a timing problem.

        Args:
            direction (int): 1 next, -1 previous.
        """
        rows = list(self.flags)
        if direction > 0:
            nxt = next((r for r in rows if r > self.index), None)
        else:
            nxt = next((r for r in reversed(rows) if r < self.index), None)
        if nxt is not None:
            self.goto(nxt)

    def show_frame_info(self):
        """Fill the Frame panel (and the test clock's) for the frame shown."""
        i, F = self.index, self.F
        n = len(self.mv) if self.mv else 0
        F["frame"].setText(f"{i} / {n - 1}")
        t = self.times[i] if i < len(self.times) else np.nan
        if not len(self.times):
            fr = self.mv.read(i) if self.mv else None
            F["utc"].setText(f"{fr.date or ''} {fr.time or '-'}" if fr else "-")
        else:
            F["utc"].setText(utc_text(t))
        if 0 < i < len(self.times) and np.isfinite(t) and np.isfinite(self.times[i - 1]):
            dt = (t - self.times[i - 1]) * 1000
            step = self.report.step * 1000 if self.report and np.isfinite(self.report.step) else None
            F["step"].setText(f"{dt:.3f} ms" + (f"  ({dt - step:+.3f} vs {step:.3f})" if step else ""))
        else:
            F["step"].setText("-")
        F["problem"].setText(self.flags.get(i, ""))
        d = self.info[i] if i < len(self.info) else {}
        if "sequence" in d:
            F["status"].setText(f"seq {d['sequence']}, exposure {d['exposure_ms']:.3f} ms, "
                                f"{d['satellites']} sats, {FIX_NAMES.get(d['fix'], d['fix'])}, "
                                f"leap s {'certain' if d['almanac'] == 0 else 'uncertain'}")
        elif d:
            F["status"].setText(", ".join(f"{k}: {v}" for k, v in list(d.items())[:12]))
        else:
            F["status"].setText("-")
        self.show_clock()

    # ---- LED test clock ----
    def clock_exposure(self, i=None):
        """Exposure of a frame: the RAVF frame header's, else the recording's.

        Args:
            i (int | None): the frame's index; None: the recording's.

        Returns:
            float | None: exposure, s; None when not known.
        """
        d = self.info[i] if i is not None and i < len(self.info) else {}
        if d.get("exposure_ms"):
            return d["exposure_ms"] * 1e-3
        meta = getattr(self.mv, "metadata", {}) or {}
        try:
            return float(meta.get("INSTRUMENT-SHUTTER") or 0) * 1e-9 or None
        except (TypeError, ValueError):
            return None

    def clock_stamp(self, i, frame=None):
        """Frame i's time stamp as seconds of the day (as recorded: RAVF start of exposure).

        Args:
            i (int): the frame's index.
            frame (pystarlight.movie.Frame | None): the frame as read, for its own stamp while the
                file's are not read yet.

        Returns:
            float | None: seconds of the day, None without a time stamp.
        """
        t = self.times[i] if i < len(self.times) else np.nan
        if not np.isfinite(t) and frame is not None and frame.time:
            t = frame_time_s(frame.date, frame.time)
        return float(t % 86400.0) if np.isfinite(t) else None

    def on_clock_check(self, on):
        """The check box Decode the LED test clock (key t): on finds the LEDs if not done yet.

        Args:
            on (bool): the box is ticked.
        """
        if on and self.clock_layout is None and self.mv is not None:
            self.start_clock_job("locate")
        self.show_clock()
        self.redraw()

    def start_clock_job(self, job):
        """The Find LEDs and All frames buttons: start the work in a thread (one at a time).

        Args:
            job (str): 'locate' finds the strips and the LEDs' levels, 'all' reads every frame (after
                finding the strips if needed).
        """
        if self.mv is None or self.clock_thread is not None:
            return
        if not self.clock_check.isChecked():
            self.clock_check.setChecked(True)          # starts "locate" itself when needed
            if job == "locate":
                return
        if job == "all" and self.clock_layout is None:
            job = "locate+all"
        self.clock_thread = threading.Thread(target=self._clock_job, daemon=True,
                                             args=(job, self.path, self.clock_gen))
        self.clock_thread.start()

    def _clock_job(self, job, path, gen):
        from ..movie import open_movie
        try:
            with open_movie(path) as mv:
                n = len(mv)
                if "locate" in job:
                    self.clock_note = "finding the LEDs..."
                    ks = np.unique(np.linspace(0, n - 1, min(n, 40)).astype(int))
                    frames = [mv.read(int(k)) for k in ks]
                    stamps = [self.clock_stamp(int(k), f) for k, f in zip(ks, frames)]
                    lay = testclock.locate([f.image for f in frames],
                                           None if None in stamps else np.array(stamps),
                                           self.clock_exposure(int(ks[0])))
                    # each LED's levels from more frames (a Gray bit may be lit in few)
                    ks = np.unique(np.linspace(0, n - 1, min(n, 400)).astype(int))
                    fl = []
                    for c, k in enumerate(ks):
                        if gen != self.clock_gen:
                            return
                        fl.append(lay.flux(mv.read(int(k)).image))
                        self.clock_note = f"LED levels {c + 1}/{len(ks)}"
                    if gen != self.clock_gen:
                        return
                    self.clock_layout, self.clock_levels = lay, testclock.levels(fl)
                    self.clock_note = ""
                if "all" in job and self.clock_layout is not None:
                    lay, fl, st = self.clock_layout, [], []
                    for k in range(n):
                        if gen != self.clock_gen:
                            return
                        fr = mv.read(k)
                        fl.append(lay.flux(fr.image))
                        st.append(self.clock_stamp(k, fr))
                        if k % 20 == 0:
                            self.clock_note = f"reading frames {k}/{n}"
                    if None in st:
                        self.clock_note = "frames without time stamps: no comparison"
                    else:
                        exp = self.clock_exposure()
                        sm = testclock.summarize(np.array(fl), np.array(st), exp)
                        self.clock_note = "All frames:\n" + testclock.summary_text(sm, exp)
        except Exception as e:
            if gen == self.clock_gen:
                self.clock_note = f"test clock: {e}"
        finally:
            self.clock_thread = None
            self.clock_ready.emit()

    def on_clock_ready(self):
        """The test clock's thread is done: show its result."""
        self.show_clock()
        self.redraw()

    def show_clock(self):
        """Read the clock on the frame shown into the panel (and the LED marks)."""
        C = getattr(self, "C", None)
        if C is None:
            return
        self.clock_reading = None
        lay, lv = self.clock_layout, self.clock_levels
        if not self.clock_check.isChecked() or lay is None or self.img is None:
            for k in C:
                C[k].setText("-")
            if lay is not None:
                C["leds"].setText(lay.note)
            return
        i = self.index
        stamp = self.clock_stamp(i, None)
        r = self.clock_reading = testclock.decode(lay.flux(self.img), lv, stamp, self.clock_exposure(i))
        C["leds"].setText(lay.note + (f"; levels from {lv.cal} calibration frames" if lv.cal else ""))
        if r.valid:
            C["clock"].setText(testclock.hms(r.tod) + ("  (0.1 ms step)" if not r.edges or
                                                        r.edges[0][0] < 5 else ""))
            exp = self.clock_exposure(i)
            length = r.length if r.length is not None else exp
            if r.start is not None:
                j, sh, rising = r.edge
                how = (f"LED {j} {'on' if rising else 'off'}, lit {100 * sh:.0f} %" if len(r.edges) < 2 else
                       f"{len(r.edges)} LEDs")
                C["start"].setText(f"{testclock.hms(r.start, 6)}  ({how})")
                if length:
                    C["end"].setText(testclock.hms(r.start + length, 6))
                    C["center"].setText(testclock.hms(r.start + length / 2, 6))
                else:
                    C["end"].setText("-")
                    C["center"].setText("-")
            else:
                C["start"].setText("within the 0.1 ms step" + ("" if r.edge is None else
                                                                 " (exposure unknown)"))
                C["end"].setText("-")
                C["center"].setText("-")
            ltxt = "" if not length else \
                f"{length * 1e6:.2f} µs" if length < 1e-3 else f"{length * 1e3:.3f} ms"
            C["length"].setText("-" if not length else
                                f"{ltxt}  (this frame, {len(r.edges)} LEDs)"
                                if r.length is not None else f"{ltxt}  (recorded)")
            if r.offset is None:
                C["offset"].setText("-")
            elif r.start is not None:
                mid = "" if not length or not exp else \
                    f", center {(r.offset + (length - exp) / 2) * 1e3:+.4f} ms"
                C["offset"].setText(f"start {r.offset * 1e3:+.4f} ms{mid}")
            else:
                C["offset"].setText(f"{r.offset * 1e3:+.1f} .. {(r.offset + testclock.STEP_S) * 1e3:+.1f} ms")
        else:
            C["clock"].setText(r.why)
            for key in ("start", "end", "center", "length", "offset"):
                C[key].setText("-")
        C["gps"].setText(r.lock)
        C["note"].setText("; ".join(r.notes) or "-")

    def clock_circles(self):
        """Marks of the test clock's LEDs on the frame shown: green on, yellow partly lit, grey off.

        LED 0 and 21 of each strip are labelled (S slow, F fast).

        Returns:
            list[tuple]: (x, y, radius, text, QColor), px; [] when the clock is not read.
        """
        r, lay = self.clock_reading, self.clock_layout
        if r is None or lay is None or not self.clock_check.isChecked():
            return []
        colours = {"on": QtGui.QColor("#00e676"), "part": QtGui.QColor("#ffd600"),
                   "off": QtGui.QColor("#78909c")}
        part = {(s, j): sh for s, j, sh in r.partial}
        out = []
        for s, name in ((testclock.SLOW, "S"), (testclock.FAST, "F")):
            for j in range(testclock.N):
                x, y = lay.xy[s, j]
                if (s, j) in part:
                    c, text = colours["part"], f"{100 * part[(s, j)]:.0f}%"
                else:
                    c, text = colours["on" if r.on[s, j] else "off"], ""
                if j in (0, testclock.N - 1) and not text:
                    text = f"{name}{j}"
                out.append((float(x), float(y), 0.8 * lay.radius, text, c))
        return out

    # ---- display ----
    def shown_image(self):
        """The image to show: the stack while Show stack is ticked and there is one, else the frame.

        Returns:
            numpy.ndarray | None: raw values, None without a recording.
        """
        return self.stack_view if self.show_check.isChecked() and self.stack_view is not None \
            else self.img

    def target_marker(self):
        """The analysis' target on the frame shown, for ImageView.markers.

        Returns:
            list[tuple]: one (x, y, radius, label, QColor), px; [] when there is none, it is switched
                off, or the stack is shown (its frames are aligned).
        """
        c = self.plot.curve
        check = getattr(self, "target_check", None)          # not built yet: nothing to mark
        if (not c or not c.get("xy") or check is None or not check.isChecked()
                or self.shown_image() is not self.img):
            return []
        frames = c["frames"]
        k = int(np.searchsorted(frames, self.index))
        if k >= len(frames) or frames[k] != self.index:
            return []                                   # a frame the analysis did not cover
        x, y = c["xy"][0][k], c["xy"][1][k]
        if not (np.isfinite(x) and np.isfinite(y)):
            return []
        return [(float(x), float(y), 6.0, c["label"], QtGui.QColor("#ff3d7f"))]

    def redraw(self, *_):
        """Draw the image shown with the present levels, gamma and marks.

        Args:
            *_ (object): a signal's value, unused.
        """
        img = self.shown_image()
        if img is None:
            return
        self.view.markers = self.target_marker()
        if img is self.img:                     # frames (the stack's star marks are its own)
            self.view.circles = self.clock_circles()
        lv = self.levels
        lo, hi = lv.lo, max(lv.hi, lv.lo + 1e-6)
        disp = np.clip((np.asarray(img, np.float32) - lo) * (DISPLAY_STEPS / (hi - lo)),
                       0, DISPLAY_STEPS).astype(np.uint16)
        g = lv.gamma
        lut = np.round(255.0 * (np.arange(DISPLAY_STEPS + 1, dtype=np.float32) / DISPLAY_STEPS)
                       ** (1 / g))
        self.view.render(disp, lut.astype(np.uint8))

    # ---- stack & solve ----
    def on_stack_button(self):
        """The Stack & solve button (key s): stack and plate-solve the frame range; Cancel while it runs."""
        if self.stack_thread is not None:
            self.cancel.set()
            if self.stacker is not None:
                self.stacker.cancel()
            return
        a, b = sorted((self.from_spin.value(), self.to_spin.value()))
        self.stop_play()
        self.solution = None
        self.view.circles = []
        self.cancel = threading.Event()
        self.job_log = f"stacking frames {a}-{b}..."
        self.stack_thread = threading.Thread(target=self._stack_and_solve, args=(a, b), daemon=True)
        self.stack_thread.start()
        self.show_check.setChecked(True)

    def stack_meta(self):
        """Header values for the stack's FITS file, from the recording and the panel.

        Returns:
            dict: instrument, depth (bit), pixel_um, focal_mm (None: unknown) and, when the recording
                has them, latitude, longitude (deg) and altitude (m).
        """
        meta = getattr(self.mv, "metadata", {}) or {}
        out = {"instrument": str(meta.get("INSTRUMENT") or meta.get("Instrument") or ""),
               "depth": self.depth(), "pixel_um": self.pixel_spin.value() or None,
               "focal_mm": self.focal_spin.value() or None}
        try:
            lat, lon = float(meta.get("LATITUDE", 0)), float(meta.get("LONGITUDE", 0))
            alt = float(meta.get("ALTITUDE", 0))
            if (lat, lon) != (0.0, 0.0) and math.isfinite(lat) and math.isfinite(lon):  # NaN: no GPS fix
                out.update(latitude=lat, longitude=lon, altitude=alt if math.isfinite(alt) else 0.0)
        except (TypeError, ValueError):
            pass
        return out

    def _stack_and_solve(self, a, b):
        from ..movie import open_movie
        from ..wcs.solve_stack import solve_fits
        stem = Path(self.path).stem
        try:
            st = self.stacker = LiveStacker(lambda img: img, os.path.dirname(self.path) or ".",
                                            f"{stem}_f{a}-{b}", self.stack_meta)
            st.begin(b - a + 1, self.align_check.isChecked())
            with open_movie(self.path) as mv:
                for i in range(a, b + 1):
                    while not st.wants() and st.state == "stacking":
                        time.sleep(0.005)
                    if st.state != "stacking" or self.cancel.is_set():
                        break
                    fr = mv.read(i)
                    t = self.times[i] if i < len(self.times) else np.nan
                    d = self.info[i] if i < len(self.info) else {}
                    st.put(fr.image, int(t * 1e9) if np.isfinite(t) and t > 86400 * 2 else None,
                           {"exposure_ns": d.get("exposure_ms", 0) * 1e6})
            while st.state == "stacking" and not self.cancel.is_set():
                time.sleep(0.02)
            st.close()
            if st.state != "done":
                self.job_log = st.error or "stack cancelled"
                return
            self.job_log = f"stacked {st.count} frames: {os.path.basename(st.path)}; plate solving..."

            def log(msg):
                self.job_log = msg

            sol = solve_fits(st.path, self.stars_spin.value(), use_simbad=self.simbad_check.isChecked(),
                             log=log, cancel=self.cancel)
            sol["frames"] = [a, b]
            self.solution = sol
            self.job_log = ""
            if self.save_check.isChecked():
                self.job_log = self.save_solution(sol, a, st.count)
        except Exception as e:
            self.job_log = f"failed: {e}"
        finally:
            self.stack_thread = None

    def save_solution(self, sol, start, count):
        """Save the stack's solution as the movie's (as pystarlight-view caches it).

        The stack is aligned to its first frame, so the WCS belongs to frame `start`. Writes
        <movie>.wcs.fit, .wcs.json and .stars.json.

        Args:
            sol (dict): the plate solution (wcs.solve_stack.solve_fits).
            start (int): first frame of the stack.
            count (int): number of frames in it.

        Returns:
            str: a line for the panel, what was saved.
        """
        from ..wcs.identify import FieldStar, save_stars
        from ..wcs.solve import solution_path
        dest = solution_path(self.path)
        shutil.copyfile(sol["wcs"], dest)
        with open(dest.with_suffix(".json"), "w") as f:
            json.dump({"job_id": sol.get("job_id"), "stack_start": start, "stack_frames": count,
                       "orientation": {"scale_arcsec": sol["scale_arcsec"],
                                       "north_deg": sol["north_deg"], "mirrored": sol["mirrored"],
                                       "center_ra": sol["center"]["ra"],
                                       "center_dec": sol["center"]["dec"]}}, f, indent=1)
        stars_path = dest.with_name(dest.name.replace(".wcs.fit", ".stars.json"))
        keys = FieldStar.__dataclass_fields__
        save_stars(str(stars_path), [FieldStar(**{k: v for k, v in s.items() if k in keys})
                                     for s in sol.get("stars", [])])
        return f"saved as the movie's plate solution: {dest.name}"

    def on_show_stack(self, on):
        """The Show stack check box: the stack with its stars, or back to the frames.

        Args:
            on (bool): the box is ticked.
        """
        self.back_button.setVisible(on)
        self.stack_seen = -1
        if on:
            self.stop_play()
            self.show_marks()
        else:
            self.view.circles = []
            self.view.banner = ""
        if self.levels.auto:
            self.levels.auto_levels()
        else:
            self.redraw()

    def show_frames(self):
        """The Back to the frames button (keys c, Esc): hide the stack."""
        self.show_check.setChecked(False)

    def show_marks(self):
        """Mark the solved stars on the stack shown."""
        sol = self.solution
        if sol and self.show_check.isChecked():
            color = QtGui.QColor("#00e676")
            self.view.circles = [(s["x"], s["y"], max(4.0, 2 * (s.get("fwhm") or 2)),
                                  f"{i} {s.get('name') or ''}".strip(), color)
                                 for i, s in enumerate(sol.get("stars", []), 1)]
            self.view.update()

    def on_ui_timer(self):
        """Timer (every 250 ms): show the stack as it grows, the jobs' progress, notes and status line."""
        st = self.stacker
        running = self.stack_thread is not None
        self.stack_button.setText("Cancel  (s)" if running else "Stack && solve  (s)")
        if self.show_check.isChecked() and st is not None and st.version != self.stack_seen:
            self.stack_seen = st.version
            mean = st.preview()
            self.stack_view = mean
            if self.levels.auto:
                self.levels.set_levels(*zscale(mean), manual=False, reset_range=st.version <= 1)
            else:
                self.redraw()
        text = self.job_log
        if running and st is not None and st.state == "stacking":
            text = f"stacking {st.count}/{st.target}" + (
                f", drift {st.shift[0]:+.1f}, {st.shift[1]:+.1f} px" if st.align and st.count > 1 else "")
        sol = self.solution
        if sol is not None:
            from ..wcs.solve_stack import describe
            text = (text + "\n" if text else "") + f"frames {sol['frames'][0]}-{sol['frames'][1]}\n" \
                + describe(sol)
            if self.show_check.isChecked() and not self.view.circles:
                self.show_marks()
        if text != self.stack_info.text():
            self.stack_info.setText(text)
        banner = ""
        if self.show_check.isChecked():
            banner = (f"STACK {st.count}/{st.target}" if running and st and st.state == "stacking"
                      else f"STACK frames {self.from_spin.value()}-{self.to_spin.value()}"
                      + (" - solved" if sol else ""))
            banner += "   ·   c: back to the frames"
        if banner != self.view.banner:
            self.view.banner = banner
            self.view.update()
        if self.timing_note:
            self.D["timing"].setText(self.timing_note)
        if self.clock_note != self.clock_text.text():
            self.clock_text.setText(self.clock_note)
        self.clock_all_b.setEnabled(self.clock_thread is None)
        self.status.setText(os.path.basename(self.path or "") + self.cursor_text())

    def cursor_text(self):
        """Pixel under the mouse and its value in the frame, for the status line.

        Returns:
            str: '   (x, y) = value', '' outside the image.
        """
        p, img = self.view.cursor_img, self.img
        if p is None or img is None:
            return ""
        ix, iy = int(p[0]), int(p[1])
        if not (0 <= ix < img.shape[1] and 0 <= iy < img.shape[0]):
            return ""
        return f"   ({ix}, {iy}) = {img[iy, ix]}"

    def closeEvent(self, event):
        """The window is closed: stop playing and stacking, close the recording.

        Args:
            event (QtGui.QCloseEvent): the close event.
        """
        self.stop_play()
        if self.cancel is not None:
            self.cancel.set()
        if self.mv is not None:
            self.mv.close()
        event.accept()


def main(argv=None):
    """pystarlight player [FILE]: run the player window.

    Without a file it asks for one.

    Args:
        argv (list[str] | None): arguments; None: sys.argv.

    Returns:
        int: exit status.
    """
    ap = argparse.ArgumentParser(prog="pystarlight player",
                                 description="PyStarLight player: frames, GPS / time stamps, "
                                             "stack & plate solve")
    ap.add_argument("file", nargs="?", help="recording (.ravf .ser .adv .aav .avi) or FITS folder "
                                         "(default: a file dialog)")
    ap.add_argument("--version", action="version", version=f"PyStarLight player {PLAYER_VERSION}")
    ap.add_argument("--focal-mm", type=float, default=None, help="focal length for the scale hint")
    ap.add_argument("--pixel-um", type=float, default=None, help="pixel pitch for the scale hint")
    args = ap.parse_args(argv)
    fix_cv2_qt_env()
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    win = PlayerWindow(args.file, args.focal_mm, args.pixel_um)
    win.show()
    if not args.file:                   # no file given: ask for one (Cancel leaves the window empty)
        QtCore.QTimer.singleShot(0, win.open_dialog)
    return exec_app(app)


if __name__ == "__main__":
    main()
