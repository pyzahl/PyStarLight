"""Global tracking with peak fits, and sub-pixel aperture photometry.

NEW CODE (not from PyMovie). Aperture roles:

    target     the star being occulted (one)
    reference  comparison stars (any number); used for normalisation
    check      measured and tracked like a reference, but not used for normalisation
    sky        star-free regions; their robust mean is the global background

Each frame:
 1. every star aperture (target and references) gets a 2-D Gaussian peak fit near
    where the previous frame's transform predicts it;
 2. one rigid transform (shift, optionally rotation) is fitted to all good peaks,
    weighted by their positional precision, with outlier rejection;
 3. every aperture, including sky and the target, is placed by that transform. A
    star that fades (the target during the event) or is hit by a cosmic ray does not
    move its aperture: the other stars carry it;
 4. photometry: sum inside a circle of the given radius with exact sub-pixel
    weights, minus the local (or sky) background per pixel; or (photometry='optimal')
    Naylor's optimal extraction: pixels weighted by the star profile (a circular Gaussian
    of the frame's seeing) at the tracked position.

    lc = analyze_global(movie, apertures)        # apertures with .role set
    flux = lc.normalized()                       # target / smoothed sum of references
"""

from __future__ import annotations

import math
import threading
from collections import deque
from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np
from scipy.ndimage import median_filter
from scipy.optimize import least_squares
from scipy.signal import savgol_filter
from scipy.special import erf

from .movie import MovieReader
from .photometry import robust_mean_std
from .pipeline import LightCurves
from .tracking import Aperture

STAR_ROLES = ('target', 'reference', 'check')


# --------------------------------------------------------------------------- peak fit

@dataclass
class PeakFit:
    x: float          # image coordinates (column)
    y: float          # (row)
    sigma: float      # Gaussian sigma, px (FWHM = 2.3548 sigma)
    amp: float        # peak above background
    bkg: float
    snr: float        # peak / residual rms
    ok: bool

    @property
    def fwhm(self) -> float:
        """Full width at half maximum of the fitted Gaussian.

        Returns:
            float: 2.3548 x sigma in px.
        """
        return 2.3548 * self.sigma

    @property
    def weight(self) -> float:
        """1 / position variance up to a constant. All stars share the PSF, so snr^2 (capped, so one
        bright star cannot dominate).

        Returns:
            float: min(snr, 100)^2 for a good fit, else 0.
        """
        return min(self.snr, 100.0) ** 2 if self.ok else 0.0


def _gauss(p, xx, yy):
    """Circular Gaussian plus constant.

    Args:
        p (sequence): (x0, y0, sigma, amplitude, background).
        xx (numpy.ndarray): pixel columns.
        yy (numpy.ndarray): pixel rows.

    Returns:
        numpy.ndarray: model values, shape of xx.
    """
    x0, y0, s, a, b = p
    return b + a * np.exp(-((xx - x0) ** 2 + (yy - y0) ** 2) / (2 * s * s))


def _gauss_jac(p, xx, yy):
    """Jacobian of _gauss, analytic, so least_squares needs no finite differences (half the fit time).

    Args:
        p (sequence): (x0, y0, sigma, amplitude, background).
        xx (numpy.ndarray): pixel columns.
        yy (numpy.ndarray): pixel rows.

    Returns:
        numpy.ndarray: (pixels ravelled, 5) derivatives by x0, y0, sigma, amplitude, background.
    """
    x0, y0, s, a, b = p
    dx, dy = (xx - x0).ravel(), (yy - y0).ravel()
    q = dx * dx + dy * dy
    e = np.exp(-q / (2 * s * s))
    ae = a * e / (s * s)
    return np.column_stack([ae * dx, ae * dy, ae * q / s, e, np.ones_like(e)])


def fit_peak(image: np.ndarray, x: float, y: float, search: float = 15, half: int = 7,
             min_snr: float = 5.0, calibration=None,
             sigma_range: Optional[tuple[float, float]] = None) -> PeakFit:
    """Find the brightest star within `search` px of (x, y) and fit a circular Gaussian plus constant
    background on a (2*half+1)^2 cut-out around it.

    Math slides: alignment.

    Args:
        image (numpy.ndarray): the frame.
        x (float): predicted column.
        y (float): predicted row.
        search (float): search radius in px (median-filtered maximum).
        half (int): half size of the fitted cut-out.
        min_snr (float): smallest peak / residual rms for a good fit.
        calibration (Calibration | None): dark / flat applied to the cut-outs.
        sigma_range (tuple[float, float] | None): accept only fits whose sigma lies in this range
            (px). With the known PSF width this rejects noise spikes and cosmic rays, which fit as
            very narrow peaks.

    Returns:
        PeakFit: centre, sigma, amplitude, background, SNR and ok (False: no usable fit).
    """
    h, w = image.shape
    xs0, xs1 = max(0, int(x - search)), min(w, int(x + search) + 1)
    ys0, ys1 = max(0, int(y - search)), min(h, int(y + search) + 1)
    win = image[ys0:ys1, xs0:xs1].astype(np.float64)
    if calibration is not None:
        win = calibration.apply_roi(win, xs0, ys0)
    if win.size == 0:
        return PeakFit(x, y, 0, 0, 0, 0, False)
    sm = median_filter(win, 3)                         # hot pixels and cosmic rays out
    py, px = np.unravel_index(np.argmax(sm), sm.shape)
    px += xs0
    py += ys0

    cx0, cx1 = max(0, px - half), min(w, px + half + 1)
    cy0, cy1 = max(0, py - half), min(h, py + half + 1)
    cut = image[cy0:cy1, cx0:cx1].astype(np.float64)
    if calibration is not None:
        cut = calibration.apply_roi(cut, cx0, cy0)
    yy, xx = np.mgrid[cy0:cy1, cx0:cx1]
    b0 = float(np.median(cut))
    a0 = float(cut.max() - b0)
    if a0 <= 0:
        return PeakFit(float(px), float(py), 0, 0, b0, 0, False)
    p0 = [px, py, 1.5, a0, b0]
    lo = [cx0 - 0.5, cy0 - 0.5, 0.3, 0, -np.inf]
    hi = [cx1 - 0.5, cy1 - 0.5, float(half), np.inf, np.inf]
    try:
        r = least_squares(lambda p: (_gauss(p, xx, yy) - cut).ravel(), p0, bounds=(lo, hi),
                          jac=lambda p: _gauss_jac(p, xx, yy), x_scale=[1, 1, 1, a0, max(abs(b0), 1)])
    except ValueError:
        return PeakFit(float(px), float(py), 0, 0, b0, 0, False)
    x0, y0, s, a, b = r.x
    noise = float(np.std(r.fun)) or 1e-9
    snr = a / noise
    smin, smax = sigma_range or (0.3, half * 0.9)
    ok = bool(r.success and snr >= min_snr and smin < s < min(smax, half * 0.9))
    return PeakFit(float(x0), float(y0), float(s), float(a), float(b), float(snr), ok)


def _gauss_xy(p, xx, yy):
    """Axis-aligned elliptical Gaussian plus constant.

    Args:
        p (sequence): (x0, y0, sigma_x, sigma_y, amplitude, background).
        xx (numpy.ndarray): pixel columns.
        yy (numpy.ndarray): pixel rows.

    Returns:
        numpy.ndarray: model values, shape of xx.
    """
    x0, y0, sx, sy, a, b = p
    return b + a * np.exp(-(((xx - x0) / sx) ** 2 + ((yy - y0) / sy) ** 2) / 2)


def _gauss_xy_jac(p, xx, yy):
    """Jacobian of _gauss_xy, analytic.

    Args:
        p (sequence): (x0, y0, sigma_x, sigma_y, amplitude, background).
        xx (numpy.ndarray): pixel columns.
        yy (numpy.ndarray): pixel rows.

    Returns:
        numpy.ndarray: (pixels ravelled, 6) derivatives in the order of p.
    """
    x0, y0, sx, sy, a, b = p
    ux, uy = ((xx - x0) / sx).ravel(), ((yy - y0) / sy).ravel()
    e = np.exp(-(ux * ux + uy * uy) / 2)
    ae = a * e
    return np.column_stack([ae * ux / sx, ae * uy / sy, ae * ux * ux / sx, ae * uy * uy / sy, e,
                            np.ones_like(e)])


def savgol_2d(img: np.ndarray, window: int = 5, order: int = 2) -> np.ndarray:
    """Separable 2-D Savitzky-Golay smoothing: rows, then columns. The window is cut to the image size
    (odd) and the order to below the window.

    Args:
        img (numpy.ndarray): the image.
        window (int): window length in px.
        order (int): polynomial order.

    Returns:
        numpy.ndarray: the smoothed image (img itself when the window would be under 3).
    """
    w = min(window, *img.shape)
    w -= 1 - w % 2
    if w < 3:
        return img
    o = min(order, w - 1)
    out = savgol_filter(img, w, o, axis=1)
    return savgol_filter(out, w, o, axis=0)


def fit_peak_savgol(image: np.ndarray, x: float, y: float, search: float = 15, half: int = 7,
                    min_snr: float = 5.0, calibration=None,
                    sigma_range: Optional[tuple[float, float]] = None,
                    window: int = 5, order: int = 2) -> PeakFit:
    """Alternative to fit_peak: the cut-out is smoothed with a 2-D Savitzky-Golay filter, then fitted
    with an axis-aligned Gaussian (sigma_x, sigma_y) plus constant. The centre is the fitted
    model's. Same star search as fit_peak; PeakFit.sigma is sqrt(sx * sy).

    The SNR uses the residuals against the unsmoothed cut-out, so it stays comparable with fit_peak
    (residuals of the smoothed data would understate the noise).

    Args:
        image (numpy.ndarray): the frame.
        x (float): predicted column.
        y (float): predicted row.
        search (float): search radius in px.
        half (int): half size of the fitted cut-out.
        min_snr (float): smallest SNR for a good fit.
        calibration (Calibration | None): dark / flat applied to the cut-outs.
        sigma_range (tuple[float, float] | None): accepted sigma range in px.
        window (int): Savitzky-Golay window in px.
        order (int): Savitzky-Golay order.

    Returns:
        PeakFit: as fit_peak.
    """
    h, w = image.shape
    xs0, xs1 = max(0, int(x - search)), min(w, int(x + search) + 1)
    ys0, ys1 = max(0, int(y - search)), min(h, int(y + search) + 1)
    win = image[ys0:ys1, xs0:xs1].astype(np.float64)
    if calibration is not None:
        win = calibration.apply_roi(win, xs0, ys0)
    if win.size == 0:
        return PeakFit(x, y, 0, 0, 0, 0, False)
    sm = median_filter(win, 3)                         # hot pixels and cosmic rays out
    py, px = np.unravel_index(np.argmax(sm), sm.shape)
    px += xs0
    py += ys0

    cx0, cx1 = max(0, px - half), min(w, px + half + 1)
    cy0, cy1 = max(0, py - half), min(h, py + half + 1)
    cut = image[cy0:cy1, cx0:cx1].astype(np.float64)
    if calibration is not None:
        cut = calibration.apply_roi(cut, cx0, cy0)
    smooth = savgol_2d(cut, window, order)
    yy, xx = np.mgrid[cy0:cy1, cx0:cx1]
    b0 = float(np.median(smooth))
    a0 = float(smooth.max() - b0)
    if a0 <= 0:
        return PeakFit(float(px), float(py), 0, 0, b0, 0, False)
    p0 = [px, py, 1.5, 1.5, a0, b0]
    lo = [cx0 - 0.5, cy0 - 0.5, 0.3, 0.3, 0, -np.inf]
    hi = [cx1 - 0.5, cy1 - 0.5, float(half), float(half), np.inf, np.inf]
    try:
        r = least_squares(lambda p: (_gauss_xy(p, xx, yy) - smooth).ravel(), p0, bounds=(lo, hi),
                          jac=lambda p: _gauss_xy_jac(p, xx, yy), x_scale=[1, 1, 1, 1, a0, max(abs(b0), 1)])
    except ValueError:
        return PeakFit(float(px), float(py), 0, 0, b0, 0, False)
    x0, y0, sx, sy, a, b = r.x
    s = math.sqrt(sx * sy)
    noise = float(np.std(_gauss_xy(r.x, xx, yy) - cut)) or 1e-9
    snr = a / noise
    smin, smax = sigma_range or (0.3, half * 0.9)
    ok = bool(r.success and snr >= min_snr and smin < s < min(smax, half * 0.9))
    return PeakFit(float(x0), float(y0), float(s), float(a), float(b), float(snr), ok)


def peak_fitter(savgol: bool = False, window: int = 5, order: int = 2) -> Callable[..., PeakFit]:
    """fit_peak, or fit_peak_savgol with the given filter, as one call signature.

    Args:
        savgol (bool): use fit_peak_savgol.
        window (int): its Savitzky-Golay window.
        order (int): its order.

    Returns:
        callable: (image, x, y, search, ...) -> PeakFit.
    """
    if not savgol:
        return fit_peak
    return lambda *args, **kw: fit_peak_savgol(*args, window=window, order=order, **kw)


# --------------------------------------------------------------------------- transform

@dataclass
class Rigid:
    """p = R(theta) @ q + (dx, dy) about the image origin."""
    dx: float = 0.0
    dy: float = 0.0
    theta: float = 0.0   # radians

    def apply(self, x, y):
        """Transform points: p = R(theta) @ q + (dx, dy).

        Args:
            x (float | numpy.ndarray): x of the points.
            y (float | numpy.ndarray): y of the points.

        Returns:
            tuple: (x', y') of the transformed points.
        """
        c, s = math.cos(self.theta), math.sin(self.theta)
        return c * x - s * y + self.dx, s * x + c * y + self.dy


def fit_rigid(ref: np.ndarray, cur: np.ndarray, w: np.ndarray, rotation: bool = True) -> Rigid:
    """Weighted least-squares rigid transform taking ref points to cur points.

    Math slides: alignment.

    Args:
        ref (numpy.ndarray): (n, 2) reference positions.
        cur (numpy.ndarray): (n, 2) current positions.
        w (numpy.ndarray): weights per point (normalised here).
        rotation (bool): fit a rotation too (needs 2 points); else a shift only.

    Returns:
        Rigid: the transform.
    """
    w = w / w.sum()
    rc = (w[:, None] * ref).sum(0)
    cc = (w[:, None] * cur).sum(0)
    theta = 0.0
    if rotation and len(ref) >= 2:
        a, b = ref - rc, cur - cc
        num = (w * (a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0])).sum()
        den = (w * (a[:, 0] * b[:, 0] + a[:, 1] * b[:, 1])).sum()
        theta = math.atan2(num, den)
    c, s = math.cos(theta), math.sin(theta)
    return Rigid(cc[0] - (c * rc[0] - s * rc[1]), cc[1] - (s * rc[0] + c * rc[1]), theta)


def robust_rigid(ref, cur, w, rotation=True, clip=4.0, min_tol=1.0, prior: Optional[Rigid] = None):
    """fit_rigid with outlier rejection.

    Starts from the prior transform shifted by the median star displacement (a single wrong star
    cannot pull this), drops stars far from it, then refines with weighted fits.

    Math slides: alignment.

    Args:
        ref (numpy.ndarray): (n, 2) reference positions.
        cur (numpy.ndarray): (n, 2) current positions.
        w (numpy.ndarray): weights per point; 0 = not used.
        rotation (bool): fit a rotation too.
        clip (float): outlier limit in robust sigmas of the residuals.
        min_tol (float): residuals below this many px are never outliers.
        prior (Rigid | None): last frame's transform; None: identity.

    Returns:
        tuple[Rigid | None, numpy.ndarray, float]: (transform, None when no point has weight; boolean
        mask of the points used; rms residual of those in px).
    """
    use = w > 0
    if not use.any():
        return None, use, float('nan')
    prior = prior or Rigid()
    px, py = prior.apply(ref[:, 0], ref[:, 1])
    d = cur - np.c_[px, py]
    mdx, mdy = np.median(d[use, 0]), np.median(d[use, 1])
    res = np.hypot(d[:, 0] - mdx, d[:, 1] - mdy)
    if use.sum() >= 3:
        keep = use & (res <= max(clip * 1.4826 * np.median(res[use]), 2 * min_tol))
        if keep.any():
            use = keep
    for _ in range(4):
        t = fit_rigid(ref[use], cur[use], w[use], rotation and use.sum() >= 2)
        px, py = t.apply(ref[:, 0], ref[:, 1])
        res = np.hypot(px - cur[:, 0], py - cur[:, 1])
        mad = 1.4826 * np.median(res[use]) if use.sum() >= 3 else 0.0
        keep = use & (res <= max(clip * mad, min_tol))
        if keep.sum() == 0 or (keep == use).all():
            break
        use = keep
    t = fit_rigid(ref[use], cur[use], w[use], rotation and use.sum() >= 2)
    px, py = t.apply(ref[:, 0], ref[:, 1])
    rms = float(np.sqrt(np.mean(np.hypot(px - cur[:, 0], py - cur[:, 1])[use] ** 2)))
    return t, use, rms


# --------------------------------------------------------------------------- photometry

def aperture_weights(cx: float, cy: float, radius: float, x0: int, y0: int, shape, ss: int = 5):
    """Fraction of each pixel of a cut-out inside a circle, by ss x ss sub-sampling.
    Pixel (r, c) covers [c-0.5, c+0.5] x [r-0.5, r+0.5].

    Args:
        cx (float): circle centre column (image coordinates).
        cy (float): circle centre row.
        radius (float): radius in px.
        x0 (int): the cut-out's left column.
        y0 (int): its top row.
        shape (tuple[int, int]): its (height, width).
        ss (int): sub-samples per pixel side.

    Returns:
        numpy.ndarray: weights 0..1, shape of the cut-out.
    """
    h, w = shape
    sub = (np.arange(ss) + 0.5) / ss - 0.5
    yy = (np.arange(h) + y0)[:, None, None, None] + sub[None, None, :, None]
    xx = (np.arange(w) + x0)[None, :, None, None] + sub[None, None, None, :]
    inside = (xx - cx) ** 2 + (yy - cy) ** 2 <= radius * radius
    return inside.mean(axis=(2, 3))


def circle_sum(image, cx, cy, radius, calibration=None):
    """Sum of pixel values inside a circle with exact sub-pixel weights.

    Args:
        image (numpy.ndarray): the frame.
        cx (float): centre column.
        cy (float): centre row.
        radius (float): radius in px.
        calibration (Calibration | None): dark / flat applied to the cut-out.

    Returns:
        tuple[float, float]: (sum, effective pixel count).
    """
    s, area, _, _ = circle_stats(image, cx, cy, radius, calibration)
    return s, area


def circle_stats(image, cx, cy, radius, calibration=None):
    """Circle photometry with the values the light curves keep.

    Args:
        image (numpy.ndarray): the frame.
        cx (float): centre column.
        cy (float): centre row.
        radius (float): radius in px.
        calibration (Calibration | None): dark / flat applied; its defect map counted.

    Returns:
        tuple[float, float, float, int]: (sum inside the circle, effective pixel count, brightest
        pixel touched by the circle, number of defect pixels touched).
    """
    hh, ww = image.shape
    r = int(math.ceil(radius)) + 1
    x0, x1 = max(0, int(round(cx)) - r), min(ww, int(round(cx)) + r + 1)
    y0, y1 = max(0, int(round(cy)) - r), min(hh, int(round(cy)) + r + 1)
    cut = image[y0:y1, x0:x1].astype(np.float64)
    if calibration is not None:
        cut = calibration.apply_roi(cut, x0, y0)
    wts = aperture_weights(cx, cy, radius, x0, y0, cut.shape)
    inside = wts > 0
    maxpx = float(cut[inside].max()) if inside.any() else float('nan')
    defects = 0
    if calibration is not None and calibration.defects is not None:
        defects = int(calibration.defects[y0:y1, x0:x1][inside].sum())
    return float((wts * cut).sum()), float(wts.sum()), maxpx, defects


def pixel_gaussian(cx: float, cy: float, fwhm: float, x0: int, y0: int, shape) -> np.ndarray:
    """A circular Gaussian of unit total flux centred at (cx, cy), integrated over each pixel of a
    cut-out. Pixel (r, c) covers [c-0.5, c+0.5] x [r-0.5, r+0.5].

    Math slides: naylor.

    Args:
        cx (float): centre column (image coordinates).
        cy (float): centre row.
        fwhm (float): full width at half maximum in px.
        x0 (int): the cut-out's left column.
        y0 (int): its top row.
        shape (tuple[int, int]): its (height, width).

    Returns:
        numpy.ndarray: flux fraction per pixel.
    """
    h, w = shape
    s = math.sqrt(2.0) * fwhm / 2.3548

    def edges(n, start, c):
        """1-D pixel integrals of the Gaussian along one axis (error-function differences).

        Args:
            n (int): pixels along the axis.
            start (int): the first pixel's index.
            c (float): the centre on this axis.

        Returns:
            numpy.ndarray: flux fraction per pixel along the axis.
        """
        e = (np.arange(n + 1) + start - 0.5 - c) / s
        return 0.5 * np.diff(erf(e))
    return np.outer(edges(h, y0, cy), edges(w, x0, cx))


def optimal_stats(image, cx, cy, fwhm, extent: float = 3.0, calibration=None):
    """Naylor (1998, MNRAS 296, 339) optimal extraction at a known position.

    Weights W = P / sum(P^2) with P the pixel-integrated star profile (circular Gaussian, `fwhm`,
    unit flux) out to extent x FWHM: the weights of a sky-limited star. The same profile shape for
    every star (target and references) makes profile errors cancel in the ratio. Then sum(W * D)
    estimates the star's total flux, unbiased and linear in the data (a deep drop is not biased as a
    fit would be). Defect pixels get no weight; the others are renormalised, which keeps the
    estimate unbiased.

    Math slides: naylor.

    Args:
        image (numpy.ndarray): the frame.
        cx (float): star column.
        cy (float): star row.
        fwhm (float): the frame's seeing FWHM in px.
        extent (float): profile radius in FWHM.
        calibration (Calibration | None): dark / flat applied; defect pixels weighted 0.

    Returns:
        tuple[float, float, float, int]: (sum(W*D), sum(W), brightest pixel, defect pixels): as
        circle_stats, so the signal is sum - area * background and the background-only noise
        bkstd * sqrt(area) (sum(W^2) = sum(W) here). NaN values when no weight is left.
    """
    hh, ww = image.shape
    r = extent * fwhm
    k = int(math.ceil(r)) + 1
    x0, x1 = max(0, int(round(cx)) - k), min(ww, int(round(cx)) + k + 1)
    y0, y1 = max(0, int(round(cy)) - k), min(hh, int(round(cy)) + k + 1)
    cut = image[y0:y1, x0:x1].astype(np.float64)
    if calibration is not None:
        cut = calibration.apply_roi(cut, x0, y0)
    P = pixel_gaussian(cx, cy, fwhm, x0, y0, cut.shape)
    yy, xx = np.mgrid[y0:y1, x0:x1]
    inside = (xx - cx) ** 2 + (yy - cy) ** 2 <= r * r
    use = inside.copy()
    defects = 0
    if calibration is not None and calibration.defects is not None:
        bad = calibration.defects[y0:y1, x0:x1].astype(bool) & inside
        defects = int(bad.sum())
        use &= ~bad
    P = np.where(use, P, 0.0)
    p2 = float((P * P).sum())
    if p2 <= 0:
        return float('nan'), float('nan'), float('nan'), defects
    W = P / p2
    maxpx = float(cut[inside].max()) if inside.any() else float('nan')
    return float((W * cut).sum()), float(W.sum()), maxpx, defects


def box_background(image, cx, cy, size, calibration=None, lunar=False):
    """PyMovie's robust (star-masked) background of a size x size box centred at (cx, cy).

    Args:
        image (numpy.ndarray): the frame.
        cx (float): box centre column.
        cy (float): box centre row.
        size (int): box size in px (kept inside the image).
        calibration (Calibration | None): dark / flat applied to the box.
        lunar (bool): lunar background (photometry.robust_mean_std).

    Returns:
        tuple[float, float]: (background per pixel, its noise).
    """
    hh, ww = image.shape
    x0 = int(np.clip(round(cx) - size // 2, 0, ww - size))
    y0 = int(np.clip(round(cy) - size // 2, 0, hh - size))
    box = image[y0:y0 + size, x0:x0 + size]
    if calibration is not None:
        box = calibration.apply_roi(box, x0, y0)
    st = robust_mean_std(box, lunar=lunar)
    return st.mean, st.std


# --------------------------------------------------------------------------- tracker

class GlobalTracker:
    """dim_fraction: a star whose peak SNR falls below this fraction of its own recent
    level, *relative to how the other stars changed*, is left out of the tracking fit.
    Clouds dim all stars alike and do not trigger it; an occultation dims only the target."""

    def __init__(self, apertures: list[Aperture], search: float = 15, rotation: bool = True,
                 min_snr: float = 5.0, calibration=None, dim_fraction: float = 0.4,
                 fitter: Optional[Callable[..., PeakFit]] = None):
        """Track all star apertures together.

        dim_fraction: a star whose peak SNR falls below this fraction of its own recent level,
        *relative to how the other stars changed*, is left out of the tracking fit. Clouds dim all stars
        alike and do not trigger it; an occultation dims only the target.

        Args:
            apertures (list[Aperture]): apertures with roles (target, reference, check, sky).
            search (float): search radius in px around the predicted position.
            rotation (bool): fit a field rotation too.
            min_snr (float): smallest SNR of a good peak fit.
            calibration (Calibration | None): dark / flat for the fits.
            dim_fraction (float): see above.
            fitter (callable | None): peak fit (peak_fitter); None: fit_peak.

        Raises:
            ValueError: no aperture has a star role.
        """
        self.apertures = apertures
        self.fitter = fitter or fit_peak
        self.search = search
        self.rotation = rotation
        self.min_snr = min_snr
        self.calibration = calibration
        self.dim_fraction = dim_fraction
        roles = {a.role for a in apertures}
        if not roles & set(STAR_ROLES):
            raise ValueError("give apertures roles: 'target', 'reference' (and optionally 'sky')")
        self.stars = [a for a in apertures if a.role in STAR_ROLES]
        self.ref = {}
        self.transform = Rigid()
        self.sigma_range: Optional[tuple[float, float]] = None
        self.snr_hist = {a.name: deque(maxlen=50) for a in self.stars}

    def initialize(self, image):
        """Reference positions: peak fits on the first frame (box centre if a fit fails). The median star
        width sets the accepted width range for later fits.

        Args:
            image (numpy.ndarray): the first frame.

        Returns:
            None
        """
        sig = []
        for a in self.apertures:
            cx, cy = a.x0 + a.size / 2 - 0.5, a.y0 + a.size / 2 - 0.5
            if a.role in STAR_ROLES:
                f = self.fitter(image, cx, cy, a.size / 2, min_snr=self.min_snr, calibration=self.calibration)
                if f.ok:
                    cx, cy = f.x, f.y
                    sig.append(f.sigma)
            self.ref[a.name] = (cx, cy)
        if sig:
            s = float(np.median(sig))
            self.sigma_range = (0.5 * s, 2.0 * s)
        self.transform = Rigid()

    def step(self, image, exclude=()):
        """Fit the stars on a frame and place every aperture by one robust rigid transform.

        Math slides: alignment.

        Args:
            image (numpy.ndarray): the frame.
            exclude (iterable of str): star names not to use for tracking in this frame (e.g. the
                target during a known event).

        Returns:
            tuple[dict, dict, dict]: ({name: (x, y)} centres of all apertures, {name: PeakFit} of the
            stars (with .dimmed, .excluded, .used), info {'dx', 'dy', 'rot_deg', 'n_stars',
            'track_rms', 'lost'}).
        """
        prev = self.transform
        fits = {}
        for search in (self.search, 2 * self.search):
            for a in self.stars:
                gx, gy = prev.apply(*self.ref[a.name])
                fits[a.name] = self.fitter(image, gx, gy, search, min_snr=self.min_snr,
                                        calibration=self.calibration, sigma_range=self.sigma_range)
            if sum(f.ok for f in fits.values()) >= max(1, len(self.stars) // 2):
                break                                    # most stars found; else widen search once
        names = [a.name for a in self.stars]
        # differential dimming: own SNR vs own recent median, compared with the other stars
        ratio = {n: fits[n].snr / np.median(self.snr_hist[n])
                 for n in names if fits[n].ok and len(self.snr_hist[n]) >= 5}
        typical = np.median(list(ratio.values())) if len(ratio) >= 2 else None
        for n in names:
            f = fits[n]
            f.dimmed = bool(typical and n in ratio and ratio[n] < self.dim_fraction * typical)
            f.excluded = n in exclude
            if f.ok and not f.dimmed and not f.excluded:
                self.snr_hist[n].append(f.snr)
        ref = np.array([self.ref[n] for n in names])
        cur = np.array([(fits[n].x, fits[n].y) for n in names])
        w = np.array([0.0 if (fits[n].dimmed or fits[n].excluded) else fits[n].weight for n in names])
        t, used, rms = robust_rigid(ref, cur, w, self.rotation, prior=prev)
        lost = t is None
        if not lost:
            self.transform = t
        centres = {a.name: self.transform.apply(*self.ref[a.name]) for a in self.apertures}
        info = {'dx': self.transform.dx, 'dy': self.transform.dy,
                'rot_deg': math.degrees(self.transform.theta),
                'n_stars': int(used.sum()) if not lost else 0,
                'track_rms': rms, 'lost': float(lost)}
        for n, u in zip(names, used):
            fits[n].used = bool(u)
        return centres, fits, info


# --------------------------------------------------------------------------- analysis

STAR_COLUMNS = ('frame', 'signal', 'sum', 'area', 'bkavg', 'bkstd', 'noise', 'xc', 'yc',
                'x_fit', 'y_fit', 'fwhm', 'peak_snr', 'used', 'dimmed', 'maxpx', 'hit_defect')
SKY_COLUMNS = ('frame', 'bkavg', 'bkstd', 'xc', 'yc')


def seeing_fwhm(fits) -> Optional[float]:
    """The seeing from several stars' peak fits: their FWHM's median weighted by the fits' SNR^2
    (PeakFit.weight, capped), so faint stars, whose fitted widths scatter (and come out narrow on
    noise), hardly move it.

    Args:
        fits (iterable of PeakFit): the fits.

    Returns:
        float | None: the weighted median FWHM in px; None without a good fit.
    """
    good = [(f.fwhm, f.weight) for f in fits if f.ok and np.isfinite(f.fwhm) and f.weight > 0]
    if not good:
        return None
    good.sort()
    w = np.cumsum([g[1] for g in good])
    return float(good[int(np.searchsorted(w, w[-1] / 2))][0])


def reference_scatter(cols: dict, names) -> Optional[float]:
    """How well a photometry measures the references.

    The median over the stars `names` of the robust scatter (1.4826 MAD) of each one's signal divided
    by the sum of the others, relative to its median. The target is not involved, so an event cannot
    sway it.

    Args:
        cols (dict): {name: {'signal': values per row, ...}}.
        names (iterable of str): the stars compared.

    Returns:
        float | None: the scatter (relative); None with fewer than two stars or fewer than 5 common
        good rows.
    """
    names = list(names)
    if len(names) < 2:
        return None
    sig = np.array([np.asarray(cols[n]['signal'], dtype=float) for n in names])
    ok = np.all(np.isfinite(sig), axis=0)
    if ok.sum() < 5:
        return None
    sig = sig[:, ok]
    out = []
    for i in range(len(names)):
        q = sig[i] / (sig.sum(axis=0) - sig[i])
        med = np.median(q)
        if med > 0:
            q = q / med
            out.append(1.4826 * float(np.median(np.abs(q - 1))))
    return float(np.median(out)) if out else None


TARGET_RADII_FWHM = (0.6, 0.8, 1.0, 1.2, 1.5)     # target_photometry='auto': circles in seeing FWHM


def auto_radius(fwhms, factor: float = 1.5) -> float:
    """Photometry radius from the measured star widths: factor x median FWHM (at least 1.5 px; 4 px
    without any fit). The FWHM is set by the seeing, so this adapts to it. 1.5 keeps nearly all the
    light; about 0.85 maximises the SNR of a faint star when the sky noise dominates.

    Args:
        fwhms (iterable of float): measured FWHMs in px (NaN ignored).
        factor (float): radius in FWHM.

    Returns:
        float: the radius in px.
    """
    fw = [f for f in fwhms if np.isfinite(f)]
    return max(1.5, factor * float(np.median(fw))) if fw else 4.0


def analyze_global(reader: MovieReader, apertures: list[Aperture],
                   start: int = 0, stop: Optional[int] = None, *,
                   radius: Optional[float] = None, radius_fwhm: float = 1.5,
                   background: str = 'local',
                   search: float = 15, rotation: bool = True, min_snr: float = 5.0,
                   calibration=None, preprocess: Optional[Callable] = None,
                   lunar: bool = False, event: Optional[tuple[int, int]] = None,
                   target_drift: bool = True, dim_fraction: float = 0.4,
                   savgol_fit: bool = False, savgol_window: int = 5, savgol_order: int = 2,
                   photometry: str = 'aperture', optimal_radius_fwhm: float = 3.0,
                   seeing_frames: int = 5, target_photometry: str = 'off',
                   target_radii_fwhm=TARGET_RADII_FWHM,
                   progress: Optional[Callable[[int, dict], None]] = None,
                   cancel: Optional[threading.Event] = None) -> LightCurves:
    """Track all star apertures together and measure with sub-pixel circular apertures (or optimal
    extraction).

    Math slides: overview.

    Args:
        reader (MovieReader): the open movie.
        apertures (list[Aperture]): apertures with roles (target, reference, check, sky).
        start (int): first frame.
        stop (int | None): last frame (inclusive); None: the movie's last; < start runs backwards.
        radius (float | None): photometry radius in px; None: radius_fwhm x the seeing on the first
            frame (seeing_fwhm: the stars' FWHM, median weighted by SNR^2).
        radius_fwhm (float): radius in FWHM when radius is None.
        background (str): 'local' (robust mean of each aperture's box, as PyMovie) or 'sky' (robust
            mean over the sky apertures; needs at least one).
        search (float): px around the predicted position to look for each star (doubled once
            automatically when most stars are not found, e.g. after a jolt).
        rotation (bool): fit a field rotation too.
        min_snr (float): smallest SNR of a good peak fit.
        calibration (Calibration | None): dark / flat (and defects) per cut-out.
        preprocess (callable | None): image -> image applied to each frame first.
        lunar (bool): lunar background.
        event (tuple[int, int] | None): (first, last) frame of a known occultation; the target is not
            used for tracking there. Without it the target is still dropped automatically whenever
            its fit fails or it dims relative to the other stars (dim_fraction).
        target_drift (bool): the target aperture follows the global solution plus the target's own
            small offset from it (refraction, field distortion), measured on frames where the target
            is well seen, smoothed, and linearly interpolated across the event. A second pass over
            the frames (about doubles the time).
        dim_fraction (float): see GlobalTracker.
        savgol_fit (bool): alternative peak fit (fit_peak_savgol), used for tracking; each star's
            circle is centred on its own fitted centre wherever that fit is good (ok, not faded or
            excluded, within `radius` of the global solution); elsewhere, e.g. the target during the
            event, the global solution places it (with target_drift: plus its own offset).
        savgol_window (int): its Savitzky-Golay window.
        savgol_order (int): its order.
        photometry (str): 'aperture' (circle of `radius`), 'optimal' or 'auto'. 'optimal': Naylor's
            optimal extraction (optimal_stats) at the tracked centre, out to optimal_radius_fwhm x
            FWHM; the profile FWHM is the frame's seeing from the reference and check stars' fits
            (not faded), SNR^2-weighted median, running median over seeing_frames frames, so the
            target's own fit is never needed; sum is sum(W*D) and area sum(W). 'auto' measures every
            star both ways (tracking and background shared) and keeps the one whose references
            scatter less against each other (reference_scatter; the target is not looked at).
            Bright stars and short exposures (scintillation) favour the circle, faint sky-limited
            stars the optimal extraction.
        optimal_radius_fwhm (float): extent of the optimal extraction in FWHM.
        seeing_frames (int): running-median length of the seeing in frames.
        target_photometry (str): EXPERIMENTAL. 'off' (the target measured as every star) or 'auto':
            the target is also measured with circles that follow each frame's seeing
            (target_radii_fwhm x FWHM) and with the optimal extraction, and keeps the one with the
            lowest point-to-point noise (target_noise) when that beats the run's own photometry; its
            signal and noise are then divided by the aperture correction (the median ratio of that
            measurement to the run's on the reference and check stars).
        target_radii_fwhm (sequence of float): the circles tried for the target, in FWHM.
        progress (callable | None): progress(frame_index, {name: values}) after each frame.
        cancel (threading.Event | None): set it to stop early.

    Returns:
        LightCurves: mode 'global'. Columns per star: signal (sum - area*bkavg), sum, area, bkavg,
        bkstd, noise (bkstd*sqrt(area), background-only), xc/yc (aperture centre used),
        x_fit/y_fit/fwhm/peak_snr (this star's own fit), used (1 if it steered tracking), dimmed (1
        if left out for fading relative to the others), maxpx, hit_defect; sky apertures: bkavg,
        bkstd, xc, yc. Per row (lc.frame_info): dx, dy, rot_deg, n_stars, track_rms, lost, psf_fwhm,
        radius, optimal. lc.photometry: the method used, both scatters ('auto'), the target's choice.

    Raises:
        ValueError: an unknown background / photometry / target_photometry, or background 'sky'
        without a sky aperture.
    """
    if background not in ('local', 'sky'):
        raise ValueError("background must be 'local' or 'sky'")
    if photometry not in ('aperture', 'optimal', 'auto'):
        raise ValueError("photometry must be 'aperture', 'optimal' or 'auto'")
    methods = ('aperture', 'optimal') if photometry == 'auto' else (photometry,)
    sky = [a for a in apertures if a.role == 'sky']
    if background == 'sky' and not sky:
        raise ValueError("background='sky' needs at least one aperture with role 'sky'")
    if stop is None:
        stop = len(reader) - 1
    step = 1 if stop >= start else -1

    first = reader.read(start).image
    if preprocess:
        first = preprocess(first)
    fitter = peak_fitter(savgol_fit, savgol_window, savgol_order)
    tr = GlobalTracker(apertures, search, rotation, min_snr, calibration, dim_fraction, fitter)
    target = next((a for a in apertures if a.role == 'target'), None)
    tr.initialize(first)
    first_fits = [fitter(first, *tr.ref[a.name], 3, calibration=calibration) for a in tr.stars]
    fw0 = seeing_fwhm(first_fits)
    if radius is None:
        radius = auto_radius([fw0] if fw0 is not None else [], radius_fwhm)
    seeing = deque([fw0 if fw0 is not None else radius / radius_fwhm], maxlen=max(1, seeing_frames))
    comparison = [a.name for a in tr.stars if a.role in ('reference', 'check')] or [a.name for a in tr.stars]

    def measure_with(method):
        """The photometry function of one method.

        Args:
            method (str): 'aperture' or 'optimal'.

        Returns:
            callable: measure(img, cx, cy, fwhm) -> (sum, area, brightest pixel, defects).
        """
        def measure(img, cx, cy, fwhm):
            """Measure one star with the method chosen.

            Args:
                img (numpy.ndarray): the frame.
                cx (float): centre column.
                cy (float): centre row.
                fwhm (float): the frame's seeing FWHM in px.

            Returns:
                tuple[float, float, float, int]: (sum, area, brightest pixel, defect pixels).
            """
            if method == 'optimal':
                return optimal_stats(img, cx, cy, fwhm, optimal_radius_fwhm, calibration)
            return circle_stats(img, cx, cy, radius, calibration)
        return measure
    measures = {m: measure_with(m) for m in methods}
    candidates = {}                         # experimental: the target's own photometry
    if target_photometry == 'auto' and target is not None:
        candidates = {f'circle {k:g} FWHM': circle_measure(k, calibration) for k in target_radii_fwhm}
        candidates['optimal'] = measures.get('optimal') or measure_with('optimal')
    elif target_photometry not in ('off', 'auto'):
        raise ValueError("target_photometry must be 'off' or 'auto'")
    cand_names = {target.name, *comparison} if candidates else set()
    cand_vals = {n: {k: [] for k in candidates} for n in cand_names}

    rows = []
    glob = {a.name: [] for a in apertures if a.role != 'sky'}   # global-solution centres
    for fr in reader.frames(start, stop, step):
        if cancel is not None and cancel.is_set():
            break
        img = preprocess(fr.image) if preprocess else fr.image
        in_event = event is not None and target is not None and event[0] <= fr.index <= event[1]
        centres, fits, info = tr.step(img, exclude=(target.name,) if in_event else ())
        now = seeing_fwhm([fits[n] for n in comparison if not getattr(fits[n], 'dimmed', False)
                           and not getattr(fits[n], 'excluded', False)])
        if now is not None:
            seeing.append(now)
        info['psf_fwhm'] = float(np.median(seeing))

        sky_vals = {}
        for a in sky:
            cx, cy = centres[a.name]
            sky_vals[a.name] = (*box_background(img, cx, cy, a.size, calibration, lunar), cx, cy)
        sky_level = np.median([v[0] for v in sky_vals.values()]) if sky else None
        sky_std = np.median([v[1] for v in sky_vals.values()]) if sky else None

        vals = {m: {} for m in methods}
        for a in apertures:
            cx, cy = centres[a.name]
            if a.role == 'sky':
                for m in methods:
                    vals[m][a.name] = (fr.index, *sky_vals[a.name])
                continue
            glob[a.name].append((cx, cy))
            f = fits.get(a.name)
            if (savgol_fit and f is not None and f.ok and not getattr(f, 'dimmed', False)
                    and not getattr(f, 'excluded', False) and math.hypot(f.x - cx, f.y - cy) <= radius):
                cx, cy = f.x, f.y                        # centre from the fitted model
            if background == 'sky':
                bk, bs = sky_level, sky_std
            else:
                bk, bs = box_background(img, cx, cy, a.size, calibration, lunar)
            fx, fy, fw, snr, used = ((f.x, f.y, f.fwhm, f.snr, float(getattr(f, 'used', False)))
                                     if f is not None and f.ok else (np.nan,) * 4 + (0.0,))
            dimmed = float(getattr(f, 'dimmed', False) or getattr(f, 'excluded', False)) if f else 0.0
            for m in methods:
                s, area, maxpx, hits = measures[m](img, cx, cy, info['psf_fwhm'])
                vals[m][a.name] = (fr.index, s - area * bk, s, area, bk, bs, bs * math.sqrt(area),
                                   cx, cy, fx, fy, fw, snr, used, dimmed, maxpx, hits)
            if a.name in cand_names:
                for k, meas in candidates.items():
                    s, area, maxpx, hits = meas(img, cx, cy, info['psf_fwhm'])
                    cand_vals[a.name][k].append((fr.index, s - area * bk, s, area, maxpx, hits,
                                                 bs * math.sqrt(area)))
        rows.append((fr.index, fr.date, fr.time, info, vals))
        if progress:
            progress(fr.index, vals[methods[0]])

    order = np.argsort([r[0] for r in rows], kind='stable')
    rows = [rows[i] for i in order]
    glob = {n: np.array(v, dtype=float).reshape(-1, 2)[order] for n, v in glob.items()}
    by_method = {}
    for m in methods:
        cols = {}
        for a in apertures:
            names = SKY_COLUMNS if a.role == 'sky' else STAR_COLUMNS
            data = np.array([r[4][m][a.name] for r in rows], dtype=float).reshape(-1, len(names))
            cols[a.name] = {c: data[:, i] for i, c in enumerate(names)}
        by_method[m] = cols
    refs = [a.name for a in apertures if a.role == 'reference']
    if len(refs) < 2:
        refs = [a.name for a in apertures if a.role in ('reference', 'check')]
    scatter = {m: reference_scatter(by_method[m], refs) for m in methods}
    chosen = methods[0]
    if photometry == 'auto' and all(v is not None for v in scatter.values()):
        chosen = min(methods, key=lambda m: scatter[m])
    cols, measure = by_method[chosen], measures[chosen]
    info_keys = list(rows[0][3]) if rows else []
    psf = np.array([r[3]['psf_fwhm'] for r in rows], dtype=float)
    target_choice = None
    if candidates and rows:
        target_choice, measure, correction = _choose_target_photometry(
            cols, target.name, [n for n in comparison if n in cand_vals and n != target.name], cand_vals,
            candidates, order, measure)
    if target_drift and target is not None and rows:
        tc = cols[target.name]
        if savgol_fit:                       # offsets from the global solution, not the fit centres
            gx, gy = glob[target.name].T
            fitted = (tc['xc'] != gx) | (tc['yc'] != gy)
            _apply_target_drift(reader, tc, target, background, cols, sky, calibration,
                                preprocess, lunar, cancel, measure, psf, global_xy=(gx, gy), keep=fitted)
        else:
            _apply_target_drift(reader, tc, target, background, cols,
                                sky, calibration, preprocess, lunar, cancel, measure, psf)
    if target_choice is not None and target_choice['chosen'] != 'run':
        tc = cols[target.name]
        tc['signal'] /= correction
        tc['noise'] /= correction
    frame_info = {k: np.array([r[3][k] for r in rows], dtype=float) for k in info_keys}
    frame_info['radius'] = psf if chosen == 'optimal' else np.full(len(rows), radius)
    frame_info['optimal'] = np.full(len(rows), float(chosen == 'optimal'))
    phot = {'method': chosen, 'requested': photometry, 'radius_px': float(radius),
            'reference_scatter': {m: v for m, v in scatter.items() if v is not None},
            'stars_compared': refs}
    if photometry == 'auto':
        phot['why'] = ('lower reference scatter' if all(v is not None for v in scatter.values())
                       else 'fewer than two references: circular aperture')
    if target_choice is not None:
        phot['target'] = target_choice
    return LightCurves(cols, [r[1] for r in rows], [r[2] for r in rows], [None] * len(rows),
                       roles={a.name: a.role for a in apertures}, frame_info=frame_info,
                       source=str(getattr(reader, 'path', '')), metadata=dict(reader.metadata),
                       mode='global', apertures=list(apertures), photometry=phot)


def circle_measure(k: float, calibration=None):
    """A circle photometry of k x the frame's seeing FWHM (follows the seeing).

    Args:
        k (float): radius in FWHM (at least 1 px).
        calibration (Calibration | None): dark / flat.

    Returns:
        callable: measure(img, cx, cy, fwhm) -> (sum, area, brightest pixel, defects).
    """
    def measure(img, cx, cy, fwhm):
        """Measure one star with a circle of k x fwhm.

        Args:
            img (numpy.ndarray): the frame.
            cx (float): centre column.
            cy (float): centre row.
            fwhm (float): the frame's seeing FWHM in px.

        Returns:
            tuple[float, float, float, int]: (sum, area, brightest pixel, defect pixels).
        """
        return circle_stats(img, cx, cy, max(1.0, k * fwhm), calibration)
    return measure


def target_noise(signal) -> Optional[float]:
    """Point-to-point noise of a light curve relative to its bright level: 1.4826 MAD of the
    frame-to-frame differences / sqrt(2), over the 75th percentile of the signal. An occultation
    adds only its two edges to the differences (the MAD ignores them) and leaves the 75th percentile
    on the baseline while it covers less than a quarter of the rows.

    Args:
        signal (array): the signal per row.

    Returns:
        float | None: the relative noise; None for fewer than 10 good rows or no bright level.
    """
    y = np.asarray(signal, dtype=float)
    y = y[np.isfinite(y)]
    if y.size < 10:
        return None
    d = np.diff(y)
    sigma = 1.4826 * float(np.median(np.abs(d - np.median(d)))) / math.sqrt(2)
    top = float(np.percentile(y, 75))
    return sigma / top if top > 0 else None


def _choose_target_photometry(cols, target, comparison, cand_vals, candidates, order, run_measure):
    """target_photometry='auto' (experimental): the candidate with the lowest target_noise, if it beats
    the run's own photometry of the target by more than 2 %; its values replace the target's columns
    (before the drift pass, which then measures with it).

    Args:
        cols (dict): the run's columns per aperture (the target's are replaced).
        target (str): the target's name.
        comparison (list of str): reference and check stars for the aperture correction.
        cand_vals (dict): {star: {candidate: rows of (frame, signal, sum, area, maxpx, defects,
            noise)}}.
        candidates (dict): {candidate name: measure function}.
        order (numpy.ndarray): row order (frames ascending).
        run_measure (callable): the run's own measure function.

    Returns:
        tuple[dict, callable, float]: (choice dict for lc.photometry['target'], the target's measure
        function, aperture correction).
    """
    tc = cols[target]
    run_noise = target_noise(tc['signal'])
    noise, series = {}, {}
    for k in candidates:
        v = np.array(cand_vals[target][k], dtype=float).reshape(-1, 7)[order]
        series[k] = v
        noise[k] = target_noise(v[:, 1])
    good = {k: v for k, v in noise.items() if v is not None}
    choice = {'requested': 'auto', 'run_noise': run_noise, 'noise': noise, 'chosen': 'run',
              'aperture_correction': 1.0, 'note': 'EXPERIMENTAL'}
    if not good or run_noise is None:
        choice['why'] = 'no noise estimate'
        return choice, run_measure, 1.0
    best = min(good, key=good.get)
    if good[best] >= 0.98 * run_noise:
        choice['why'] = f"the run's photometry is as good ({best}: {good[best]:.4f} vs {run_noise:.4f})"
        return choice, run_measure, 1.0
    ratios = []                             # aperture correction from the comparison stars
    for n in comparison:
        v = np.array(cand_vals[n][best], dtype=float).reshape(-1, 7)[order][:, 1]
        ref = np.asarray(cols[n]['signal'], dtype=float)
        ok = np.isfinite(v) & np.isfinite(ref) & (ref > 0)
        if ok.sum() >= 5:
            ratios.append(float(np.median(v[ok] / ref[ok])))
    correction = float(np.median(ratios)) if ratios else 1.0
    if not correction > 0:
        correction = 1.0
    v = series[best]
    tc['signal'], tc['sum'], tc['area'] = v[:, 1].copy(), v[:, 2].copy(), v[:, 3].copy()
    tc['maxpx'], tc['hit_defect'], tc['noise'] = v[:, 4].copy(), v[:, 5].copy(), v[:, 6].copy()
    choice.update(chosen=best, aperture_correction=correction,
                  why=f'lowest point-to-point noise ({good[best]:.4f} vs the run\'s {run_noise:.4f})')
    return choice, candidates[best], correction


def _running_median(y, window):
    """Running median, the window cut at the ends.

    Args:
        y (numpy.ndarray): the values.
        window (int): window length in points.

    Returns:
        numpy.ndarray: the smoothed values.
    """
    h = window // 2
    return np.array([np.median(y[max(0, i - h):i + h + 1]) for i in range(len(y))])


def _apply_target_drift(reader, tc, target, background, cols, sky, calibration,
                        preprocess, lunar, cancel, measure, psf, window: int = 25, min_shift: float = 0.02,
                        global_xy=None, keep=None):
    """Move the target aperture by its own (smoothed, gap-interpolated) offset from the global
    solution and re-measure it. Updates the target's columns in place.

    Math slides: alignment.

    Args:
        reader (MovieReader): the open movie (a second pass over the frames).
        tc (dict): the target's columns.
        target (Aperture): the target aperture (its box size for the background).
        background (str): 'local' or 'sky'.
        cols (dict): all columns (the sky apertures' backgrounds).
        sky (list[Aperture]): the sky apertures.
        calibration (Calibration | None): dark / flat.
        preprocess (callable | None): image -> image.
        lunar (bool): lunar background.
        cancel (threading.Event | None): set it to stop early.
        measure (callable): measure(img, cx, cy, fwhm), the photometry of the run.
        psf (numpy.ndarray): the seeing FWHM per row.
        window (int): running-median length of the offsets in rows.
        min_shift (float): no second pass when the offset never exceeds this many px.
        global_xy (tuple | None): the global-solution centres when xc / yc are not (savgol_fit
            centres them on the fit).
        keep (numpy.ndarray | None): rows left as measured (already on the fitted centre).

    Returns:
        None
    """
    gx, gy = global_xy if global_xy is not None else (tc['xc'].copy(), tc['yc'].copy())
    # well seen = fitted and not faded; it need not have steered the tracking (a drifting
    # target is rejected from the global fit as an outlier, which is fine)
    good = (tc['dimmed'] == 0) & np.isfinite(tc['x_fit'])
    if good.sum() < 5:
        return
    f = tc['frame']
    rx = _running_median((tc['x_fit'] - gx)[good], window)
    ry = _running_median((tc['y_fit'] - gy)[good], window)
    ox = np.interp(f, f[good], rx)          # linear across gaps, constant beyond the ends
    oy = np.interp(f, f[good], ry)
    if max(np.abs(ox).max(), np.abs(oy).max()) < min_shift:
        return
    row_of = {int(fr): i for i, fr in enumerate(f)}
    for fr in reader.frames(int(f.min()), int(f.max())):
        if cancel is not None and cancel.is_set():
            break
        i = row_of.get(fr.index)
        if i is None or (keep is not None and keep[i]):
            continue
        img = preprocess(fr.image) if preprocess else fr.image
        cx, cy = gx[i] + ox[i], gy[i] + oy[i]
        s, area, maxpx, hits = measure(img, cx, cy, psf[i])
        tc['maxpx'][i], tc['hit_defect'][i] = maxpx, hits
        if background == 'sky':
            bk = float(np.median([cols[a.name]['bkavg'][i] for a in sky]))
            bs = float(np.median([cols[a.name]['bkstd'][i] for a in sky]))
        else:
            bk, bs = box_background(img, cx, cy, target.size, calibration, lunar)
        tc['signal'][i], tc['sum'][i], tc['area'][i] = s - area * bk, s, area
        tc['bkavg'][i], tc['bkstd'][i], tc['noise'][i] = bk, bs, bs * math.sqrt(area)
        tc['xc'][i], tc['yc'][i] = cx, cy
