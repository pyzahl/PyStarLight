"""Transit figure (EXPERIMENTAL): the light curve with its model, divided by the baseline, residuals and
a table of the fitted values (transit.TransitFit). Matplotlib only; style and saving from plot.py."""

from __future__ import annotations

from typing import Optional

import matplotlib.pyplot as plt
import numpy as np

from . import transit as tr
from .plot import TARGET_COLOR

MODEL_COLOR = '#1f4e9c'
BIN_COLOR = 'k'


def binned(t, y, width: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Mean of the points in bins of a fixed time width.

    Args:
        t (array): times (any unit).
        y (array): values.
        width (float): bin width in the unit of t; <= 0 returns no bins.

    Returns:
        tuple[numpy.ndarray, numpy.ndarray, numpy.ndarray]: (bin centres (mean time), mean value,
        standard error of the mean) of bins with at least 2 points.
    """
    t, y = np.asarray(t, float), np.asarray(y, float)
    if width <= 0 or t.size < 2:
        return np.zeros(0), np.zeros(0), np.zeros(0)
    k = np.floor((t - t.min()) / width).astype(int)
    out = []
    for j in np.unique(k):
        m = k == j
        if m.sum() >= 2:
            out.append((t[m].mean(), y[m].mean(), y[m].std(ddof=1) / np.sqrt(m.sum())))
    if not out:
        return np.zeros(0), np.zeros(0), np.zeros(0)
    a = np.array(out)
    return a[:, 0], a[:, 1], a[:, 2]


def result_lines(fit: tr.TransitFit, time_label=None, extra: Optional[list] = None) -> list[str]:
    """The fit's values as text lines for the figure and the status line.

    Args:
        fit (TransitFit): the fit.
        time_label (callable | None): days -> text for times (e.g. UTC clock time, BJD); None: the
            day value with 5 decimals.
        extra (list[str] | None): lines added at the end (e.g. BJD, the target's name).

    Returns:
        list[str]: one value per line.
    """
    p, e, c = fit.params, fit.errors, fit.contacts
    ntr = np.unique(fit.groups).size if fit.groups.size else 1
    lab = time_label or (lambda d: f'{d:.5f}')
    rows = [f'mid-transit  {lab(p.t0)}  +- {86400 * e.get("t0", np.nan):.0f} s',
            f'depth        {100 * fit.depth:.3f} %   (Rp/R*)^2 {100 * p.rp ** 2:.3f} %',
            f'Rp/R*        {p.rp:.4f} +- {e.get("rp", np.nan):.4f}',
            f'b            {p.b:.2f} +- {e.get("b", np.nan):.2f}'
            f'    a/R* {p.a:.2f} +- {e.get("a", np.nan):.2f}'
            f'    i {p.inclination:.1f} deg',
            f'T14          {24 * c["T14"]:.3f} h +- {1440 * c.get("T14_err", np.nan):.1f} min'
            + (f'    T23 {24 * c["T23"]:.3f} h' if np.isfinite(c.get('T23', np.nan)) else '    grazing'),
            f'period       {p.period:.6f} d' + (f' +- {e["period"]:.6f}' if 'period' in e else ' (fixed)'),
            f'limb dark.   {p.law} {", ".join(f"{x:.3f}" for x in p.u)}'
            + (' (fitted)' if any(n.startswith('u') for n in fit.fitted) else ' (fixed)'),
            f'rms {1e3 * fit.rms:.2f} ppt   beta {fit.beta:.2f}   points {fit.t.size}'
            + (f'   transits {ntr}' if ntr > 1 else '')]
    return rows + list(extra or [])


def figure(fit: tr.TransitFit, title: str = '', time_zero: Optional[float] = None, time_unit: str = 'h',
           xlabel: Optional[str] = None, bin_minutes: float = 5.0, lines: Optional[list] = None,
           fig=None):
    """Three panels: relative flux with transit x baseline; flux / baseline with the transit model and
    binned points; residuals; the fitted values below.

    Args:
        fit (TransitFit): the fit to draw.
        title (str): figure title.
        time_zero (float | None): days subtracted from the times on the axis; None: the mid-transit
            time (several transits: folded on the period around it).
        time_unit (str): 'h' (hours), 'min' or 'd' for the axis.
        xlabel (str | None): x axis label; None: 'Time from mid-transit in h' or similar.
        bin_minutes (float): width of the binned points in minutes (0: none).
        lines (list[str] | None): text under the panels; None: `result_lines(fit)`.
        fig (matplotlib.figure.Figure | None): draw into this figure (cleared) instead of a new one.

    Returns:
        matplotlib.figure.Figure: the figure.
    """
    scale = {'h': 24.0, 'min': 1440.0, 'd': 1.0}[time_unit]
    p = fit.params
    several = fit.groups.size and np.unique(fit.groups).size > 1
    if time_zero is None:
        t0 = p.t0
        days = fit.t - t0
        if several:                           # folded: each transit around its own mid-time
            days = (days + 0.5 * p.period) % p.period - 0.5 * p.period
    else:
        days = fit.t - time_zero
    x = days * scale
    o = np.argsort(x)
    lines = result_lines(fit) if lines is None else lines
    if fig is None:
        fig = plt.figure(figsize=(7.0, 7.2 + 0.17 * len(lines)), constrained_layout=True)
    else:
        fig.clear()
    gs = fig.add_gridspec(4, 1, height_ratios=[1, 1.3, 0.6, 0.12 + 0.065 * len(lines)])
    ax_raw = fig.add_subplot(gs[0])
    ax = fig.add_subplot(gs[1], sharex=ax_raw)
    ax_res = fig.add_subplot(gs[2], sharex=ax_raw)
    ms = 2 if fit.t.size < 3000 else 1
    ax_raw.plot(x, fit.flux, '.', ms=ms, color=TARGET_COLOR, alpha=0.5, label='target / references')
    if not several:
        ax_raw.plot(x[o], fit.model[o], '-', color=MODEL_COLOR, lw=1.2, label='transit x baseline')
        ax_raw.plot(x[o], fit.baseline[o], '--', color='0.4', lw=0.8, label='baseline')
    ax_raw.set_ylabel('Relative flux')
    ax_raw.legend(fontsize=7, loc='lower left')
    det = fit.flux / fit.baseline
    ax.plot(x, det, '.', ms=ms, color=TARGET_COLOR, alpha=0.35, label='data / baseline')
    width = bin_minutes / 1440.0 * scale
    bx, by, be = binned(x, det, width)
    if bx.size:
        ax.errorbar(bx, by, be, fmt='o', ms=3, color=BIN_COLOR, lw=0.8, label=f'{bin_minutes:g} min bins')
    fine = np.linspace(days.min(), days.max(), 2000)
    shape = tr.light_curve(fine + p.t0, p, fit.exposure, fit.supersample)
    ax.plot(fine * scale, shape, '-', color=MODEL_COLOR, lw=1.4, label='transit model')
    c = fit.contacts
    for key in ('T1', 'T2', 'T3', 'T4'):
        if np.isfinite(c.get(key, np.nan)):
            ax.axvline((c[key] - p.t0) * scale, color='0.6', lw=0.6, ls=':')
    ax.set_ylabel('Flux / baseline')
    ax.legend(fontsize=7, loc='lower left')
    res = fit.flux - fit.model
    ax_res.plot(x, 1e3 * res, '.', ms=ms, color='0.5', alpha=0.5)
    rx, ry, re_ = binned(x, 1e3 * res, width)
    if rx.size:
        ax_res.errorbar(rx, ry, re_, fmt='o', ms=3, color=BIN_COLOR, lw=0.8)
    ax_res.axhline(0, color=MODEL_COLOR, lw=0.8)
    ax_res.set_ylabel('Residual in ppt')
    unit = {'h': 'h', 'min': 'min', 'd': 'd'}[time_unit]
    ax_res.set_xlabel(xlabel or (f'Time from mid-transit in {unit}' + (' (folded)' if several else '')))
    for a in (ax_raw, ax):
        a.tick_params(labelbottom=False)
    ax_txt = fig.add_subplot(gs[3])
    ax_txt.axis('off')
    ax_txt.text(0.0, 0.5, '\n'.join(lines), transform=ax_txt.transAxes, ha='left', va='center',
                fontsize=8, family='monospace')
    if title:
        fig.suptitle(title)
    return fig
