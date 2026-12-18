"""Exoplanet transits and other long, shallow dips (EXPERIMENTAL): light-curve model, fit, contact
times. Numpy + scipy only, no GUI; the window is transit_viewer.py, the figure transit_plot.py.

Model. A dark disc of radius p (in stellar radii) at a projected distance z from the centre of a
limb-darkened star; the light it blocks is the stellar intensity summed over the overlap, ring by
ring: blocked = sum_k I(r_k) [A(r_k+1) - A(r_k)], A(r) the overlap of the disc with a circle of
radius r (the exact area of two circles). This is Kreidberg's (2015, batman) way of evaluating the
Mandel & Agol (2002) light curve: exact for a uniform star, any limb-darkening law, the error set by
the number of rings (`RINGS`; tested against the closed forms in tests/test_transit.py).

Orbit: circular, t0 (mid-transit), period P, a/R* and the impact parameter b = a cos i. Long
exposures are averaged over sub-steps (Kipping 2010).

Fit: scipy least squares of t0, p, a/R*, b (+ limb darkening, + period when asked) with the baseline
solved linearly at every step (flux = transit x baseline; baseline = polynomial in time, + airmass,
one polynomial per transit when there are several). Errors: the covariance scaled to the residuals,
times the red-noise factor beta of the time-averaging method (Winn et al. 2008); contact times and
durations with errors from samples of that covariance.

Times are in days on any zero (JD, BTJD, days since midnight); the caller converts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Sequence

import numpy as np

RINGS = 200                 # rings over the overlapped part (error ~1e-7 of the flux for Rp/R* <= 0.2)
CHUNK = 4096                # points per vectorised block (memory: CHUNK x RINGS doubles)
LAWS = {'uniform': 0, 'linear': 1, 'quadratic': 2, 'nonlinear': 4}
DEFAULT_LD = {'uniform': (), 'linear': (0.6,), 'quadratic': (0.4, 0.26),
              'nonlinear': (0.5, 0.1, 0.1, -0.1)}
PARAM_NAMES = ('t0', 'rp', 'a', 'b')


# --------------------------------------------------------------------------- geometry

def overlap_area(r, p, z) -> np.ndarray:
    """Area shared by a circle of radius r at the origin and a disc of radius p at distance z.

    Args:
        r (float | array): radius of the circle around the star's centre (stellar radii).
        p (float | array): radius of the occulting disc (stellar radii).
        z (float | array): distance between the centres (stellar radii); broadcast with r and p.

    Returns:
        numpy.ndarray: the overlap area, 0 when apart, pi min(r, p)^2 when one lies inside the other.
    """
    r, p, z = np.broadcast_arrays(np.asarray(r, float), np.asarray(p, float), np.asarray(z, float))
    out = np.zeros(r.shape)
    inside = z <= np.abs(r - p)
    out[inside] = np.pi * np.minimum(r, p)[inside] ** 2
    part = ~inside & (z < r + p) & (r > 0) & (p > 0)
    if np.any(part):
        rr, pp, zz = r[part], p[part], z[part]
        c1 = np.clip((zz ** 2 + rr ** 2 - pp ** 2) / (2 * zz * rr), -1, 1)
        c2 = np.clip((zz ** 2 + pp ** 2 - rr ** 2) / (2 * zz * pp), -1, 1)
        k = np.clip((-zz + rr + pp) * (zz + rr - pp) * (zz - rr + pp) * (zz + rr + pp), 0, None)
        out[part] = rr ** 2 * np.arccos(c1) + pp ** 2 * np.arccos(c2) - 0.5 * np.sqrt(k)
    return out


def intensity(r, u: Sequence[float] = (), law: str = 'quadratic') -> np.ndarray:
    """Stellar surface brightness relative to the centre, I(r) / I(0).

    Args:
        r (float | array): distance from the star's centre in stellar radii (0..1).
        u (sequence of float): limb-darkening coefficients: linear (u,), quadratic (u1, u2),
            nonlinear (c1, c2, c3, c4) of Claret (2000); empty for 'uniform'.
        law (str): 'uniform', 'linear', 'quadratic' or 'nonlinear'.

    Returns:
        numpy.ndarray: I(r) / I(0), 0 outside the star.
    """
    r = np.asarray(r, float)
    mu = np.sqrt(np.clip(1.0 - r ** 2, 0.0, 1.0))
    if law == 'uniform':
        out = np.ones_like(r)
    elif law == 'linear':
        out = 1.0 - u[0] * (1.0 - mu)
    elif law == 'quadratic':
        out = 1.0 - u[0] * (1.0 - mu) - u[1] * (1.0 - mu) ** 2
    elif law == 'nonlinear':
        out = 1.0 - sum(c * (1.0 - mu ** (0.5 * (k + 1))) for k, c in enumerate(u))
    else:
        raise ValueError(f'limb-darkening law {law!r}: use one of {", ".join(LAWS)}')
    return np.where(r <= 1.0, out, 0.0)


def total_flux(u: Sequence[float] = (), law: str = 'quadratic') -> float:
    """The star's whole flux, the integral of I(r) 2 pi r dr over the disc (I(0) = 1).

    Args:
        u (sequence of float): limb-darkening coefficients (see `intensity`).
        law (str): limb-darkening law.

    Returns:
        float: the disc-integrated flux (pi for a uniform star).
    """
    if law == 'uniform':
        return np.pi
    if law == 'linear':
        return np.pi * (1.0 - u[0] / 3.0)
    if law == 'quadratic':
        return np.pi * (1.0 - u[0] / 3.0 - u[1] / 6.0)
    if law == 'nonlinear':
        return np.pi * (1.0 - sum(c * (k + 1) / (k + 5) for k, c in enumerate(u)))
    raise ValueError(f'limb-darkening law {law!r}: use one of {", ".join(LAWS)}')


def occulted_flux(z, p: float, u: Sequence[float] = (0.4, 0.26), law: str = 'quadratic',
                  rings: int = RINGS) -> np.ndarray:
    """Relative flux of a limb-darkened star behind a dark disc (1 = nothing covered).

    Args:
        z (float | array): projected centre distances in stellar radii.
        p (float): disc radius in stellar radii (Rp / R*).
        u (sequence of float): limb-darkening coefficients for `law`.
        law (str): 'uniform', 'linear', 'quadratic' or 'nonlinear'.
        rings (int): rings over the overlapped radii [max(0, z - p), min(1, z + p)].

    Returns:
        numpy.ndarray: flux relative to the uncovered star, same shape as z.
    """
    z = np.atleast_1d(np.abs(np.asarray(z, float)))
    flux = np.ones(z.shape)
    if p <= 0:
        return flux
    hit = np.flatnonzero(z < 1.0 + p)
    if not hit.size:
        return flux
    f0 = total_flux(u, law)
    if law == 'uniform':                       # exact: the overlap with the star's disc
        flux[hit] = 1.0 - overlap_area(1.0, p, z[hit]) / f0
        return flux
    s = np.linspace(0.0, 1.0, rings + 1)
    for k in range(0, hit.size, CHUNK):
        idx = hit[k:k + CHUNK]
        zz = z[idx][:, None]
        lo = np.clip(zz - p, 0.0, 1.0)
        hi = np.clip(zz + p, 0.0, 1.0)
        # ring edges denser towards the limb (r = hi - (hi - lo)(1 - s)^2 near r = 1), where mu changes fast
        edges = lo + (hi - lo) * (1.0 - (1.0 - s[None, :]) ** 2)
        area = overlap_area(edges, p, zz)
        mid = 0.5 * (edges[:, 1:] + edges[:, :-1])
        blocked = np.sum(intensity(mid, u, law) * np.diff(area, axis=1), axis=1)
        flux[idx] = 1.0 - blocked / f0
    return flux


def separation(t, t0: float, period: float, a: float, b: float) -> np.ndarray:
    """Projected planet-star distance on a circular orbit, in stellar radii.

    Args:
        t (array): times in days.
        t0 (float): a mid-transit time in days.
        period (float): orbital period in days.
        a (float): semi-major axis in stellar radii (a / R*).
        b (float): impact parameter (a cos i) in stellar radii.

    Returns:
        numpy.ndarray: z per time; behind the star (secondary eclipse half) set to 1e3.
    """
    phase = 2.0 * np.pi * (np.asarray(t, float) - t0) / period
    x = a * np.sin(phase)
    y = b * np.cos(phase)
    return np.where(np.cos(phase) > 0, np.hypot(x, y), 1e3)


@dataclass
class TransitParams:
    """One transit model's parameters (times in days).

    Attributes:
        t0 (float): mid-transit time.
        period (float): orbital period.
        rp (float): planet radius in stellar radii (Rp / R*).
        a (float): semi-major axis in stellar radii (a / R*).
        b (float): impact parameter in stellar radii.
        u (tuple): limb-darkening coefficients of `law`.
        law (str): limb-darkening law.
    """
    t0: float
    period: float
    rp: float
    a: float
    b: float
    u: tuple = DEFAULT_LD['quadratic']
    law: str = 'quadratic'

    @property
    def inclination(self) -> float:
        """Orbital inclination in degrees (90 = edge on).

        Returns:
            float: arccos(b / a) in degrees.
        """
        return float(np.degrees(np.arccos(np.clip(self.b / self.a, -1, 1))))


def light_curve(t, params: TransitParams, exposure: float = 0.0, supersample: int = 1,
                rings: int = RINGS) -> np.ndarray:
    """Model flux of the transit (1 out of transit), averaged over each exposure.

    Args:
        t (array): mid-exposure times in days.
        params (TransitParams): the model.
        exposure (float): exposure length in days; 0 = instantaneous.
        supersample (int): sub-steps per exposure (Kipping 2010); 1 = none.
        rings (int): rings of the occultation sum (`occulted_flux`).

    Returns:
        numpy.ndarray: relative flux per time.
    """
    t = np.asarray(t, float)
    n = max(1, int(supersample)) if exposure > 0 else 1
    offs = ((np.arange(n) + 0.5) / n - 0.5) * exposure if n > 1 else np.zeros(1)
    tt = (t[:, None] + offs[None, :]).ravel()
    z = separation(tt, params.t0, params.period, params.a, params.b)
    f = occulted_flux(z, params.rp, params.u, params.law, rings)
    return f.reshape(t.size, n).mean(axis=1)


def contact_times(params: TransitParams) -> dict:
    """Contact times T1..T4 and durations of a circular-orbit transit (Seager & Mallen-Ornelas 2003).

    Args:
        params (TransitParams): the model.

    Returns:
        dict: 'T1'..'T4' (days, NaN when there is no such contact: T2 / T3 of a grazing transit),
        'T14' total and 'T23' flat-bottom duration (days), 'depth' (rp^2, the uniform-star depth).
    """
    a, b, p, per = params.a, params.b, params.rp, params.period
    sin_i = np.sqrt(max(1e-12, 1.0 - (b / a) ** 2))

    def dur(x):
        arg = (x ** 2 - b ** 2)
        if arg <= 0:
            return float('nan')
        return per / np.pi * float(np.arcsin(min(1.0, np.sqrt(arg) / (a * sin_i))))
    t14, t23 = dur(1.0 + p), dur(1.0 - p)
    return {'T1': params.t0 - t14 / 2, 'T2': params.t0 - t23 / 2, 'T3': params.t0 + t23 / 2,
            'T4': params.t0 + t14 / 2, 'T14': t14, 'T23': t23, 'depth': p ** 2}


# --------------------------------------------------------------------------- baseline

def baseline_matrix(t, order: int = 1, groups=None, extra: Optional[dict] = None) -> tuple:
    """Design matrix of the baseline: a polynomial in time per group, plus extra columns.

    Args:
        t (array): times in days.
        order (int): polynomial order (0 = a constant level per group).
        groups (array of int | None): group (transit) number per point; None = one group.
        extra (dict | None): {name: values per point} added as columns centred on their mean
            (e.g. {'airmass': X}), shared by all groups.

    Returns:
        tuple[numpy.ndarray, list[str]]: (matrix of shape (n, columns), column names).
    """
    t = np.asarray(t, float)
    g = np.zeros(t.size, int) if groups is None else np.asarray(groups, int)
    cols, names = [], []
    for k in np.unique(g):
        m = g == k
        lo, hi = t[m].min(), t[m].max()
        tau = np.zeros(t.size)
        tau[m] = 2.0 * (t[m] - lo) / (hi - lo) - 1.0 if hi > lo else 0.0
        for j in range(int(order) + 1):
            c = np.zeros(t.size)
            c[m] = tau[m] ** j
            cols.append(c)
            names.append(f'g{k}_t{j}')
    for name, v in (extra or {}).items():
        v = np.asarray(v, float)
        cols.append(v - np.nanmean(v))
        names.append(name)
    return np.column_stack(cols), names


# --------------------------------------------------------------------------- fit

@dataclass
class TransitFit:
    """Result of `fit`.

    Attributes:
        params (TransitParams): best model.
        errors (dict): 1-sigma errors of the fitted parameters (days for t0 / period), red noise
            included (x beta).
        fitted (list[str]): names of the fitted parameters.
        cov (numpy.ndarray): their covariance (scaled, x beta^2), in the order of `fitted`.
        contacts (dict): `contact_times` of the best model plus '<name>_err' 1-sigma errors.
        t, flux, err (numpy.ndarray): the points used (days, relative flux, 1-sigma).
        model (numpy.ndarray): transit x baseline at t.
        transit (numpy.ndarray): the transit alone at t (1 outside).
        baseline (numpy.ndarray): the baseline at t.
        baseline_names (list[str]): the baseline's columns; baseline_coeffs their values.
        rms (float): residual scatter (relative flux).
        beta (float): red-noise factor (>= 1).
        chi2_red (float): reduced chi^2 with the given errors (1 when they were estimated).
        exposure (float): exposure in days used in the model; supersample its sub-steps.
        groups (numpy.ndarray): transit number per point.
        success (bool), message (str): the optimiser's outcome.
    """
    params: TransitParams
    errors: dict
    fitted: list
    cov: np.ndarray
    contacts: dict
    t: np.ndarray
    flux: np.ndarray
    err: np.ndarray
    model: np.ndarray
    transit: np.ndarray
    baseline: np.ndarray
    baseline_names: list
    baseline_coeffs: np.ndarray
    rms: float
    beta: float
    chi2_red: float
    exposure: float = 0.0
    supersample: int = 1
    groups: np.ndarray = field(default_factory=lambda: np.zeros(0, int))
    success: bool = True
    message: str = ''

    @property
    def depth(self) -> float:
        """Observed depth of the transit model at mid-transit (limb darkening included).

        Returns:
            float: 1 - model flux at t0.
        """
        p = self.params
        return float(1.0 - light_curve(np.array([p.t0]), p)[0])

    def as_dict(self) -> dict:
        """JSON-ready summary (no arrays).

        Returns:
            dict: parameters, errors, contacts, depth, rms, beta, chi2, the fit's settings.
        """
        p = self.params
        return {'t0': p.t0, 'period': p.period, 'rp': p.rp, 'a': p.a, 'b': p.b,
                'inclination_deg': p.inclination, 'limb_darkening': {'law': p.law, 'u': list(p.u)},
                'fitted': list(self.fitted), 'errors': dict(self.errors),
                'contacts': dict(self.contacts), 'depth': self.depth, 'rp2': p.rp ** 2,
                'rms': self.rms, 'beta': self.beta, 'chi2_red': self.chi2_red, 'points': int(self.t.size),
                'transits': int(np.unique(self.groups).size) if self.groups.size else 1,
                'baseline': dict(zip(self.baseline_names, map(float, self.baseline_coeffs))),
                'exposure_days': self.exposure, 'supersample': self.supersample,
                'success': self.success, 'message': self.message}


def _running_median(y, n: int) -> np.ndarray:
    """Running median over n points (edges repeat the end values).

    Args:
        y (numpy.ndarray): values.
        n (int): window length in points.

    Returns:
        numpy.ndarray: the smoothed values (a copy when n <= 1 or y is shorter than n).
    """
    n = max(1, int(n))
    if n == 1 or y.size <= n:
        return y.copy()
    from scipy.ndimage import median_filter
    return median_filter(y, size=n, mode='nearest')


def initial_guess(t, flux, period: Optional[float] = None) -> dict:
    """Rough transit parameters from the data: deepest stretch of the smoothed curve.

    Args:
        t (array): times in days.
        flux (array): relative flux.
        period (float | None): orbital period in days, if known (sets a / R* from the duration).

    Returns:
        dict: 't0', 'rp', 'a', 'b', 'period', 'duration' (days) as starting values.
    """
    t, flux = np.asarray(t, float), np.asarray(flux, float)
    o = np.argsort(t)
    t, flux = t[o], flux[o]
    if period is not None and t[-1] - t[0] > period:   # several transits: fold on the period
        return _folded_guess(t, flux, float(period))
    sm = _running_median(flux, max(3, t.size // 60))
    level = np.nanmedian(np.concatenate([sm[: max(1, sm.size // 6)], sm[-max(1, sm.size // 6):]]))
    i = int(np.nanargmin(sm))
    depth = max(1e-4, 1.0 - sm[i] / level)
    half = sm < level * (1.0 - depth / 2)
    lo = i
    while lo > 0 and half[lo - 1]:
        lo -= 1
    hi = i
    while hi < t.size - 1 and half[hi + 1]:
        hi += 1
    t0 = 0.5 * (t[lo] + t[hi])
    duration = max(t[hi] - t[lo], 3 * float(np.median(np.diff(t))) if t.size > 1 else 0.01)
    rp = float(np.sqrt(depth))
    per = float(period) if period else 3.0
    b = 0.3
    s = np.sin(np.pi * min(duration, per / 4) / per)
    a = float(np.clip(np.sqrt((1 + rp) ** 2 - b ** 2) / s if s > 0 else 10.0, 1.5, 300.0))
    return {'t0': t0, 'rp': rp, 'a': a, 'b': b, 'period': per, 'duration': duration}


def _folded_guess(t, flux, period: float, bins: int = 400) -> dict:
    """Starting values from data spanning several transits: the deepest stretch of the curve
    folded on the period (binned medians, then the run of bins below half that depth).

    Args:
        t (array): sorted times in days.
        flux (array): relative flux.
        period (float): orbital period in days.
        bins (int): phase bins.

    Returns:
        dict: 't0', 'rp', 'a', 'b', 'period', 'duration' as in `initial_guess`.
    """
    phase = ((t - t[0]) / period) % 1.0
    k = np.minimum((phase * bins).astype(int), bins - 1)
    med = np.full(bins, np.nan)
    for j in np.unique(k):
        med[j] = np.median(flux[k == j])
    level = np.nanmedian(med)
    filled = np.where(np.isfinite(med), med, level)
    sm = np.convolve(np.concatenate([filled[-2:], filled, filled[:2]]), np.ones(3) / 3, 'valid')[1:-1]
    i = int(np.argmin(sm))
    depth = max(1e-4, 1.0 - sm[i] / level)
    below = sm < level * (1.0 - depth / 2)
    lo = hi = 0
    while lo < bins // 2 and below[(i - lo - 1) % bins]:
        lo += 1
    while hi < bins // 2 and below[(i + hi + 1) % bins]:
        hi += 1
    centre = (i + (hi - lo) / 2 + 0.5) / bins
    duration = max((lo + hi + 1) / bins * period, 2 * period / bins)
    t0 = t[0] + centre * period
    t0 += np.round((np.median(t) - t0) / period) * period      # the transit nearest the middle
    rp = float(np.sqrt(depth))
    b = 0.3
    s = np.sin(np.pi * min(duration, period / 4) / period)
    a = float(np.clip(np.sqrt((1 + rp) ** 2 - b ** 2) / s if s > 0 else 10.0, 1.5, 300.0))
    return {'t0': float(t0), 'rp': rp, 'a': a, 'b': b, 'period': period, 'duration': duration}


def transit_groups(t, t0: float, period: float, duration: float, window: float = 3.0) -> np.ndarray:
    """Transit number of each point when the data span several transits; -1 = far from any.

    Args:
        t (array): times in days.
        t0 (float): a mid-transit time.
        period (float): orbital period in days.
        duration (float): transit duration in days (T14, roughly).
        window (float): keep points within window x duration of a mid-transit.

    Returns:
        numpy.ndarray: int per point: transit number counted from 0 at the first transit in the
        data, or -1 outside every window.
    """
    epoch = np.round((np.asarray(t, float) - t0) / period).astype(int)
    near = np.abs(np.asarray(t, float) - (t0 + epoch * period)) <= window * duration
    if not np.any(near):
        return np.full(epoch.shape, -1)
    return np.where(near, epoch - epoch[near].min(), -1)


def red_noise_beta(t, resid, duration_min: float, duration_max: float) -> float:
    """Red-noise factor of the time-averaging method (Winn et al. 2008): how much more the
    binned residuals scatter than white noise would.

    Args:
        t (array): times in days (sorted).
        resid (array): residuals of the fit.
        duration_min (float): shortest bin in days (e.g. a third of the ingress).
        duration_max (float): longest bin in days (e.g. the ingress).

    Returns:
        float: beta >= 1 (the median over bin sizes); 1 when there are too few points.
    """
    resid = np.asarray(resid, float)
    if resid.size < 20:
        return 1.0
    dt = float(np.median(np.diff(t)))
    s1 = float(np.std(resid))
    if not (dt > 0 and s1 > 0):
        return 1.0
    betas = []
    for n in np.unique(np.clip(np.round(np.geomspace(max(duration_min, 2 * dt),
                                                       max(duration_max, 3 * dt), 8) / dt),
                               2, resid.size // 4).astype(int)):
        m = resid.size // n
        if m < 4:
            continue
        sn = float(np.std(resid[: m * n].reshape(m, n).mean(axis=1)))
        expect = s1 / np.sqrt(n) * np.sqrt(m / (m - 1.0))
        betas.append(sn / expect)
    return float(max(1.0, np.median(betas))) if betas else 1.0


def fit(t, flux, err=None, period: Optional[float] = None, *, exposure: float = 0.0,
        supersample: Optional[int] = None, law: str = 'quadratic', u: Optional[Sequence[float]] = None,
        fit_ld: bool = False, fit_period: bool = False, baseline_order: int = 1,
        airmass=None, guess: Optional[dict] = None, window: float = 3.0,
        rings: int = RINGS) -> TransitFit:
    """Fit a transit model times a baseline to a light curve.

    Args:
        t (array): mid-exposure times in days.
        flux (array): relative flux (any scale: the baseline takes the level).
        err (array | None): 1-sigma per point; None estimates one value from the residuals.
        period (float | None): orbital period in days; None: 3 d (a single transit cannot tell
            the period; a / R* then belongs to that period, the shape and times do not depend on it).
        exposure (float): exposure length in days (the model is averaged over it).
        supersample (int | None): sub-steps per exposure; None: enough for ~1 minute steps.
        law (str): limb-darkening law ('uniform', 'linear', 'quadratic', 'nonlinear').
        u (sequence | None): its coefficients; None: DEFAULT_LD[law].
        fit_ld (bool): fit the coefficients too (linear / quadratic only).
        fit_period (bool): fit the period (needs several transits).
        baseline_order (int): polynomial order of the baseline in time, per transit.
        airmass (array | None): airmass per point, added to the baseline as a linear term.
        guess (dict | None): starting values ('t0', 'rp', 'a', 'b'); None: `initial_guess`.
        window (float): with several transits, points within window x duration of each are used.
        rings (int): rings of the occultation sum.

    Returns:
        TransitFit: the best model, errors, contact times, model curves.

    Raises:
        ValueError: fewer than 10 usable points, or fit_ld with a law that has no 1-2 coefficients.
    """
    from scipy.optimize import least_squares

    t = np.asarray(t, float)
    flux = np.asarray(flux, float)
    e = None if err is None else np.asarray(err, float)
    ok = np.isfinite(t) & np.isfinite(flux)
    if e is not None:
        ok &= np.isfinite(e) & (e > 0)
    am = None if airmass is None else np.asarray(airmass, float)
    if am is not None:
        ok &= np.isfinite(am)
    o = np.argsort(t[ok])
    t, flux = t[ok][o], flux[ok][o]
    e = None if e is None else e[ok][o]
    am = None if am is None else am[ok][o]
    if t.size < 10:
        raise ValueError(f'{t.size} usable points: too few for a transit fit')
    tref = float(np.median(t))                 # fitted on t - tref: steps and precision fine for JD too
    t = t - tref
    scale = float(np.nanmedian(flux))
    flux = flux / scale
    e = None if e is None else e / scale
    g0 = initial_guess(t, flux, period)
    if guess:
        g0.update({k: v for k, v in guess.items() if v is not None})
        if guess.get('t0') is not None:
            g0['t0'] = float(guess['t0']) - tref
    per = float(period) if period else g0['period']
    groups = np.zeros(t.size, int)
    if t[-1] - t[0] > per:                     # several transits: windows around each, own baselines
        groups = transit_groups(t, g0['t0'], per, g0['duration'], window)
        keep = groups >= 0
        t, flux, groups = t[keep], flux[keep], groups[keep]
        e = None if e is None else e[keep]
        am = None if am is None else am[keep]
        if t.size < 10:
            raise ValueError('too few points near the transits')
    law = law if law in LAWS else 'quadratic'
    u0 = tuple(DEFAULT_LD[law] if u is None else u)
    if fit_ld and law not in ('linear', 'quadratic'):
        raise ValueError('fit_ld: only the linear and quadratic laws')
    dt = float(np.median(np.diff(t))) if t.size > 1 else 0.0
    if supersample is None:
        supersample = int(np.clip(np.ceil(exposure / (1.0 / 1440)), 1, 15)) if exposure > 0 else 1
    B, bnames = baseline_matrix(t, baseline_order, groups, {'airmass': am} if am is not None else None)
    w = np.ones(t.size) if e is None else 1.0 / e

    names = list(PARAM_NAMES) + (['u%d' % (k + 1) for k in range(len(u0))] if fit_ld else []) \
        + (['period'] if fit_period else [])
    x0 = [g0['t0'], g0['rp'], g0['a'], g0['b']] + (list(u0) if fit_ld else []) + ([per] if fit_period else [])
    span = t[-1] - t[0]
    lo = [t[0] - 0.1 * span, 1e-3, 1.2, 0.0] + ([-0.5] * len(u0) if fit_ld else []) \
        + ([per * 0.9] if fit_period else [])
    hi = [t[-1] + 0.1 * span, 0.6, 500.0, 1.6] + ([1.5] * len(u0) if fit_ld else []) \
        + ([per * 1.1] if fit_period else [])
    x0 = np.clip(x0, np.array(lo) + 1e-9, np.array(hi) - 1e-9)

    def params_of(x) -> TransitParams:
        """TransitParams of a parameter vector."""
        k = 4
        uu = u0
        if fit_ld:
            uu = tuple(x[k:k + len(u0)])
            k += len(u0)
        pp = x[k] if fit_period else per
        return TransitParams(t0=x[0], period=pp, rp=x[1], a=x[2], b=x[3], u=uu, law=law)

    def solve(x):
        """(transit, baseline coefficients, model) of a parameter vector."""
        tr = light_curve(t, params_of(x), exposure, supersample, rings)
        A = B * tr[:, None]
        c, *_ = np.linalg.lstsq(A * w[:, None], flux * w, rcond=None)
        return tr, c, A @ c

    def resid(x):
        """Weighted residuals."""
        return (flux - solve(x)[2]) * w

    res = least_squares(resid, x0, bounds=(lo, hi), x_scale='jac', diff_step=1e-6)
    tr, c, model = solve(res.x)
    # the optimiser's last Jacobian can be stale (stopped on the step size): central differences here
    typical = [max(g0['duration'], 10 * dt), 0.01, 1.0, 0.1] + ([0.1] * len(u0) if fit_ld else []) \
        + ([per * 1e-3] if fit_period else [])
    jac = np.empty((t.size, len(names)))
    for k in range(len(names)):
        h = np.zeros(len(names))
        h[k] = 1e-4 * max(abs(res.x[k]) if k else 0.0, typical[k])
        jac[:, k] = (resid(res.x + h) - resid(res.x - h)) / (2 * h[k])
    r = flux - model
    rms = float(np.std(r))
    dof = max(1, t.size - len(names) - B.shape[1])
    if e is None:
        e = np.full(t.size, rms)
        chi2_red = 1.0
        jac = jac / rms
    else:
        chi2_red = float(np.sum((r / e) ** 2) / dof)
    try:
        cov = np.linalg.pinv(jac.T @ jac) * max(1.0, chi2_red)
    except np.linalg.LinAlgError:
        cov = np.full((len(names), len(names)), np.nan)
    xbest = res.x.copy()
    xbest[0] += tref
    best = params_of(xbest)
    con = contact_times(best)
    ingress = (con['T14'] - con['T23']) / 2 if np.isfinite(con['T23']) else con['T14'] / 4
    beta = red_noise_beta(t, r, max(dt, ingress / 3), max(2 * dt, ingress)) if np.isfinite(ingress) else 1.0
    cov = cov * beta ** 2
    errors = {n: float(np.sqrt(max(0.0, cov[k, k]))) for k, n in enumerate(names)}
    con = {**con, **_contact_errors(xbest, cov, params_of)}
    return TransitFit(params=best, errors=errors, fitted=names, cov=cov, contacts=con, t=t + tref, flux=flux,
                      err=e, model=model, transit=tr, baseline=B @ c, baseline_names=bnames,
                      baseline_coeffs=c, rms=rms, beta=beta, chi2_red=chi2_red, exposure=exposure,
                      supersample=int(supersample), groups=groups, success=bool(res.success),
                      message=str(res.message))


def _contact_errors(x, cov, params_of, samples: int = 2000) -> dict:
    """1-sigma errors of the contact times and durations from samples of the covariance.

    Args:
        x (array): best parameter vector.
        cov (array): its covariance.
        params_of (callable): parameter vector -> TransitParams.
        samples (int): number of draws.

    Returns:
        dict: '<T1..T4, T14, T23, depth>_err' in days (depth: relative flux); NaN when undefined.
    """
    out = {}
    if not np.all(np.isfinite(cov)):
        return out
    rng = np.random.default_rng(1)
    draws = rng.multivariate_normal(x, cov, size=samples, check_valid='ignore')
    rows = []
    for d in draws:
        if d[1] <= 0 or d[2] <= 1 or d[3] < 0:
            continue
        rows.append(contact_times(params_of(d)))
    for key in ('T1', 'T2', 'T3', 'T4', 'T14', 'T23', 'depth'):
        v = np.array([r[key] for r in rows], float)
        v = v[np.isfinite(v)]
        out[key + '_err'] = float(np.std(v)) if v.size > 10 else float('nan')
    return out


# --------------------------------------------------------------------------- times

def bjd_tdb(jd_utc, ra_deg: float, dec_deg: float, site: Optional[dict] = None) -> np.ndarray:
    """Barycentric Julian Date (TDB) of UTC Julian dates, as exoplanet databases want them.

    Args:
        jd_utc (float | array): Julian dates in UTC.
        ra_deg (float): the star's right ascension (ICRS, degrees).
        dec_deg (float): its declination (degrees).
        site (dict | None): {'lat', 'lon' (degrees, east +), 'alt' (m)}; None: the geocentre.

    Returns:
        numpy.ndarray: BJD_TDB per date.
    """
    import astropy.units as un
    from astropy.coordinates import EarthLocation, SkyCoord
    from astropy.time import Time
    loc = (EarthLocation.from_geodetic(site['lon'] * un.deg, site['lat'] * un.deg,
                                       float(site.get('alt', site.get('alt_m', 0.0))) * un.m) if site else
           EarthLocation.from_geocentric(0, 0, 0, unit=un.m))
    tm = Time(np.atleast_1d(np.asarray(jd_utc, float)), format='jd', scale='utc', location=loc)
    ltt = tm.light_travel_time(SkyCoord(ra_deg * un.deg, dec_deg * un.deg), 'barycentric')
    return (tm.tdb + ltt).jd


def airmass(jd_utc, ra_deg: float, dec_deg: float, site: dict) -> np.ndarray:
    """Airmass of a star over a site (astropy's AltAz, no refraction; sec z of the true altitude).

    Args:
        jd_utc (float | array): Julian dates in UTC.
        ra_deg (float): right ascension (ICRS, degrees).
        dec_deg (float): declination (degrees).
        site (dict): {'lat', 'lon' (degrees, east +), 'alt' (m)}.

    Returns:
        numpy.ndarray: airmass per date (NaN below the horizon).
    """
    import astropy.units as un
    from astropy.coordinates import AltAz, EarthLocation, SkyCoord
    from astropy.time import Time
    loc = EarthLocation.from_geodetic(site['lon'] * un.deg, site['lat'] * un.deg,
                                      float(site.get('alt', site.get('alt_m', 0.0))) * un.m)
    tm = Time(np.atleast_1d(np.asarray(jd_utc, float)), format='jd', scale='utc')
    alt = SkyCoord(ra_deg * un.deg, dec_deg * un.deg).transform_to(AltAz(obstime=tm, location=loc)).alt.deg
    return np.where(alt > 0, 1.0 / np.sin(np.radians(np.clip(alt, 1e-3, 90))), np.nan)
