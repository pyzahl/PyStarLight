"""Multi-step fit of a light curve: occultation disappearance (D) and reappearance (R) times.

NEW CODE. The curve is fitted in flux (linear, so an occulted star at zero flux or below is no
problem) with a piecewise-constant model:

1. change points by circular binary segmentation (Olshen et al. 2004, Biostatistics 5, 557):
   the split, or the box (a short event inside a segment), that lowers the sum of squares
   most, kept while that drop exceeds `penalty` * ln(n) per change point in units of the noise
   variance (BIC-like);
2. backward elimination: drop a change point again when the two levels it separates are not
   significantly different any more (after the other splits);
3. each transition time to a fraction of a frame: the row the step falls in is a mix of both
   levels by the fraction of its exposure before the step (rows are assumed to be exposures of
   one frame interval centred on their time stamps);
4. 1-sigma time error: the larger of half the chi^2 + 1 interval and the scatter of the time
   fitted to simulated curves (the fitted step plus noise like the levels' scatter), which
   also counts a step landing a frame off. Levels are held fixed in both.

    from pystarlight import steps
    fit = steps.fit_steps(t, flux)              # t in s, flux e.g. normalised signal
    for tr in fit.transitions:
        print(tr.kind, tr.time, tr.sigma)
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Optional

import numpy as np

MAD = 1.4826


@dataclass
class Level:
    start: int              # first row (index into the input arrays)
    stop: int               # last row + 1
    value: float            # mean flux
    error: float            # error of the mean
    scatter: float          # robust rms of the rows

    @property
    def n(self) -> int:
        """Rows in the level.

        Returns:
            int: stop - start.
        """
        return self.stop - self.start

    @property
    def limit(self) -> bool:
        """Within 3 sigma of zero flux: the star is gone, only a faint limit is known.

        Returns:
            bool: True when value <= 3 x error.
        """
        return not self.value > 3 * self.error

    def mag(self, m0: float = 0.0) -> tuple[float, float, float]:
        """The level as a magnitude on m = m0 - 2.5 log10(flux).

        Math slides: gscale.

        Args:
            m0 (float): magnitude of flux 1 (the ensemble's).

        Returns:
            tuple[float, float, float]: (magnitude, error of the mean, per-frame scatter); for a limit
            level the 3 sigma limit ('fainter than') and NaN errors.
        """
        if self.limit:
            return float(to_mag(3 * self.error, m0)), float('nan'), float('nan')
        k = 2.5 / math.log(10) / self.value
        return float(to_mag(self.value, m0)), k * self.error, k * self.scatter


@dataclass
class Transition:
    index: int              # first row on the new level
    time: float             # s, on the axis of the input times
    sigma: float            # 1 sigma in s (chi^2 + 1 half width or Monte Carlo, the larger)
    lo: float               # chi^2 + 1 interval
    hi: float
    before: float           # level flux before and after
    after: float
    significance: float     # level change / its error
    sigma_mc: float = float('nan')      # Monte Carlo part of sigma

    @property
    def kind(self) -> str:
        """'D' (disappearance, flux drops) or 'R' (reappearance).

        Returns:
            str: 'D' or 'R'.
        """
        return 'D' if self.after < self.before else 'R'

    @property
    def drop(self) -> float:
        """Flux change as a fraction of the brighter level.

        Returns:
            float: |before - after| / max(before, after); NaN when both are <= 0.
        """
        top = max(self.before, self.after)
        return abs(self.before - self.after) / top if top > 0 else float('nan')


@dataclass
class StepFit:
    t: np.ndarray           # times of the fitted rows (NaN rows left out)
    y: np.ndarray           # their flux
    dt: float               # frame interval in s
    noise: float            # point-to-point noise of the flux
    levels: list[Level] = field(default_factory=list)
    transitions: list[Transition] = field(default_factory=list)
    single: Optional[dict] = None   # single_event's search when it found the event (z, fap, width, rows)
    rows: Optional[np.ndarray] = None   # the caller's row number of each fitted row (t, y)
    params: dict = field(default_factory=dict)     # fit_steps' settings, for refit_without
    rejected: list = field(default_factory=list)   # steps left out afterwards (clouds.check_steps): dicts
    stars: Optional[object] = None  # doublestar.Labelling: which star each transition belongs to (D1, R2 ...)

    def model(self, t: np.ndarray | None = None) -> np.ndarray:
        """Flux of the step model, steps sharp.

        Args:
            t (numpy.ndarray | None): times in s; None: the fitted rows.

        Returns:
            numpy.ndarray: model flux per time.
        """
        t = self.t if t is None else np.asarray(t, dtype=float)
        y = np.full(t.shape, self.levels[0].value if self.levels else np.nan)
        for tr, lev in zip(self.transitions, self.levels[1:]):
            y[t >= tr.time] = lev.value
        return y

    def label(self, i: int) -> str:
        """Transition i's name: 'D' / 'R', or 'D1', 'R2' ... with a star labelling (doublestar).

        Args:
            i (int): transition number.

        Returns:
            str: the label.
        """
        lab = self.stars
        return lab.labels[i] if lab is not None and i < len(lab.labels) else self.transitions[i].kind

    def describe(self, t0: float = 0.0, fmt=None) -> str:
        """'D at 12.345 +- 0.021 s (change 98 %, 25 sigma); R at ...' or 'no transition'.

        Args:
            t0 (float): added to the times.
            fmt (callable | None): seconds -> text (e.g. as UTC); None: '12.345 s'.

        Returns:
            str: one line for all transitions.
        """
        if not self.transitions:
            return 'no transition'
        fmt = fmt or (lambda s: f'{s:.3f} s')
        return '; '.join(f'{self.label(i)} at {fmt(tr.time + t0)} ± {tr.sigma:.3f} s '
                         f'(change {100 * tr.drop:.0f} %, {tr.significance:.0f} sigma)'
                         for i, tr in enumerate(self.transitions))


def _noise(y: np.ndarray) -> float:
    """Point-to-point noise: robust rms of the differences / sqrt 2 (steps barely affect it).

    Math slides: steps1.

    Args:
        y (numpy.ndarray): the flux.

    Returns:
        float: the noise (the plain std when the MAD is 0, else 1.0).
    """
    d = np.diff(y)
    s = MAD * np.median(np.abs(d - np.median(d))) / math.sqrt(2) if d.size else 0.0
    return float(s) if s > 0 else float(np.std(y)) or 1.0


def _best_split(y: np.ndarray, min_len: int) -> tuple[int, float]:
    """The best single split y[:k] | y[k:].

    Math slides: steps1.

    Args:
        y (numpy.ndarray): the flux of one segment.
        min_len (int): shortest part in rows.

    Returns:
        tuple[int, float]: (k, drop in the sum of squares); (-1, 0) when the segment is too short.
    """
    n = y.size
    if n < 2 * min_len:
        return -1, 0.0
    c = np.cumsum(y)
    k = np.arange(min_len, n - min_len + 1)
    s1, s2 = c[k - 1], c[-1] - c[k - 1]
    gain = s1 ** 2 / k + s2 ** 2 / (n - k) - c[-1] ** 2 / n
    i = int(np.argmax(gain))
    return int(k[i]), float(gain[i])


def _gain(y: np.ndarray, k: int) -> float:
    """Drop in the sum of squares from splitting y at k.

    Math slides: steps1.

    Args:
        y (numpy.ndarray): the flux of one segment.
        k (int): split row.

    Returns:
        float: n_a n_b / n (mean_a - mean_b)^2.
    """
    a, b = y[:k], y[k:]
    return float(a.size * b.size / y.size * (a.mean() - b.mean()) ** 2)


def _best_box(y: np.ndarray, min_len: int) -> tuple[int, int, float]:
    """The best box y[i:j] against the rest: a short event in the middle, which no single split finds
    (circular binary segmentation).

    Math slides: steps1.

    Args:
        y (numpy.ndarray): the flux of one segment.
        min_len (int): shortest box and shortest rest on each side, in rows.

    Returns:
        tuple[int, int, float]: (i, j, drop in the sum of squares); (-1, -1, 0) when none fits.
    """
    n = y.size
    c = np.concatenate([[0.0], np.cumsum(y)])
    best = (-1, -1, 0.0)
    for L in range(min_len, n - 2 * min_len + 1):
        i = np.arange(min_len, n - min_len - L + 1)     # a box, not a split: rest on both sides
        if not i.size:
            break
        sb = c[i + L] - c[i]
        g = sb ** 2 / L + (c[-1] - sb) ** 2 / (n - L) - c[-1] ** 2 / n
        k = int(np.argmax(g))
        if g[k] > best[2]:
            best = (int(i[k]), int(i[k] + L), float(g[k]))
    return best


def _change_points(y: np.ndarray, sigma: float, threshold: float, min_len: int, max_steps: int) -> list[int]:
    """Change points by circular binary segmentation, backward elimination and refinement (module
    doc, steps 1-2).

    Math slides: steps1.

    Args:
        y (numpy.ndarray): the flux.
        sigma (float): its point-to-point noise.
        threshold (float): chi^2 drop a change point must exceed (penalty x ln n).
        min_len (int): shortest level in rows.
        max_steps (int): most change points.

    Returns:
        list[int]: row indices of the first row of each new level, sorted.
    """
    cps: list[int] = []
    todo = [(0, y.size)]
    while todo and len(cps) < max_steps:
        best = None                     # (score, segment, new change points)
        for a, b in todo:
            k, g = _best_split(y[a:b], min_len)
            if k > 0 and (best is None or g / sigma ** 2 - threshold > best[0]):
                best = (g / sigma ** 2 - threshold, (a, b), [a + k])
            i, j, g = _best_box(y[a:b], min_len)
            if i > 0 and (best is None or g / sigma ** 2 - 2 * threshold > best[0]):
                best = (g / sigma ** 2 - 2 * threshold, (a, b), [a + i, a + j])
        if best is None or best[0] <= 0:
            break
        (a, b), new = best[1], best[2]
        todo.remove((a, b))
        cps += new
        edges = [a, *new, b]
        todo += list(zip(edges[:-1], edges[1:]))
    cps.sort()
    while cps:                          # backward elimination with all splits in place
        bounds = [0, *cps, y.size]
        gains = [_gain(y[bounds[i]:bounds[i + 2]], cps[i] - bounds[i]) for i in range(len(cps))]
        i = int(np.argmin(gains))
        if gains[i] / sigma ** 2 > threshold:
            break
        cps.pop(i)
    for _ in range(3):                  # move each point to its best place between its neighbours
        bounds = [0, *cps, y.size]
        for i in range(len(cps)):
            a, b = bounds[i], bounds[i + 2]
            k, _ = _best_split(y[a:b], min_len)
            if k > 0:
                cps[i] = bounds[i + 1] = a + k
    return cps


def _level(y: np.ndarray, a: int, b: int) -> Level:
    """A level's mean and robust scatter (error filled in later).

    Args:
        y (numpy.ndarray): the flux.
        a (int): first row.
        b (int): last row + 1.

    Returns:
        Level: with error NaN; scatter NaN under 3 rows.
    """
    s = y[a:b]
    scatter = MAD * float(np.median(np.abs(s - np.median(s)))) if s.size > 2 else float('nan')
    return Level(a, b, float(s.mean()), float('nan'), scatter)


def _timing(t: np.ndarray, y: np.ndarray, dt: float, a: Level, b: Level, k: int,
            sa: float, sb: float, grid: int = 20, n_mc: int = 300,
            seed: int = 0) -> tuple[float, float, float, float]:
    """Best step time, its chi^2 + 1 interval and its Monte Carlo 1 sigma, with partial exposures,
    between the middles of the two levels (at most 30 rows either side). The Monte Carlo puts the
    fitted step plus noise of the levels' scatter through the same fit n_mc times: it also counts the
    chance of the step landing a frame off, which the local chi^2 profile misses.

    Math slides: steps2.

    Args:
        t (numpy.ndarray): row times in s.
        y (numpy.ndarray): the flux.
        dt (float): frame interval in s (each row an exposure of dt centred on its time).
        a (Level): the level before.
        b (Level): the level after.
        k (int): first row of b.
        sa (float): per-row scatter of a.
        sb (float): per-row scatter of b.
        grid (int): trial times per row.
        n_mc (int): Monte Carlo curves.
        seed (int): random seed.

    Returns:
        tuple[float, float, float, float]: (time, interval low, interval high, Monte Carlo sigma), s.
    """
    i0 = max(a.start, k - min(30, max(2, (k - a.start) // 2)))
    i1 = min(b.stop, k + min(30, max(2, (b.stop - k) // 2)))
    ts, ys = t[i0:i1], y[i0:i1]
    tau = np.linspace(ts[0] - dt / 2, ts[-1] + dt / 2, (i1 - i0) * grid + 1)
    f = np.clip((tau[:, None] - (ts[None, :] - dt / 2)) / dt, 0.0, 1.0)     # exposure before tau
    model = b.value + (a.value - b.value) * f                               # (grid, rows)
    w = 1.0 / (f * sa ** 2 + (1 - f) * sb ** 2)

    def chi2(obs):                      # obs (m, rows) -> (m, grid)
        """chi^2 of observed rows against every trial step time.

        Args:
            obs (numpy.ndarray): (m, rows) flux of m curves.

        Returns:
            numpy.ndarray: (m, trial times) chi^2.
        """
        return (obs ** 2) @ w.T - 2 * obs @ (model * w).T + np.sum(model ** 2 * w, axis=1)
    c = chi2(ys[None, :])[0]
    j = int(np.argmin(c))
    ok = np.nonzero(c <= c[j] + 1.0)[0]
    step = float(tau[1] - tau[0])
    lo, hi = min(float(tau[ok[0]]), tau[j] - step / 2), max(float(tau[ok[-1]]), tau[j] + step / 2)
    rng = np.random.default_rng(seed)
    sims = model[j] + rng.standard_normal((n_mc, ys.size)) / np.sqrt(w[j])
    mc = float(np.std(tau[np.argmin(chi2(sims), axis=1)]))
    return float(tau[j]), lo, hi, mc


def _ar1_factor(phi: float, n: int) -> float:
    """Variance of the mean of n AR(1) values (lag-1 correlation phi) over that of n independent ones:
    (1 + phi) / (1 - phi) - 2 phi (1 - phi^n) / (n (1 - phi)^2), at least 1.

    Args:
        phi (float): lag-1 correlation.
        n (int): number of values.

    Returns:
        float: the factor (1 for phi <= 0 or n < 2).
    """
    if not phi > 0 or n < 2:
        return 1.0
    return max(1.0, (1 + phi) / (1 - phi) - 2 * phi * (1 - phi ** n) / (n * (1 - phi) ** 2))


def _lag1(y: np.ndarray, window: int = 101) -> tuple[float, float]:
    """The noise's lag-1 correlation, independent of any step model (for AR(1) noise var(diff) = 2 var
    (1 - phi)), and its scatter around a running median of `window` rows (keeps steps of events
    longer than half the window out); both robust (MAD).

    Args:
        y (numpy.ndarray): the flux.
        window (int): running-median window in rows.

    Returns:
        tuple[float, float]: (phi in [0, 0.98], scatter); (0, 0) for short series.
    """
    if y.size < 3 * window:
        return 0.0, 0.0
    from scipy.ndimage import median_filter
    dev = y - median_filter(y, window, mode='nearest')
    var = (MAD * np.median(np.abs(dev - np.median(dev)))) ** 2
    d = np.diff(y)
    vd = (MAD * np.median(np.abs(d - np.median(d)))) ** 2
    if not var > 0:
        return 0.0, 0.0
    return float(np.clip(1 - vd / (2 * var), 0.0, 0.98)), float(math.sqrt(var))


def fit_steps(t, y, penalty: float = 6.0, min_len: int = 2, max_steps: int = 10,
              min_significance: float = 5.0, min_drop: float = 0.0, dips_only: bool = True) -> StepFit:
    """Piecewise-constant fit of y (flux) against t (s); NaN rows are left out.

    Correlated noise (lag-1 correlation phi of the residuals, e.g. 0.9 for scintillation at 6 ms)
    widens the level errors by the AR(1) factor, so short wanders are not significant steps.

    Math slides: steps1.

    Args:
        t (array): row times in s.
        y (array): flux (e.g. target / ensemble).
        penalty (float): a change point must lower chi^2 by more than penalty * ln(n) (6: about 6.4
            sigma for 600 rows; red noise in a real curve needs more than the BIC's 2).
        min_len (int): shortest level in rows.
        max_steps (int): most change points searched.
        min_significance (float): a kept step's level change in units of its error (with the levels'
            own scatter, which also counts slow wander the noise estimate misses).
        min_drop (float): a kept step's level change as a fraction of the brighter level (0 = any;
            e.g. min_drop_fraction(0.5) for 0.5 mag): significant but shallow steps (scintillation,
            a neighbour, tracking) are dropped, the smallest first.
        dips_only (bool): a level brighter than both neighbours and clearly above the typical flux (a
            scintillation flash in short exposures) is joined to its neighbours: an occultation never
            brightens the star. The baseline between two events stays.

    Returns:
        StepFit: levels and transitions (times, errors, significance); rows and params for
        refit_without.
    """
    t = np.asarray(t, dtype=float)
    y = np.asarray(y, dtype=float)
    ok = np.isfinite(t) & np.isfinite(y)
    rows = np.nonzero(ok)[0]
    tt, yy = t[ok], y[ok]
    dt = float(np.median(np.diff(tt))) if tt.size > 1 else 1.0
    sigma = _noise(yy)
    fit = StepFit(t=tt, y=yy, dt=dt, noise=sigma)
    if tt.size < 2 * min_len:
        return fit
    threshold = penalty * math.log(max(tt.size, 3))
    cps = _change_points(yy, sigma, threshold, min_len, max_steps)
    fit.rows = rows
    fit.params = {'min_len': min_len, 'min_significance': min_significance, 'min_drop': min_drop,
                  'dips_only': dips_only}
    return _finish(fit, cps)


def _core(yy: np.ndarray, lev: Level, start: bool, stop: bool) -> tuple[float, float, int]:
    """A level without its first row (start: a step before it) and last row (stop: a step after it),
    which a step may fall in; the whole level when fewer than 2 rows would remain.

    Args:
        yy (numpy.ndarray): the fitted flux.
        lev (Level): the level (indices into yy).
        start (bool): drop its first row.
        stop (bool): drop its last row.

    Returns:
        tuple[float, float, int]: (mean, robust scatter (NaN under 3 rows), rows).
    """
    a, b = lev.start + int(start), lev.stop - int(stop)
    if b - a < 2:
        a, b = lev.start, lev.stop
    s = yy[a:b]
    scatter = MAD * float(np.median(np.abs(s - np.median(s)))) if s.size > 2 else float('nan')
    return float(s.mean()), scatter, int(s.size)


def _plateau(yy: np.ndarray, lev: Level, a: float, b: float, sigma: float) -> bool:
    """Whether a short level between its neighbours a and b is a level of its own (a double star's second
    step a few frames after the first) and no partial frame: one sharp step leaves at most one frame
    in between; here at least two frames lie more than 3 sigma from both neighbours, and they are
    flat (spread under half the step from a to b; a slow ramp spreads over it).

    Math slides: steps1.

    Args:
        yy (numpy.ndarray): the fitted flux.
        lev (Level): the short level.
        a (float): the level before.
        b (float): the level after.
        sigma (float): point-to-point noise.

    Returns:
        bool: True for a plateau of its own.
    """
    lo, hi = min(a, b), max(a, b)
    seg = yy[lev.start:lev.stop]
    between = seg[(seg > lo + 3 * sigma) & (seg < hi - 3 * sigma)]
    return between.size >= 2 and float(np.ptp(between)) < 0.5 * (hi - lo)


def _finish(fit: StepFit, cps: list) -> StepFit:
    """Levels, pruning (flashes, partial frames, min_drop, min_significance) and the transitions'
    timing for the change points cps.

    Args:
        fit (StepFit): the fit with t, y, dt, noise, rows, params (filled in here).
        cps (list[int]): change points (indices into fit.t / fit.y).

    Returns:
        StepFit: fit, with levels (caller's row numbers) and transitions.
    """
    tt, yy, sigma, rows = fit.t, fit.y, fit.noise, fit.rows
    min_len = fit.params.get('min_len', 2)
    min_significance = fit.params.get('min_significance', 5.0)
    min_drop = fit.params.get('min_drop', 0.0)
    dips_only = fit.params.get('dips_only', True)
    cps = sorted(cps)
    # correlated noise (scintillation): the level errors widen by the AR(1) factor, and a short level's
    # own scatter (inside one slow wander) is no measure of the noise: at least the overall scatter
    phi, wander = _lag1(yy)
    floor = max(sigma, wander) if phi > 0.3 else sigma
    typical = float(np.median(yy))
    while True:
        bounds = [0, *cps, yy.size]
        levels = [_level(yy, bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)]
        for lev in levels:              # scatter for the errors: at least the point-to-point noise
            s = lev.scatter if np.isfinite(lev.scatter) else sigma
            lev.scatter = max(s, sigma)
            lev.error = lev.scatter * math.sqrt(_ar1_factor(phi, lev.n) / lev.n)
        # significance only: a short level's own scatter (inside one wander) is no noise measure
        zerr = [max(lev.scatter, floor) * math.sqrt(_ar1_factor(phi, lev.n) / lev.n) for lev in levels]
        # the steps' significance from the levels' cores: a frame a step falls in (part of both levels)
        # lifts a short level's scatter, so a double star's second step 3-4 frames on was dropped
        cores = [_core(yy, lev, i > 0, i < len(levels) - 1) for i, lev in enumerate(levels)]
        cval = [c[0] for c in cores]
        cerr = [max(c[1] if np.isfinite(c[1]) else floor, floor) * math.sqrt(_ar1_factor(phi, c[2]) / c[2])
                for c in cores]
        if dips_only:
            # a flash returns to where it came from: its neighbours differ less than it rises above
            # them. A clear stretch between a cloud level and an occultation's bottom is no flash
            # (its neighbours differ by the event's depth); joining it would remove the D or R.
            # Nor is a level beside a dip deeper than its own rise (both against the typical flux):
            # that is the baseline, lifted by clouds, and its edge the D or R.
            bump = [i for i in range(1, len(levels) - 1)
                    if levels[i].value > max(levels[i - 1].value, levels[i + 1].value)
                    and levels[i].value - typical > max(3 * zerr[i], 0.1 * abs(typical))
                    and levels[i].value - typical
                    > typical - min(levels[i - 1].value, levels[i + 1].value)
                    and abs(levels[i - 1].value - levels[i + 1].value)
                    < levels[i].value - max(levels[i - 1].value, levels[i + 1].value)]
            if bump:
                i = max(bump, key=lambda j: levels[j].value)
                a, b = levels[i - 1].value, levels[i + 1].value
                if abs(a - b) <= max(3 * math.hypot(zerr[i - 1], zerr[i + 1]), 0.1 * abs(typical)):
                    del cps[i - 1:i + 1]        # the same level on both sides: join it to both
                else:                           # a flash at a step: join it to the brighter side,
                    cps.pop(i - 1 if a > b else i)      # the step itself stays
                continue
        z = [abs(cval[i] - cval[i + 1]) / math.hypot(cerr[i], cerr[i + 1]) for i in range(len(cps))]
        mid = [i for i in range(1, len(levels) - 1) if levels[i].n <= 2 * min_len
               and min(levels[i - 1].value, levels[i + 1].value) < levels[i].value
               < max(levels[i - 1].value, levels[i + 1].value)
               and not _plateau(yy, levels[i], levels[i - 1].value, levels[i + 1].value, sigma)]
        if mid:                         # a frame or two part way through a step: not a level of its own
            i = mid[0]                  # join it to the nearer neighbour; _timing models the partial frames
            near = abs(levels[i].value - levels[i - 1].value) < abs(levels[i].value - levels[i + 1].value)
            cps.pop(i - 1 if near else i)
            continue
        frac = [abs(levels[i].value - levels[i + 1].value)
                / max(levels[i].value, levels[i + 1].value, 1e-300) for i in range(len(cps))]
        if frac and min(frac) < min_drop:
            cps.pop(int(np.argmin(frac)))
            continue
        if not z or min(z) >= min_significance:
            break
        cps.pop(int(np.argmin(z)))
    fit.transitions = []
    for i, k in enumerate(cps):
        # timed between the levels' cores: in a level of a few frames the rows a step falls in
        # pull the mean towards the neighbour, and the step would be timed to that shallower level
        a, b = (replace(levels[j], value=cval[j]) for j in (i, i + 1))
        tau, lo, hi, mc = _timing(tt, yy, fit.dt, a, b, k, a.scatter, b.scatter)
        fit.transitions.append(Transition(int(rows[k]), tau, max((hi - lo) / 2, mc), lo, hi,
                                          a.value, b.value, z[i], mc))
    for lev in levels:                  # back to the caller's row numbers
        lev.start = int(rows[lev.start])
        lev.stop = int(rows[lev.stop - 1]) + 1
    fit.levels = levels
    return fit


def refit_without(fit: StepFit, drop) -> StepFit:
    """The fit again without some transitions (their levels joined, then pruned and timed as fit_steps
    does): steps found but judged not to be the star's (clouds.check_steps).

    Args:
        fit (StepFit): a fit from fit_steps (rows, params).
        drop (set of int): transition numbers to leave out.

    Returns:
        StepFit: the new fit (rejected carried over).

    Raises:
        ValueError: the fit has no rows (not from fit_steps).
    """
    if fit.rows is None:
        raise ValueError('refit_without needs a fit from fit_steps')
    keep = [int(np.searchsorted(fit.rows, tr.index)) for i, tr in enumerate(fit.transitions) if i not in drop]
    new = StepFit(t=fit.t, y=fit.y, dt=fit.dt, noise=fit.noise, rows=fit.rows, params=dict(fit.params),
                  rejected=list(fit.rejected))
    return _finish(new, keep)


def ramp(fit: StepFit, i: int, allowed_s: float = 0.0, window: int = 80) -> tuple[float, float]:
    """How much better transition i fits as a gradual ramp than as a sharp step.

    The rows around it are fitted with a linear ramp from one level to the other (both free) of each
    width in RAMP_WIDTHS frames, centre free near the step. Neighbouring transitions of the same kind
    (a staircase: the step fit cuts a slow ramp into several steps) are judged together, against the
    ramp and against the staircase of their own sharp steps (a double star: D1, a plateau, D2). An
    occultation is sharp (a frame, or the Fresnel scale plus the star's size); a cloud's edge takes
    seconds (Menoetius 2026-01-04: 5-8 s ramps, delta chi^2 up to 19; the occultation's D and R: 1
    frame, 0).

    Args:
        fit (StepFit): the step fit.
        i (int): transition number.
        allowed_s (float): longest ramp that still counts as sharp, in s (at least 1 frame).
        window (int): rows fitted on each side.

    Returns:
        tuple[float, float]: (best ramp width in s, delta chi^2 = best sharp fit minus best of all,
        in units of the point-to-point noise); (NaN, 0) with fewer than 6 rows.
    """
    trs = fit.transitions
    j0 = j1 = i
    while j0 > 0 and trs[j0 - 1].kind == trs[i].kind:
        j0 -= 1
    while j1 < len(trs) - 1 and trs[j1 + 1].kind == trs[i].kind:
        j1 += 1

    def pos(row):                       # caller's row -> index into fit.t / fit.y
        """The caller's row number as an index into fit.t / fit.y.

        Args:
            row (int): caller's row number.

        Returns:
            int: index into the fitted rows.
        """
        return int(np.searchsorted(fit.rows, row)) if fit.rows is not None else int(row)
    k0, k1 = pos(trs[j0].index), pos(trs[j1].index)
    a = max(pos(fit.levels[j0].start), k0 - window)
    b = min(pos(fit.levels[j1 + 1].stop - 1) + 1, k1 + window)
    y = fit.y[a:b]
    mid = (k0 + k1) / 2
    x = np.arange(a, b) - mid + 0.5
    if y.size < 6:
        return float('nan'), 0.0
    allowed = max(1.0, allowed_s / fit.dt)
    span = (k1 - k0) / 2
    best_all, best_ok, best_w = np.inf, np.inf, 1.0
    for w in RAMP_WIDTHS:
        for c in np.arange(-span - w // 2 - 3, span + w // 2 + 4):
            m = np.clip((x - c) / w + 0.5, 0.0, 1.0)
            A = np.column_stack([1 - m, m])
            p, *_ = np.linalg.lstsq(A, y, rcond=None)
            r = float(np.sum((A @ p - y) ** 2))
            if r < best_all:
                best_all, best_w = r, w
            if w <= allowed and r < best_ok:
                best_ok = r
    if j1 > j0:                         # a staircase: its own sharp steps (a double star) count as sharp
        best_ok = min(best_ok, _staircase_rss(fit, a, b, [trs[j].time for j in range(j0, j1 + 1)]))
        best_all = min(best_all, best_ok)
    return float(best_w * fit.dt), float((best_ok - best_all) / fit.noise ** 2)


def _staircase_rss(fit: StepFit, a: int, b: int, times: list) -> float:
    """Residual sum of squares of rows a..b-1 fitted with sharp steps at `times` and free levels, each
    row the exposure-weighted mix of the levels it spans (partial frames).

    Args:
        fit (StepFit): the step fit.
        a (int): first row (index into fit.t).
        b (int): last row + 1.
        times (list of float): step times in s.

    Returns:
        float: the residual sum of squares.
    """
    t = fit.t[a:b]
    edges = [-np.inf, *times, np.inf]
    lo, hi = t - fit.dt / 2, t + fit.dt / 2
    A = np.column_stack([np.clip(np.minimum(hi, e1) - np.maximum(lo, e0), 0, None) / fit.dt
                         for e0, e1 in zip(edges[:-1], edges[1:])])
    p, *_ = np.linalg.lstsq(A, fit.y[a:b], rcond=None)
    return float(np.sum((A @ p - fit.y[a:b]) ** 2))


RAMP_WIDTHS = (1, 2, 3, 5, 8, 12, 20, 30, 50, 80)


SINGLE_WIDTHS = (2, 3, 4, 5, 6, 8, 10, 13, 16, 20, 25, 32, 40, 50, 64, 80, 100, 128, 160, 200, 256, 320,
                 400, 500, 640, 800, 1000)


def _box_z(y: np.ndarray, sigma: float, phi: float, widths) -> tuple[float, int, int]:
    """The strongest dip: a box of w rows against the mean of 3 w rows on each side, in units of its
    own error (sigma per row, AR(1) widening of both means).

    Args:
        y (numpy.ndarray): the flux.
        sigma (float): point-to-point noise.
        phi (float): lag-1 correlation.
        widths (iterable of int): box widths tried.

    Returns:
        tuple[float, int, int]: (z, width, first row); (-inf, 0, -1) when no width fits.
    """
    c = np.concatenate([[0.0], np.cumsum(y)])
    best = (-np.inf, 0, -1)
    for w in widths:
        lo = np.arange(3 * w, y.size - 4 * w + 1)
        if not lo.size:
            break
        inside = (c[lo + w] - c[lo]) / w
        around = ((c[lo] - c[lo - 3 * w]) + (c[lo + 4 * w] - c[lo + w])) / (6 * w)
        err = sigma * math.sqrt(_ar1_factor(phi, w) / w + _ar1_factor(phi, 6 * w) / (6 * w))
        z = (around - inside) / err
        k = int(np.argmax(z))
        if z[k] > best[0]:
            best = (float(z[k]), w, int(lo[k]))
    return best


def single_event(t, y, fap: float = 0.01, n_sim: int = 200, min_width: int = 2,
                 max_width: Optional[int] = None, min_drop: float = 0.0,
                 seed: int = 0) -> Optional[StepFit]:
    """One short event the whole-curve fit cannot afford (fit_steps' penalty grows with the number of
    rows: a 3-row total drop at 20 % noise in 2000 rows is below it).

    The strongest dip of any width (_box_z) is compared with the strongest dips of n_sim simulated
    curves of AR(1) noise with this curve's point-to-point noise and lag-1 correlation, the same length
    and the same search: the share that reaches it is the false-alarm probability (the search over
    all places and widths included). Below `fap` the event is fitted by fit_steps on a window around
    it (its D and R with the usual partial-frame timing and errors).
    (2026-12-01: (140521) 2001 TS170, 3 rows of 40 ms at 20 % noise in 2174 rows: z 6.2, fap < 0.5 %.)

    Args:
        t (array): row times in s.
        y (array): flux.
        fap (float): largest false-alarm probability accepted.
        n_sim (int): simulated curves.
        min_width (int): narrowest box in rows.
        max_width (int | None): widest box; None: a quarter of the rows.
        min_drop (float): smallest relative change (fit_steps).
        seed (int): random seed.

    Returns:
        StepFit | None: the whole curve's fit (levels before, inside, after) with .single = {z, fap,
        width, first_row, simulations, window_rows}; None when the dip is not significant, the window
        fit does not give one D and one R, or the drop is below min_drop.
    """
    t = np.asarray(t, dtype=float)
    y = np.asarray(y, dtype=float)
    ok = np.isfinite(t) & np.isfinite(y)
    rows = np.nonzero(ok)[0]
    tt, yy = t[ok], y[ok]
    n = yy.size
    if n < 30:
        return None
    sigma = _noise(yy)
    phi, _ = _lag1(yy)
    top = max_width or max(min_width, n // 4)
    widths = [w for w in SINGLE_WIDTHS if min_width <= w <= top]
    if not widths:
        return None
    z, w, i = _box_z(yy, sigma, phi, widths)
    if not np.isfinite(z) or i < 0:
        return None
    rng = np.random.default_rng(seed)
    a = math.sqrt(max(1e-12, 1 - phi * phi))
    hits = 0
    for _ in range(n_sim):
        e = rng.standard_normal(n)
        if phi > 0:
            from scipy.signal import lfilter
            e = lfilter([a], [1, -phi], e)
        sim = e * sigma / _noise(e)
        hits += _box_z(sim, sigma, phi, widths)[0] >= z
    p = (hits + 1) / (n_sim + 1)
    if p > fap:
        return None
    pad = max(50, 10 * w)
    a0, b0 = max(0, i - pad), min(n, i + w + pad)
    win = fit_steps(tt[a0:b0], yy[a0:b0], min_drop=min_drop)
    kinds = [tr.kind for tr in win.transitions]
    if kinds != ['D', 'R']:
        return None
    d_row, r_row = (a0 + tr.index for tr in win.transitions)   # window rows -> rows of tt / yy
    for tr in win.transitions:
        tr.index = int(rows[a0 + tr.index])                     # -> the caller's row numbers
    fit = StepFit(t=tt, y=yy, dt=win.dt, noise=sigma, rows=rows, params=dict(win.params))
    bounds = [0, d_row, r_row, n]
    fit.levels = [_level(yy, bounds[k], bounds[k + 1]) for k in range(3)]
    for lev in fit.levels:
        lev.scatter = max(lev.scatter if np.isfinite(lev.scatter) else sigma, sigma)
        lev.error = lev.scatter * math.sqrt(_ar1_factor(phi, lev.n) / lev.n)
        lev.start, lev.stop = int(rows[lev.start]), int(rows[lev.stop - 1]) + 1
    fit.transitions = list(win.transitions)
    fit.single = {'z': z, 'fap': p, 'width': w, 'first_row': int(rows[i]), 'simulations': n_sim,
                  'window_rows': [int(rows[a0]), int(rows[b0 - 1])]}
    return fit


def min_drop_fraction(mag: float) -> float:
    """A drop of `mag` magnitudes as a fraction of the flux: 1 - 10^(-0.4 mag).

    Args:
        mag (float): the drop in magnitudes.

    Returns:
        float: the fraction (0 for mag <= 0).
    """
    return 1 - 10 ** (-0.4 * mag) if mag and mag > 0 else 0.0


def to_mag(flux, m0: float = 0.0):
    """m0 - 2.5 log10(flux); NaN for flux <= 0.

    Args:
        flux (float | array): flux.
        m0 (float): magnitude of flux 1.

    Returns:
        numpy.ndarray: magnitudes.
    """
    f = np.asarray(flux, dtype=float)
    with np.errstate(divide='ignore', invalid='ignore'):
        return np.where(f > 0, m0 - 2.5 * np.log10(f), np.nan)


def clean_level(fit: StepFit, j: int) -> Level:
    """Level j from its rows whose whole exposure lies inside it: a row a step falls in is part of both
    levels and would lift a short bottom (the fit's own levels keep those rows).

    Args:
        fit (StepFit): the step fit.
        j (int): level number.

    Returns:
        Level: the clean level; the fit's level when fewer than 3 such rows.
    """
    lv = fit.levels[j]
    edges = [fit.t[0] - fit.dt, *[tr.time for tr in fit.transitions], fit.t[-1] + fit.dt]
    inner = fit.y[(fit.t - fit.dt / 2 >= edges[j]) & (fit.t + fit.dt / 2 <= edges[j + 1])]
    if inner.size < 3:
        return lv
    scatter = MAD * float(np.median(np.abs(inner - np.median(inner))))
    return Level(lv.start, lv.stop, float(inner.mean()), scatter / math.sqrt(inner.size), scatter)


def change_mag(fit: StepFit, i: int, m0: float = 0.0) -> tuple[float, float, float, float, bool]:
    """Transition i as magnitudes (levels by clean_level). A level within 3 sigma of zero flux counts at
    its 3 sigma limit.

    Args:
        fit (StepFit): the step fit.
        i (int): transition number.
        m0 (float): magnitude of flux 1.

    Returns:
        tuple[float, float, float, float, bool]: (mag before, mag after, delta mag after - before,
        flux change as a fraction of the brighter level, limit: then |delta| and the fraction are
        lower bounds).
    """
    a, b = clean_level(fit, i), clean_level(fit, i + 1)
    fa, fb = (3 * lv.error if lv.limit else lv.value for lv in (a, b))
    top = max(fa, fb)
    frac = abs(fa - fb) / top if top > 0 else float('nan')
    ma, mb = a.mag(m0)[0], b.mag(m0)[0]
    return ma, mb, mb - ma, frac, a.limit or b.limit


def dnr(fit: StepFit, i: int) -> float:
    """Drop noise ratio of transition i (as PyOTE's DNR): the flux change between the two levels
    (clean_level) over the per-frame scatter of the brighter one.

    Args:
        fit (StepFit): the step fit.
        i (int): transition number.

    Returns:
        float: the DNR; NaN when the scatter is 0.
    """
    a, b = clean_level(fit, i), clean_level(fit, i + 1)
    bright = a if a.value >= b.value else b
    return abs(a.value - b.value) / bright.scatter if bright.scatter > 0 else float('nan')


def depth(fit: StepFit, d: int, r: int, m0: float = 0.0) -> dict:
    """Depth of the event from transition d (D) to r (R) (levels by clean_level).

    The baseline is the frame-weighted mean of the levels before D and after R, the bottom the
    faintest level between them. A bottom within 3 sigma of zero flux gives lower bounds (limit: drop
    >= drop_fraction, delta >= delta_mag, bottom fainter than bottom_mag).

    Args:
        fit (StepFit): the step fit.
        d (int): the D's transition number.
        r (int): the R's transition number.
        m0 (float): magnitude of flux 1.

    Returns:
        dict: baseline_flux, bottom_flux, drop_fraction (of the baseline), delta_mag (bottom -
        baseline), delta_mag_error, baseline_mag, baseline_mag_error, bottom_mag, limit, dnr
        ((baseline - bottom) over the baseline's per-frame scatter, PyOTE's DNR).
    """
    before, after = clean_level(fit, d), clean_level(fit, r + 1)
    n = before.n + after.n
    base = (before.value * before.n + after.value * after.n) / n
    base_err = math.hypot(before.error * before.n, after.error * after.n) / n
    base_scatter = (before.scatter * before.n + after.scatter * after.n) / n
    bottom = min((clean_level(fit, j) for j in range(d + 1, r + 1)), key=lambda lv: lv.value)
    limit = bottom.limit
    flux = 3 * bottom.error if limit else bottom.value
    drop = 1 - flux / base if base > 0 else float('nan')
    m_base, m_bottom = float(to_mag(base, m0)), float(to_mag(flux, m0))
    k = 2.5 / math.log(10)
    err = (float('nan') if limit or not base > 0
           else k * math.hypot(base_err / base, bottom.error / bottom.value))
    return {'baseline_flux': base, 'bottom_flux': bottom.value, 'drop_fraction': drop,
            'delta_mag': m_bottom - m_base, 'delta_mag_error': err, 'baseline_mag': m_base,
            'baseline_mag_error': k * base_err / base if base > 0 else float('nan'),
            'bottom_mag': m_bottom, 'limit': limit,
            'dnr': (base - bottom.value) / base_scatter if base_scatter > 0 else float('nan')}


def main_event(events: list) -> int:
    """The main event among event_report's events: the deepest drop, then the larger DNR. Not simply the
    first: under clouds a shallow dip of the normalisation can come before the occultation (Menoetius
    2026-01-04: 37 % at DNR 1.5 before the 94 % event). With star labels (doublestar) among the
    brightest star's events only.

    Args:
        events (list of dict): event_report()['events'].

    Returns:
        int: index into events; -1 for none.
    """
    if not events:
        return -1
    stars = [e.get('star') for e in events if e.get('star') is not None]
    pool = [i for i, e in enumerate(events) if not stars or e.get('star') == min(stars)]

    def key(i):
        """Sort key of an event: (drop fraction, DNR), missing values lowest.

        Args:
            i (int): index into events.

        Returns:
            tuple[float, float]: the key.
        """
        e = events[i]
        return (e.get('drop_fraction') if e.get('drop_fraction') is not None else -1.0,
                e.get('dnr') if e.get('dnr') is not None else -1.0)
    return max(pool, key=key)


def event_report(fit: StepFit, date: str = '', m0: float = 0.0, band: str = '') -> dict:
    """The step fit as plain data (JSON).

    Levels with flux and magnitude on m0 - 2.5 log10(flux), transitions with UTC, errors, and the D/R
    pairs nested from the inside out (D2 R1 inner, D1 R2 outer) with their durations. With a star
    labelling (fit.stars, doublestar.label) the pairs are each star's own D and R instead ('star',
    'D_label', 'R_label', the star's share of the baseline), every transition carries its 'label' and
    'star_labels' the labelling.

    Args:
        fit (StepFit): the step fit (times in seconds since midnight of `date`).
        date (str): YYYY-MM-DD of the times; '' gives no UTC values.
        m0 (float): magnitude of flux 1.
        band (str): the magnitudes' band, e.g. 'G'.

    Returns:
        dict: band, m0, frame_interval_s, noise_flux, rows_fitted, searched_start_utc /
        searched_end_utc, levels, transitions, events (sorted by D), and when present star_labels,
        single_event, rejected_steps.
    """
    from datetime import datetime, timedelta

    def utc(s):
        """Seconds since midnight of `date` as ISO UTC (0.1 ms).

        Args:
            s (float): seconds.

        Returns:
            str | None: 'YYYY-MM-DDThh:mm:ss.ssssZ'; None without a date.
        """
        if not date:
            return None
        try:
            d = datetime.strptime(date, '%Y-%m-%d') + timedelta(seconds=float(s))
        except ValueError:
            return None
        return d.strftime('%Y-%m-%dT%H:%M:%S.%f')[:-2] + 'Z'          # 0.1 ms

    def num(v, nd=6):
        """A number rounded for JSON.

        Args:
            v (float | None): the value.
            nd (int): decimals.

        Returns:
            float | None: rounded; None for None / NaN / inf.
        """
        return round(float(v), nd) if v is not None and np.isfinite(v) else None
    levels = []
    edges = [fit.t[0] - fit.dt / 2, *[tr.time for tr in fit.transitions], fit.t[-1] + fit.dt / 2]
    for k, lv in enumerate(fit.levels):
        m, err, scatter = lv.mag(m0)
        levels.append({
            'start_utc': utc(edges[k]), 'end_utc': utc(edges[k + 1]),
            'duration_s': num(edges[k + 1] - edges[k], 4),
            'first_row': lv.start, 'last_row': lv.stop - 1, 'frames': lv.n,
            'flux': num(lv.value), 'flux_error': num(lv.error), 'flux_scatter': num(lv.scatter),
            'mag': None if lv.limit else num(m, 4), 'mag_error': num(err, 4),
            'mag_scatter_per_frame': num(scatter, 4),
            'fainter_than_mag_3sigma': num(m, 3) if lv.limit else None})
    transitions = []
    for i, tr in enumerate(fit.transitions):
        a, b, dm, frac, limit = change_mag(fit, i, m0)
        transitions.append({
            'kind': tr.kind, 'label': fit.label(i), 'utc': utc(tr.time), 'seconds_of_day': num(tr.time, 4),
            'sigma_s': num(tr.sigma, 4), 'sigma_mc_s': num(tr.sigma_mc, 4),
            'chi2_plus_1_interval_s': [num(tr.lo - tr.time, 4), num(tr.hi - tr.time, 4)],
            'first_row_after': tr.index, 'flux_before': num(tr.before), 'flux_after': num(tr.after),
            'change_fraction': num(frac, 4), 'delta_mag': num(dm, 4), 'delta_mag_is_limit': limit,
            'dnr': num(dnr(fit, i), 1),
            'mag_before': num(a, 4), 'mag_after': num(b, 4),
            'significance_sigma': num(tr.significance, 1)})
    lab = fit.stars
    if lab is not None:
        matched = lab.events()
    else:
        matched, open_d = [], []
        for k, tr in enumerate(fit.transitions):
            if tr.kind == 'D':
                open_d.append(k)
            elif open_d:
                matched.append((open_d.pop(), k, None))
    pairs = []
    for d, k, star in matched:
        dd, rr = fit.transitions[d], fit.transitions[k]
        dp = depth(fit, d, k, m0)
        pairs.append({'D': d, 'R': k, 'D_utc': utc(dd.time), 'R_utc': utc(rr.time),
                      'mid_utc': utc((dd.time + rr.time) / 2),
                      'duration_s': num(rr.time - dd.time, 4),
                      'duration_sigma_s': num(math.hypot(dd.sigma, rr.sigma), 4),
                      'drop_fraction': num(dp['drop_fraction'], 4), 'delta_mag': num(dp['delta_mag'], 3),
                      'delta_mag_error': num(dp['delta_mag_error'], 3),
                      'baseline_mag': num(dp['baseline_mag'], 3),
                      'baseline_mag_error': num(dp['baseline_mag_error'], 3),
                      'bottom_mag': num(dp['bottom_mag'], 3), 'depth_is_limit': dp['limit'],
                      'dnr': num(dp['dnr'], 1)})
        if star is not None:
            share = lab.shares[star - 1] / lab.baseline if lab.baseline > 0 else float('nan')
            pairs[-1].update({'star': star, 'D_label': lab.labels[d], 'R_label': lab.labels[k],
                              'star_share_of_baseline': num(share, 4),
                              'star_delta_mag': num(-2.5 * math.log10(1 - share), 3)
                              if 0 < share < 1 else None})
    return {'band': band, 'm0': num(m0, 4), 'frame_interval_s': num(fit.dt, 6),
            'noise_flux': num(fit.noise), 'rows_fitted': int(fit.t.size),
            'searched_start_utc': utc(edges[0]), 'searched_end_utc': utc(edges[-1]),
            'levels': levels, 'transitions': transitions, 'events': sorted(pairs, key=lambda p: p['D']),
            **({'star_labels': lab.as_dict()} if lab is not None else {}),
            **({'single_event': fit.single} if getattr(fit, 'single', None) else {}),
            **({'rejected_steps': [{
                'kind': r['kind'], 'utc': utc(r['time']), 'seconds_of_day': num(r['time'], 4),
                'sigma_s': num(r['sigma'], 4), 'change_fraction': num(r['change_fraction'], 4),
                'dnr': num(r['dnr'], 1), 'reasons': list(r['reasons']), 'ramp_s': num(r['ramp_s'], 2),
                'ramp_delta_chi2': num(r['ramp_delta_chi2'], 1), 'transmission': num(r['transmission'], 3),
                'reference_step': ({'ref': r['reference_step']['ref'],
                                    'utc': utc(r['reference_step']['time']),
                                    'change_fraction': num(r['reference_step']['drop'], 4)}
                                   if r.get('reference_step') else None)}
                for r in fit.rejected]} if getattr(fit, 'rejected', None) else {})}
