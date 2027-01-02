"""Publication-quality figures with matplotlib.

    from pystarlight import plot
    with plot.style():
        fig = plot.summary(lc, image, apertures, target='target', references=['ref1', 'ref2'])
        plot.save(fig, 'occultation')            # writes occultation.pdf and occultation.png

Needs matplotlib (pip install "starlight-photometry[plot]").
"""

from __future__ import annotations

import contextlib
import textwrap
import warnings
from datetime import datetime, timedelta
from typing import Optional, Sequence

import matplotlib as mpl
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import Rectangle

from . import normalize as nz
from .timestamps import parse_times, unwrap_midnight

APERTURE_COLORS = {'red': '#d62728', 'green': '#2ca02c', 'yellow': '#e6b800', 'white': '#7f7f7f',
                   'cyan': '#17becf'}
ROLE_COLORS = {'target': 'red', 'reference': 'yellow', 'check': 'green', 'sky': 'cyan'}


STAR_COLORS = ('#1f4e9e', '#c4560c', '#2e7d32')     # star 1, 2, 3 labels (doublestar)
TARGET_COLOR = APERTURE_COLORS['red']
# references etc. in plots: matplotlib's cycle without its red (red is the target's)
OTHER_COLORS = [c for c in plt.rcParams['axes.prop_cycle'].by_key()['color'] if c != '#d62728']


def aperture_color(ap) -> str:
    """Display colour of an aperture: by role when set (global mode), else PyMovie's colour.

    Args:
        ap (Aperture): the aperture.

    Returns:
        str: a matplotlib colour.
    """
    name = ROLE_COLORS.get(getattr(ap, 'role', ''), ap.color)
    return APERTURE_COLORS.get(name, name)

PUBLICATION_RC = {
    'figure.dpi': 110,
    'savefig.dpi': 300,
    'savefig.bbox': 'tight',
    'font.size': 9,
    'axes.labelsize': 9,
    'axes.titlesize': 9,
    'legend.fontsize': 8,
    'xtick.labelsize': 8,
    'ytick.labelsize': 8,
    'xtick.direction': 'in',
    'ytick.direction': 'in',
    'xtick.top': True,
    'ytick.right': True,
    'xtick.minor.visible': True,
    'ytick.minor.visible': True,
    'axes.linewidth': 0.8,
    'lines.linewidth': 0.9,
    'lines.markersize': 2.5,
    'legend.frameon': False,
    'pdf.fonttype': 42,      # embed TrueType fonts (journals ask for this)
    'ps.fonttype': 42,
}


@contextlib.contextmanager
def style(**overrides):
    """Matplotlib settings for journal figures (single column is about 3.4 in wide), as a context.

    Args:
        **overrides: rcParams that replace PUBLICATION_RC's.

    Yields:
        None: the settings apply inside the with block.
    """
    with mpl.rc_context({**PUBLICATION_RC, **overrides}):
        yield


def save(fig, stem: str, formats: Sequence[str] = ('pdf', 'png')):
    """Save a figure in several formats.

    Args:
        fig (matplotlib.figure.Figure): the figure.
        stem (str): path without extension.
        formats (Sequence[str]): extensions, e.g. ('pdf', 'png').
    """
    for ext in formats:
        fig.savefig(f'{stem}.{ext}')


# --------------------------------------------------------------------------- helpers

def zscale(image: np.ndarray) -> tuple[float, float]:
    """IRAF zscale display limits: shows faint stars without burning out the sky.

    Args:
        image (numpy.ndarray): the image.

    Returns:
        tuple[float, float]: (low, high).
    """
    from astropy.visualization import ZScaleInterval
    return ZScaleInterval().get_limits(image)


TEXT_COLUMNS = 96           # summary(): characters per line of the step fit's text (8 pt, 7 in wide)
EDGE_MARGIN = 0.02          # field(): share of the width / height left out at each edge (at least 4 px)
OSD_BAND = 0.2              # field(): an OSD is looked for in this share of the height at the top and bottom


def osd_rows(image: np.ndarray) -> tuple[int, int]:
    """Rows of the star field without an on-screen display at the top or bottom edge.

    DVTI / IOTA-VTI time stamps: a dark or bright bar, or rows of bright text. A row in the outer
    OSD_BAND of the height counts as OSD when its median is far from the field's (a bar) or when more
    than 5 % of its pixels are far above the sky (text; a bright star fills ~1 %); everything from
    that row to the edge is left out, plus 2 rows.

    Args:
        image (numpy.ndarray): the frame.

    Returns:
        tuple[int, int]: (first, stop) rows of the field.
    """
    img = np.asarray(image, dtype=float)
    if img.ndim != 2 or min(img.shape) < 20:
        return 0, img.shape[0] if img.ndim else 0
    h = img.shape[0]
    band = max(2, int(OSD_BAND * h))
    rows_med = np.median(img, axis=1)
    core = img[band:h - band]
    sky = float(np.median(core))
    pix = 1.4826 * float(np.median(np.abs(core[::2, ::2] - sky))) or 1.0
    spread = 1.4826 * float(np.median(np.abs(rows_med[band:h - band] - np.median(rows_med[band:h - band]))))
    bar = np.abs(rows_med - sky) > max(6 * spread, 3 * pix)
    text = np.mean(img > sky + 20 * pix, axis=1) > 0.05
    osd = bar | text
    top = [r for r in range(band) if osd[r]]
    bottom = [r for r in range(h - band, h) if osd[r]]
    first = max(top) + 3 if top else 0
    stop = min(bottom) - 2 if bottom else h
    return first, max(stop, first + 1)


def field(image: np.ndarray) -> tuple[slice, slice]:
    """The star field of a frame: without an OSD band (osd_rows) and an EDGE_MARGIN at the edges.

    Args:
        image (numpy.ndarray): the frame.

    Returns:
        tuple[slice, slice]: (rows, columns); the whole frame when too little is left.
    """
    h, w = np.shape(image)[:2]
    my, mx = max(4, int(EDGE_MARGIN * h)), max(4, int(EDGE_MARGIN * w))
    first, stop = osd_rows(image)
    r0, r1 = max(first, my), min(stop, h - my)
    c0, c1 = mx, w - mx
    if r1 - r0 < 10 or c1 - c0 < 10:
        return slice(None), slice(None)
    return slice(r0, r1), slice(c0, c1)


def peak(image: np.ndarray) -> float:
    """The brightest star's peak: the maximum of the 2x2 minimum.

    A single hot pixel or cosmic ray does not count; a star's core spans more than one pixel.

    Args:
        image (numpy.ndarray): the frame.

    Returns:
        float: the peak level.
    """
    a = np.asarray(image, dtype=float)
    if a.ndim != 2 or min(a.shape) < 2:
        return float(np.nanmax(a)) if a.size else 0.0
    m = np.minimum(np.minimum(a[:-1, :-1], a[1:, :-1]), np.minimum(a[:-1, 1:], a[1:, 1:]))
    return float(np.nanmax(m))


def seconds(lc) -> np.ndarray:
    """Row times of light curves as seconds since midnight (UTC), rollover unwrapped.

    Plus lc.time_shift_s when set (the viewer: shift to mid-exposure, station.mid_exposure_shift_s).

    Args:
        lc (LightCurves): the light curves.

    Returns:
        numpy.ndarray: seconds per row, NaN where unknown.
    """
    return unwrap_midnight(parse_times(lc.time)) + float(getattr(lc, 'time_shift_s', 0.0) or 0.0)


def time_zero(lc) -> float:
    """The zero of every time axis: the movie's frame 0, on the scale of seconds(lc).

    Mid-exposure once the viewer set the time base, also when the run started at a later frame N: its
    first point then sits at about N / frame rate. Frame 0's own time stamp (lc.movie_start, set by
    the viewer), so dropped frames do not matter; without a usable one the first analysed row minus
    its frame number x the frame interval. Negative when frame 0 was before midnight and the run
    starts after it.

    Args:
        lc (LightCurves): the light curves.

    Returns:
        float: seconds since midnight; NaN without times.
    """
    t = seconds(lc)
    ok = np.flatnonzero(np.isfinite(t))
    if not ok.size:
        return float('nan')
    frames = np.asarray(lc.columns[lc.names[0]]['frame'], dtype=float)
    i = ok[0]
    first, n = float(t[i]), float(frames[i])
    if not n > 0:
        return first
    df = np.diff(frames[ok])
    steps = np.diff(t[ok])[df > 0] / df[df > 0]
    lead = n * float(np.median(steps)) if steps.size else 0.0
    start = float(parse_times([getattr(lc, 'movie_start', None)])[0])
    start += float(getattr(lc, 'time_shift_s', 0.0) or 0.0)
    if np.isfinite(start):
        if start > first + 43200:               # frame 0 before midnight, the run after it
            start -= 86400.0
        if 0 <= first - start <= 10 * lead + 60:    # else a wrong first time stamp
            return float(start)
    return first - lead


def _time_axis(ax, lc, t):
    """Times relative to the movie's frame 0 (time_zero); its UTC goes in the label, named
    'Mid-exposure time' when the viewer set the time base (lc.time_shift_s, also 0 for stamps that
    already sit mid-exposure), else 'Time' (the recorded stamps)."""
    t0 = time_zero(lc)
    if np.isfinite(t0):
        hh, rem = divmod(t0 % 86400, 3600)
        mm, ss = divmod(rem, 60)
        date = next((d for d in lc.date if d), '')
        if date and not 0 <= t0 < 86400:        # frame 0 on the day before the first analysed row
            try:
                day = datetime.strptime(date, '%Y-%m-%d') + timedelta(days=t0 // 86400)
                date = day.strftime('%Y-%m-%d')
            except ValueError:
                pass
        what = 'Mid-exposure time' if getattr(lc, 'time_shift_s', None) is not None else 'Time'
        start = f'{int(hh):02d}:{int(mm):02d}:{ss:06.3f}'
        ax.set_xlabel(f'{what} from {date} {start} UTC in s'.replace('  ', ' '))
        return t - t0
    ax.set_xlabel('Frame')
    return lc.columns[lc.names[0]]['frame']


# --------------------------------------------------------------------------- panels

def frame(ax, image: np.ndarray, apertures: Sequence = (), limits: Optional[tuple] = None,
          cmap: str = 'gray', label: bool = True, inverted: bool = False):
    """Image with aperture boxes.

    Args:
        ax (matplotlib.axes.Axes): where to draw.
        image (numpy.ndarray): the frame.
        apertures (Sequence[Aperture]): boxes to draw, coloured by aperture_color.
        limits (tuple | None): (low, high) display limits; None: zscale.
        cmap (str): colour map.
        label (bool): write the aperture names.
        inverted (bool): reversed colour map (stars dark).

    Returns:
        matplotlib.axes.Axes: ax.
    """
    lo, hi = limits or zscale(image)
    ax.imshow(image, cmap=cmap + ('_r' if inverted else ''), vmin=lo, vmax=hi,
              origin='upper', interpolation='nearest')
    for ap in apertures:
        col = aperture_color(ap)
        ax.add_patch(Rectangle((ap.x0 - 0.5, ap.y0 - 0.5), ap.size, ap.size, fill=False, ec=col, lw=0.8))
        if label:
            ax.annotate(ap.name, (ap.x0 + ap.size, ap.y0), color=col, fontsize=7,
                        xytext=(2, 0), textcoords='offset points', va='top')
    ax.set_xlabel('x in px')
    ax.set_ylabel('y in px')
    return ax


def lightcurve(ax, lc, name: str, references: Sequence[str] = (), window: int = 101,
               column: str = 'signal', baseline: Optional[slice] = None, bin_size: int = 1,
               color: str = 'k', label: Optional[str] = None, event: Optional[tuple] = None):
    """Light curve of one aperture against time from frame 0.

    Args:
        ax (matplotlib.axes.Axes): where to draw.
        lc (LightCurves): the light curves.
        name (str): the aperture.
        references (Sequence[str]): normalise by these apertures (smoothed over `window` rows).
        window (int): smoothing window of the reference, rows.
        column (str): the column plotted.
        baseline (slice | None): rows defining 1.0; None: whole curve median.
        bin_size (int): also draw block averages of this many rows.
        color (str): colour.
        label (str | None): legend label; None: the name.
        event (tuple | None): (start, end) in seconds on the plotted axis, shaded.

    Returns:
        matplotlib.axes.Axes: ax.
    """
    y = lc[name][column]
    if references:
        ref = nz.combine_references([lc[r][column] for r in references])
        y = nz.normalize(y, ref, window=window)
    y = nz.baseline_normalize(y, baseline if baseline is not None else slice(None))
    x = _time_axis(ax, lc, seconds(lc))
    ax.plot(x, y, '.', color=color, ms=2, alpha=0.6 if bin_size > 1 else 1.0,
            label=label or name, rasterized=len(x) > 5000)
    if bin_size > 1:
        n = len(y) // bin_size * bin_size
        xb = x[:n].reshape(-1, bin_size).mean(axis=1)
        yb = np.nanmean(y[:n].reshape(-1, bin_size), axis=1)
        ax.plot(xb, yb, '-', color=color, lw=1.0, label=f'{bin_size}-point mean')
    if event:
        ax.axvspan(*event, color='0.85', zorder=0, lw=0)
    ax.set_ylabel('Normalised flux' if references else 'Relative flux')
    return ax


def tracking(ax, lc, names: Sequence[str], colors: Optional[Sequence[str]] = None):
    """Measured centroid drift of apertures (shake / tracking diagnostics).

    Args:
        ax (matplotlib.axes.Axes): where to draw.
        lc (LightCurves): the light curves.
        names (Sequence[str]): apertures.
        colors (Sequence[str] | None): a colour per aperture.

    Returns:
        matplotlib.axes.Axes: ax.
    """
    x = _time_axis(ax, lc, seconds(lc))
    for k, n in enumerate(names):
        xc, yc = lc[n]['xc'], lc[n]['yc']
        c = colors[k] if colors else None
        ax.plot(x, xc - np.nanmedian(xc), lw=0.7, color=c, label=f'{n} x')
        ax.plot(x, yc - np.nanmedian(yc), lw=0.7, ls='--', color=c, label=f'{n} y')
    ax.set_ylabel('Drift in px')
    return ax


def timing(ax, lc):
    """Time step between rows, in ms: dropped frames and timing jitter stand out.

    Args:
        ax (matplotlib.axes.Axes): where to draw.
        lc (LightCurves): the light curves.

    Returns:
        matplotlib.axes.Axes: ax.
    """
    t = seconds(lc)
    ax.plot(lc.columns[lc.names[0]]['frame'][1:], np.diff(t) * 1000, '.', ms=2, color='k')
    ax.set_xlabel('Frame')
    ax.set_ylabel('Time step in ms')
    return ax


# --------------------------------------------------------------------------- figures

def _legend(ax, **kw):
    """Top left, in an opaque box over the data: an occultation sits mid-run, not at the start."""
    return ax.legend(loc='upper left', frameon=True, framealpha=1.0, facecolor='white',
                     edgecolor='0.6', fancybox=False, **kw)


def magcurve(ax, lc, mags: np.ndarray, name: str, bin_size: int = 1, color: str = 'k',
             ylabel: str = 'Magnitude in mag'):
    """Magnitude curve of one aperture against time from frame 0 (fainter is down).

    Args:
        ax (matplotlib.axes.Axes): where to draw.
        lc (LightCurves): the light curves (times).
        mags (numpy.ndarray): magnitudes per row.
        name (str): legend label.
        bin_size (int): also draw block means of this many rows.
        color (str): colour.
        ylabel (str): y axis label.

    Returns:
        matplotlib.axes.Axes: ax.
    """
    x = _time_axis(ax, lc, seconds(lc))
    y = np.asarray(mags, dtype=float)
    ax.plot(x, y, '.', color=color, ms=2, alpha=0.6 if bin_size > 1 else 1.0, label=name,
            rasterized=len(x) > 5000)
    if bin_size > 1:
        n = len(y) // bin_size * bin_size
        with warnings.catch_warnings():             # all-NaN blocks (star gone)
            warnings.simplefilter('ignore', RuntimeWarning)
            yb = np.nanmean(y[:n].reshape(-1, bin_size), axis=1)
        ax.plot(x[:n].reshape(-1, bin_size).mean(axis=1), yb, '-', color=color, lw=1.0,
                label=f'{bin_size}-point mean')
    _invert(ax)
    ax.set_ylabel(ylabel)
    return ax


def hms(s: float) -> str:
    """Seconds since midnight as 'hh:mm:ss.sss'.

    Args:
        s (float): seconds (taken modulo one day).

    Returns:
        str: the time.
    """
    hh, rem = divmod(s % 86400, 3600)
    mm, ss = divmod(rem, 60)
    return f'{int(hh):02d}:{int(mm):02d}:{ss:06.3f}'


def stepmodel(ax, lc, fit, m0: float = 0.0, color: str = 'k', band: str = '', prediction=None,
              event_box: bool = True):
    """A steps.StepFit over a magnitude curve.

    The levels as m0 - 2.5 log10(flux) with their 1 sigma band; a level within 3 sigma of zero flux as
    the 3 sigma limit (dotted, 'fainter than'); each transition with its 1 sigma time bar. Boxes at the
    bottom: left the levels' magnitudes +- error of the mean, right the UTC times with the change in %
    and mag and the new level's magnitude.

    Args:
        ax (matplotlib.axes.Axes): where to draw.
        lc (LightCurves): the light curves (time zero).
        fit (StepFit): fitted in flux on seconds(lc).
        m0 (float): magnitude of flux 1.
        color (str): colour of the model.
        band (str): 'G', 'V'; '' = relative to the references.
        prediction (list[str] | None): lines (prediction.describe) in a box at the top.
        event_box (bool): draw the UTC box (summary puts event_lines under the figure instead).

    Returns:
        matplotlib.axes.Axes: ax.
    """
    from .steps import to_mag
    t0 = time_zero(lc)
    lev = fit.levels
    edges = [fit.t[0] - fit.dt / 2, *[tr.time for tr in fit.transitions], fit.t[-1] + fit.dt / 2]
    edges = np.asarray(edges) - t0

    def mag(lv):
        return to_mag(lv.value, m0) if lv.value > 3 * lv.error else to_mag(3 * lv.error, m0)
    for i, lv in enumerate(lev):
        a, b, m = edges[i], edges[i + 1], mag(lv)
        limit = lv.value <= 3 * lv.error
        ax.plot([a, b], [m, m], ':' if limit else '-', color=color, lw=1.6, zorder=4,
                label='step fit' if i == 0 else None)
        if limit:
            ax.annotate(f'fainter than {m:.2f}', ((a + b) / 2, m), xytext=(0, -3), textcoords='offset points',
                        ha='center', va='top', fontsize=7, color=color)
        else:
            hi, lo = to_mag(lv.value - lv.error, m0), to_mag(lv.value + lv.error, m0)
            ax.fill_between([a, b], lo, hi if np.isfinite(hi) else m, color=color, alpha=0.25, lw=0,
                            zorder=3, label='level 1 sigma' if i == 0 else None)
    for i, tr in enumerate(fit.transitions):
        x = tr.time - t0
        m1, m2 = mag(lev[i]), mag(lev[i + 1])
        ax.plot([x, x], [m1, m2], '-', color=color, lw=1.6, zorder=4)
        ax.errorbar(x, (m1 + m2) / 2, xerr=tr.sigma, fmt='o', ms=3, color=color, ecolor=color,
                    elinewidth=1.4, capsize=4, capthick=1.4, zorder=5)
        if fit.stars is not None:       # D1 / R2 ... beside the step, star 2 in another colour
            ax.annotate(fit.label(i), (x, (m1 + m2) / 2), xytext=(-4 if tr.kind == 'D' else 4, 0),
                        textcoords='offset points', ha='right' if tr.kind == 'D' else 'left', va='center',
                        fontsize=8, fontweight='bold', zorder=6,
                        color=STAR_COLORS[(fit.stars.star[i] - 1) % len(STAR_COLORS)])
    for k, r in enumerate(getattr(fit, 'rejected', None) or []):   # steps left out as clouds
        ax.axvline(r['time'] - t0, color='0.55', ls='--', lw=1.0, zorder=2,
                   label='left out (clouds?)' if k == 0 else None)
    if len(lev) > 1:
        text = '\n'.join(_level_text(lv, m0, a, b) for lv, a, b in zip(lev, edges[:-1], edges[1:]))
        ax.text(0.01, 0.03, text,
                transform=ax.transAxes, ha='left', va='bottom', fontsize=7, zorder=6,
                bbox=dict(boxstyle='square,pad=0.3', fc='white', ec='0.6'))
    if fit.transitions and event_box:
        ax.text(0.99, 0.03, '\n'.join(event_lines(fit, m0, band)),
                transform=ax.transAxes, ha='right', va='bottom', fontsize=7, zorder=6,
                bbox=dict(boxstyle='square,pad=0.3', fc='white', ec='0.6'))
    if prediction:                      # room above the brightest points for the box
        lo, hi = ax.get_ylim()          # hi is the top, inverted or not
        ax.set_ylim(lo, hi + 0.3 * (hi - lo))
        ax.text(0.99, 0.97, '\n'.join(prediction), transform=ax.transAxes, ha='right', va='top',
                fontsize=7, zorder=6, color='#7a1fa2',
                bbox=dict(boxstyle='square,pad=0.3', fc='white', ec='#7a1fa2', alpha=0.9))
    return ax


def event_lines(fit, m0: float = 0.0, band: str = '') -> list:
    """One line per transition of a steps.StepFit, and with a star labelling (doublestar) a line on it.

    Args:
        fit (StepFit): the step fit.
        m0 (float): magnitude of flux 1.
        band (str): magnitude band ('' = relative).

    Returns:
        list[str]: the lines.
    """
    lines = [_event_text(fit, i, m0, band) for i in range(len(fit.transitions))]
    if fit.stars is not None:
        lines.append(star_line(fit.stars))
    return lines


def star_line(lab) -> str:
    """The double-star labelling as one line.

    E.g. 'stars: D1 D2 R1 R2 (auto, 97 %), star 1 62 % / star 2 38 % of the light; or ...'.

    Args:
        lab (doublestar.Labelling): the labelling.

    Returns:
        str: the line.
    """
    tot = lab.baseline if lab.baseline > 0 else 1.0
    shares = ' / '.join(f'star {k + 1} {100 * s / tot:.0f} %' for k, s in enumerate(lab.shares))
    prob = '' if lab.source == 'user' else f', {100 * lab.probability:.0f} %'
    alt = f"; or {lab.alternatives[0]['order']} {100 * lab.alternatives[0]['probability']:.0f} %" \
        if lab.ambiguous and lab.alternatives else ''
    return f'stars: {lab.order} ({lab.source}{prob}), {shares} of the light{alt}'


def rejected_lines(fit) -> list:
    """One line per step left out as a cloud (clouds.check_steps): time, change, DNR, first reason.

    Args:
        fit (StepFit): the step fit (its .rejected).

    Returns:
        list[str]: the lines; empty when none was rejected.
    """
    return [f"{r['kind']} {hms(r['time'])} UTC, change {100 * r['change_fraction']:.0f} %, "
            f"DNR {r['dnr']:.1f}: {r['reasons'][0]}" for r in getattr(fit, 'rejected', None) or []]


def _level_text(lv, m0, a, b) -> str:
    m, err, _ = lv.mag(m0)
    span = f'{max(a, 0):.1f}-{b:.1f} s'
    return f'{span}: fainter than {m:.2f}' if lv.limit else f'{span}: {m:.3f} \u00b1 {err:.3f}'


def _event_text(fit, i, m0: float = 0.0, band: str = '') -> str:
    """'D 04:24:13.012 UTC ± 0.011 s, drop 98 % = 4.21 mag to G 15.53, DNR 25.3' ('rise' for R); a
    level at zero flux as its 3 sigma limit ('drop ≥98 % = ≥4.21 mag to G >15.53')."""
    tr = fit.transitions[i]
    drop, dm, level = _change_cells(fit, i, m0, band)
    change = 'drop' if tr.kind == 'D' else 'rise'
    return (f"{fit.label(i)} {hms(tr.time)} UTC \u00b1 {tr.sigma:.3f} s, {change} "
            f'{drop} = {dm} mag to {level}, DNR {_dnr(fit, i)}')


def _change_cells(fit, i, m0: float = 0.0, band: str = '') -> tuple[str, str, str]:
    """('98 %', '4.21', 'G 15.53') of transition i ('≥98 %', '≥4.21', 'G >15.53' at a limit; the
    level relative to the references 'rel. +3.21' without a band)."""
    from .steps import change_mag, clean_level
    _, after, dm, frac, limit = change_mag(fit, i, m0)
    ge = '\u2265' if limit else ''
    gone = '>' if clean_level(fit, i + 1).limit else ''
    level = f'{band} {gone}{after:.2f}' if band else f'rel. {gone}{after:+.2f}'
    return f'{ge}{100 * frac:.0f} %', f'{ge}{abs(dm):.2f}', level


def _dnr(fit, i) -> str:
    from .steps import dnr
    v = dnr(fit, i)
    return f'{v:.1f}' if np.isfinite(v) else '?'


def stepzoom(ax, lc, fit, k: int, color: str = 'k', data_color: str = TARGET_COLOR, frames: int = 8):
    """Transition k of a steps.StepFit close up, in flux relative to the brighter level.

    The rows, the sharp step, and the step time with its 1 sigma bar and band.

    Args:
        ax (matplotlib.axes.Axes): where to draw.
        lc (LightCurves): the light curves (time zero).
        fit (StepFit): the step fit.
        k (int): transition index.
        color (str): colour of the model.
        data_color (str): colour of the rows.
        frames (int): half width of the window in frames (at least 4 sigma).

    Returns:
        matplotlib.axes.Axes: ax.
    """
    tr = fit.transitions[k]
    t0 = time_zero(lc)
    top = max(tr.before, tr.after)
    half = max(frames * fit.dt, 4 * tr.sigma)
    near = np.abs(fit.t - tr.time) <= half
    x = fit.t[near] - t0
    ax.plot(x, fit.y[near] / top, 'o', ms=2.5, color=data_color, zorder=3)
    xm = tr.time - t0
    ax.plot([xm - half, xm, xm, xm + half], np.array([tr.before, tr.before, tr.after, tr.after]) / top,
            '-', color=color, lw=1.4, zorder=4)
    ax.axvspan(xm - tr.sigma, xm + tr.sigma, color=color, alpha=0.15, lw=0, zorder=1)
    ax.errorbar(xm, (tr.before + tr.after) / 2 / top, xerr=tr.sigma, fmt='o', ms=3, color=color,
                elinewidth=1.4, capsize=4, capthick=1.4, zorder=5)
    ax.set_xlim(xm - half, xm + half)
    ax.set_title(f'{fit.label(k)} {hms(tr.time)} UTC\n\u00b1 {tr.sigma:.3f} s', fontsize=8)
    ax.set_xlabel('Time in s')
    if k == 0:
        ax.set_ylabel('Relative flux')
    return ax


DIFFRACTION_COLOR = '#1f77b4'


def diffraction_compare(lc, stepfit, dfit, rows, title: str = '', fig=None, frames: int = 8,
                        m0: float = 0.0, band: str = '', prediction=None):
    """Step fit vs diffraction fit (diffraction.compare rows).

    The event with both models, a close up of each D / R (rows, the sharp step, the diffraction model,
    both times with 1 sigma), and a table of the times, their differences, the step fit's change in %
    and mag, the new level's magnitude and DNR, the model's settings and the prediction's lines.

    Args:
        lc (LightCurves): the light curves.
        stepfit (StepFit): the step fit.
        dfit (DiffractionFit): the diffraction fit.
        rows (list[dict]): diffraction.compare(stepfit, dfit).
        title (str): figure title.
        fig (matplotlib.figure.Figure | None): draw into this figure (cleared); None: a new one.
        frames (int): half width of the close-ups in frames.
        m0 (float): magnitude of flux 1.
        band (str): magnitude band ('' = relative).
        prediction (list[str] | None): lines for the table.

    Returns:
        matplotlib.figure.Figure: the figure.
    """
    import matplotlib.pyplot as plt
    t0 = time_zero(lc)
    n = max(len(rows), 1)
    if fig is None:
        fig = plt.figure(figsize=(max(9.5, 2.6 * n), 8.2 + (0.4 if prediction else 0)))
    else:
        fig.clf()
    gs = fig.add_gridspec(3, n, height_ratios=[1.0, 1.15, 0.75], hspace=0.55, wspace=0.3)
    top = max(dfit.baseline[0], 1e-12)
    # event overview
    ax = fig.add_subplot(gs[0, :])
    t = np.asarray(stepfit.t, dtype=float)
    first = min(r['step'] for r in rows) if rows else t[0]
    last = max(r['step'] for r in rows) if rows else t[-1]
    pad = max(10 * stepfit.dt, 0.15 * (last - first))
    near = (t >= first - pad) & (t <= last + pad)
    ax.plot(t[near] - t0, np.asarray(stepfit.y)[near] / top, 'o', ms=2, color=TARGET_COLOR, label='target')
    tf = np.linspace(first - pad, last + pad, 4000)
    ax.plot(tf - t0, stepfit.model(tf) / top, '--', color='k', lw=1.1, label='step fit')
    ax.plot(tf - t0, dfit.curve(tf) / top, '-', color=DIFFRACTION_COLOR, lw=1.3, label='diffraction fit')
    ax.set_xlim(first - pad - t0, last + pad - t0)
    ax.set_ylabel('Relative flux')
    _time_axis(ax, lc, seconds(lc))     # 'Mid-exposure time from <date> <start> UTC in s', as the summary
    _legend(ax, fontsize=7)
    if title:
        ax.set_title(title, fontsize=9)
    # close ups
    for k, r in enumerate(rows):
        ax = fig.add_subplot(gs[1, k])
        sig = max(r['step_sigma'], r['diffraction_sigma'] if np.isfinite(r['diffraction_sigma']) else 0)
        half = max(frames * stepfit.dt, 4 * sig, 1.5 * abs(r['difference']))
        half = min(half, max(frames * stepfit.dt, last - first))    # a failed fit's sigma: no empty panel
        c = r['step']
        sel = np.abs(t - c) <= half
        ax.plot(t[sel] - t0, np.asarray(stepfit.y)[sel] / top, 'o', ms=2.5, color=TARGET_COLOR, zorder=3)
        tz = np.linspace(c - half, c + half, 1500)
        ax.plot(tz - t0, stepfit.model(tz) / top, '--', color='k', lw=1.1, zorder=4)
        ax.plot(tz - t0, dfit.curve(tz) / top, '-', color=DIFFRACTION_COLOR, lw=1.4, zorder=5)
        for x, s, col in ((r['step'], r['step_sigma'], 'k'), (r['diffraction'], r['diffraction_sigma'],
                                                                DIFFRACTION_COLOR)):
            ax.axvline(x - t0, color=col, lw=0.9, zorder=2)
            if np.isfinite(s):
                ax.axvspan(x - s - t0, x + s - t0, color=col, alpha=0.12, lw=0, zorder=1)
        ax.set_xlim(c - half - t0, c + half - t0)
        ax.set_title(f"{r['kind']}  {hms(r['diffraction'])} UTC\n"
                     f"diffraction − step = {1000 * r['difference']:+.1f} ms", fontsize=8)
        ax.set_xlabel('Time in s')
        if k == 0:
            ax.set_ylabel('Relative flux')
    # table
    ax = fig.add_subplot(gs[2, :])
    ax.axis('off')
    pm = '± s'
    head = (f"{'':4s}{'step fit (UTC)':>16s}{pm:>7s}{'diffraction fit (UTC)':>23s}{pm:>7s}"
            f"{'(fit':>7s}{'MC)':>7s}{'diff ms':>9s}{'change':>9s}{'mag':>7s}{'level':>12s}{'DNR':>7s}")
    lines = [head]
    times = [tr.time for tr in stepfit.transitions]
    for r in rows:
        mc = r.get('diffraction_sigma_mc', float('nan'))
        i = int(np.argmin(np.abs(np.asarray(times) - r['step']))) if times else None
        drop, dm, level = _change_cells(stepfit, i, m0, band) if i is not None else ('', '', '')
        lines.append(f"{r['kind']:4s}{hms(r['step']):>16s}{r['step_sigma']:7.3f}{hms(r['diffraction']):>23s}"
                     f"{r['diffraction_sigma']:7.3f}{r.get('diffraction_sigma_fit', float('nan')):7.3f}"
                     f"{mc:7.3f}{1000 * r['difference']:+9.1f}{drop:>9s}{dm:>7s}{level:>12s}"
                     f"{_dnr(stepfit, i) if i is not None else '':>7s}")
    s = dfit.settings
    fz = s.get('fresnel_scale_km', float('nan'))
    nb = s.get('band_points', 1)
    vp = dfit.v_perp[0]
    extra = [f"distance {s.get('distance_au', float('nan')):.3f} au, shadow speed {vp:.2f} km/s, Fresnel "
             f"scale {fz:.3f} km = {fz / vp:.3f} s, exposure {s.get('exposure_s', 0):.3f} s, band "
             f"{s.get('band_effective_nm', 0):.0f} nm ({nb} wavelength{'s' if nb != 1 else ''})",
             f"star {s.get('star_diameter_km', 0):.3f} km (limb u = {s.get('limb_darkening', 0):.2f})"
             + (f", fitted {dfit.diameter_km[0]:.3f} ± {dfit.diameter_km[1]:.3f} km"
                if dfit.diameter_km else '')
             + f"; chi²/dof {dfit.chi2 / max(dfit.dof, 1):.2f}"
             + (f"; MC: {dfit.mc['trials']} trials, noise correlation phi {dfit.mc['phi']:+.2f}" if dfit.mc
                else '; no MC')]
    comps = dfit.components()
    if dfit.flux_ratio is not None:
        for c in comps:
            extra.append(f"{c['name']} ({100 * c['share']:.1f} % of the light): {c['D']}-{c['R']} "
                         f"{c['duration_s']:.3f} s = {c['chord_km']:.1f} km")
        if comps[0]['ambiguous']:
            alt = ', '.join(f"{c['D']}-{c['alternative']['R']} {c['alternative']['duration_s']:.3f} s = "
                            f"{c['alternative']['chord_km']:.1f} km" for c in comps)
            f, fs = dfit.flux_ratio
            extra.append(f"pairing AMBIGUOUS (share {f:.3f} ± {fs:.3f} ~ 0.5: same light curve); "
                         f"the other pairing: {alt}")
    else:
        c = comps[0]
        extra.append(f"chord: D-R {c['duration_s']:.3f} s = {c['chord_km']:.1f} km")
    extra += [''] + list(prediction) if prediction else []
    ax.text(0.0, 1.0, '\n'.join(lines + [''] + extra), family='monospace', fontsize=7.5, va='top',
            transform=ax.transAxes)
    return fig


REGION_COLORS = ['#d62728', '#9467bd', '#8c564b', '#e377c2', '#bcbd22', '#ff7f0e']   # target levels


def gaussian_envelope(values: np.ndarray, edges: np.ndarray) -> Optional[tuple[float, float, float]]:
    """Gaussian fitted to the histogram of values (probability density).

    Started from the median and robust scatter.

    Args:
        values (numpy.ndarray): the values (NaN ignored).
        edges (numpy.ndarray): histogram bin edges.

    Returns:
        tuple[float, float, float] | None: (amplitude, mean, sigma); None with under 5 values.
    """
    v = np.asarray(values, dtype=float)
    v = v[np.isfinite(v)]
    if v.size < 5:
        return None
    counts, _ = np.histogram(v, edges, density=True)
    c = (edges[:-1] + edges[1:]) / 2
    mu = float(np.median(v))
    sd = 1.4826 * float(np.median(np.abs(v - mu))) or float(np.std(v)) or float(edges[1] - edges[0])
    p0 = (counts.max() or 1.0, mu, sd)
    try:
        from scipy.optimize import curve_fit
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            p, _ = curve_fit(lambda x, a, m, s: a * np.exp(-0.5 * ((x - m) / s) ** 2), c, counts, p0=p0,
                             maxfev=2000)
        if np.all(np.isfinite(p)) and edges[0] <= p[1] <= edges[-1]:
            return float(p[0]), float(p[1]), abs(float(p[2]))
    except (RuntimeError, ValueError):
        pass
    return p0


def maghist(ax, sets: Sequence[tuple[str, np.ndarray, str]], bins: int = 60,
            xlabel: str = 'Magnitude in mag'):
    """Histograms of several magnitude sets on common bins, as probability densities.

    Sets of few frames (e.g. an occultation) compare in shape with long ones; each has its fitted
    Gaussian envelope, and the legend gives the envelope's mean and sigma.

    Args:
        ax (matplotlib.axes.Axes): where to draw.
        sets (Sequence[tuple[str, numpy.ndarray, str]]): (label, values, colour).
        bins (int): number of bins.
        xlabel (str): x axis label.

    Returns:
        matplotlib.axes.Axes: ax.
    """
    finite = [np.asarray(v, dtype=float)[np.isfinite(v)] for _, v, _ in sets]
    lo = min((np.percentile(v, 0.5) for v in finite if v.size), default=0.0)
    hi = max((np.percentile(v, 99.5) for v in finite if v.size), default=1.0)
    edges = np.linspace(lo, hi if hi > lo else lo + 1, bins + 1)
    xs = np.linspace(edges[0], edges[-1], 400)
    for (label, _, color), v in zip(sets, finite):
        if not v.size:
            continue
        ax.hist(v, edges, density=True, histtype='stepfilled', color=color, alpha=0.25, lw=0)
        ax.hist(v, edges, density=True, histtype='step', color=color, lw=0.8)
        env = gaussian_envelope(v, edges)
        if env is None:
            ax.plot([], [], color=color, label=f'{label}: {v.size} frames')
            continue
        a, m, sd = env
        ax.plot(xs, a * np.exp(-0.5 * ((xs - m) / sd) ** 2), '-', color=color, lw=1.4,
                label=f'{label}: {m:.3f} \u00b1 {sd:.3f} mag, {v.size} frames')
    ax.set_xlabel(xlabel)
    ax.set_ylabel('Probability density in 1/mag')
    ax.set_ylim(0, ax.get_ylim()[1] * 1.5)         # room for the legend above the peaks
    return ax


def mag_histograms(lc, mags: dict, target: str, references: Sequence[str] = (), fit=None,
                   mag_label: str = 'Magnitude in mag', colors: Optional[dict] = None,
                   checks: Sequence[str] = (), n_compare: int = 2, title: Optional[str] = None,
                   figsize=(7.0, 7.0), fig=None):
    """Magnitude histograms, each with its fitted Gaussian envelope, in two panels.

    Top: the target in each level of the step fit (else the whole run); a level the star has gone
    from shows only its frames that still have flux. Below, for comparison: the check stars, or
    without any the n_compare references closest to the target's magnitude.

    Args:
        lc (LightCurves): the light curves (rows of the levels).
        mags (dict): {name: magnitudes per row}.
        target (str): the target aperture.
        references (Sequence[str]): reference apertures.
        fit (StepFit | None): the target's step fit.
        mag_label (str): axis label.
        colors (dict | None): {name: colour}.
        checks (Sequence[str]): check-star apertures.
        n_compare (int): references shown when there are no check stars.
        title (str | None): figure title.
        figsize (tuple): figure size, in.
        fig (matplotlib.figure.Figure | None): draw into this figure (cleared); None: a new one.

    Returns:
        matplotlib.figure.Figure: the figure.
    """
    if fig is None:
        fig = plt.figure(figsize=figsize, constrained_layout=True)
    else:
        fig.clear()
    ax_t, ax_c = fig.subplots(2, 1)
    m = np.asarray(mags[target], dtype=float)
    t = seconds(lc)
    t = t - time_zero(lc)
    levels = fit.levels if fit is not None and fit.levels else []
    sets = []
    if len(levels) > 1:
        for k, lv in enumerate(levels):
            name = f'{target} {t[lv.start]:.1f}-{t[lv.stop - 1]:.1f} s'
            sets.append((name, m[lv.start:lv.stop], REGION_COLORS[k % len(REGION_COLORS)]))
    else:
        sets.append((target, m, TARGET_COLOR))
    maghist(ax_t, sets, xlabel=mag_label)
    ax_t.set_title('Target', loc='left', fontsize=9)
    _legend(ax_t, fontsize=7)
    compare = [c for c in checks if c in mags]
    if compare:
        ax_c.set_title('Check stars', loc='left', fontsize=9)
    else:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', RuntimeWarning)
            ref_level = np.nanmedian(m[levels[0].start:levels[0].stop]) if levels else np.nanmedian(m)
            med = {r: np.nanmedian(mags[r]) for r in references if r in mags}
        compare = sorted((r for r in med if np.isfinite(med[r])), key=lambda r: abs(med[r] - ref_level))
        compare = compare[:n_compare]
        ax_c.set_title('References nearest the target (no check stars)', loc='left', fontsize=9)
    if compare:
        maghist(ax_c, [(c, mags[c], (colors or {}).get(c) or OTHER_COLORS[k % len(OTHER_COLORS)])
                       for k, c in enumerate(compare)], xlabel=mag_label)
        _legend(ax_c, fontsize=7)
    else:
        ax_c.set_axis_off()
    if title:
        fig.suptitle(title)
    return fig


def _invert(ax):
    if not ax.yaxis_inverted():
        ax.invert_yaxis()


def summary(lc, image: np.ndarray, apertures: Sequence, target: str,
            references: Sequence[str] = (), window: int = 101, bin_size: int = 1,
            title: Optional[str] = None, figsize=(7.0, 6.5), colors: Optional[dict] = None, fig=None,
            mags: Optional[dict] = None, mag_label: str = 'Magnitude in mag', steps=None,
            band: str = '', prediction=None):
    """Three panels: field with apertures, normalised target light curve, tracking drift.

    The target is red, the others from colors or OTHER_COLORS.

    Args:
        lc (LightCurves): the light curves.
        image (numpy.ndarray): the field image.
        apertures (Sequence[Aperture]): apertures to draw.
        target (str): the target aperture.
        references (Sequence[str]): reference apertures.
        window (int): smoothing window of the references, rows.
        bin_size (int): block averages of this many rows.
        title (str | None): figure title.
        figsize (tuple): figure size, in.
        colors (dict | None): {reference name: colour}.
        fig (matplotlib.figure.Figure | None): draw into this figure again (cleared) instead of a new
            one (the viewer's live update).
        mags (dict | None): {name: magnitudes} (normalize.magnitudes): the same layout in magnitudes
            (y axis `mag_label`, fainter down).
        mag_label (str): magnitude axis label.
        steps (tuple | None): (steps.StepFit of the target's flux, m0) drawn over the target's
            magnitude curve (stepmodel), with a row of close-ups of its transitions (stepzoom).
        band (str): magnitude band ('' = relative).
        prediction (list[str] | None): prediction lines for stepmodel.

    Returns:
        matplotlib.figure.Figure: the figure.
    """
    events = steps[0].transitions[:6] if steps is not None and mags is not None else []
    lines = event_lines(steps[0], steps[1], band) if events else []
    gone = rejected_lines(steps[0])[:6] if steps is not None and mags is not None else []
    if gone:
        lines = ([*lines, ''] if lines else []) + ['Left out (look like clouds):', *gone]
    # a line wider than the figure would make the constrained layout squeeze every panel
    lines = [w for ln in lines for w in (textwrap.wrap(ln, TEXT_COLUMNS, subsequent_indent='    ') or [''])]
    if fig is None:
        size = (figsize[0], figsize[1] + (1.6 if events else 0) + 0.18 * min(len(lines), 18)) \
            if lines else figsize
        fig = plt.figure(figsize=size, constrained_layout=True)
    else:
        fig.clear()
    heights = [1.3, 1, 0.6] + ([0.9] if events else []) + ([0.06 + 0.055 * len(lines)] if lines else [])
    gs = fig.add_gridspec(len(heights), 2, height_ratios=heights, width_ratios=[1, 1.3])
    ax_img = fig.add_subplot(gs[0, 0])
    frame(ax_img, image, apertures)
    ax_raw = fig.add_subplot(gs[0, 1])
    x = _time_axis(ax_raw, lc, seconds(lc))

    def curve(n):
        return mags[n] if mags is not None else lc[n]['signal']
    ax_raw.plot(x, curve(target), lw=1.2, color=TARGET_COLOR, label=target, zorder=3)
    for k, n in enumerate(references):          # target first in the legend, drawn on top
        c = (colors or {}).get(n) or OTHER_COLORS[k % len(OTHER_COLORS)]
        ax_raw.plot(x, curve(n), lw=0.6, color=c, label=n, zorder=2)
    if mags is not None:
        _invert(ax_raw)
    ax_raw.set_ylabel(mag_label if mags is not None else 'Signal in ADU')
    _legend(ax_raw)
    ax_lc = fig.add_subplot(gs[1, :])
    if mags is not None:
        magcurve(ax_lc, lc, mags[target], target, bin_size=bin_size, color=TARGET_COLOR, ylabel=mag_label)
        if steps is not None and steps[0].levels:
            stepmodel(ax_lc, lc, *steps, band=band, prediction=prediction, event_box=not lines)
    else:
        lightcurve(ax_lc, lc, target, references, window=window, bin_size=bin_size, color=TARGET_COLOR)
    _legend(ax_lc)
    ax_tr = fig.add_subplot(gs[2, :], sharex=ax_lc)
    tracking(ax_tr, lc, [target], colors=[TARGET_COLOR])
    _legend(ax_tr, ncol=2)
    if events:                  # close-ups of the transitions: their time bars are too short above
        sub = gs[3, :].subgridspec(1, len(events))
        for k in range(len(events)):
            stepzoom(fig.add_subplot(sub[0, k]), lc, steps[0], k)
    if lines:                   # the step fit's events in full, under the figure (out of the curve)
        ax_ev = fig.add_subplot(gs[len(heights) - 1, :])
        ax_ev.axis('off')
        head = 'Step fit (mid-exposure):\n' if events else ''
        ax_ev.text(0.0, 0.5, head + '\n'.join(lines), transform=ax_ev.transAxes,
                   ha='left', va='center', fontsize=8, family='monospace')
    if title:
        fig.suptitle(title)
    return fig
