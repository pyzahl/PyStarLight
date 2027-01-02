"""`pystarlight tessocc`: a TESS occultation by a moving asteroid, fitted on the pixels.

    pystarlight tessocc mast_data/488_Kreusa_s0072_ffi --diameter-km 168     # a tesscut folder

Model, per cadence k and pixel p of a stamp (default 7 x 7 TESS px) around the star:

    F_k(p) = B_k + S (1 - f_k) T(p) + A(t_k) <PRF(p - x_a(t))>_k

  * T: the star itself, the median of the "quiet" cadences (asteroid > 4 px away) minus background,
    unit flux: exact for a star that does not move, neighbours included;
  * PRF: MAST's TESS pixel response function at the star's CCD position (tessprf; the analytic
    Gaussian core + halo `Psf` without network or with --prf gauss); <>_k averages it over 5 positions
    in the cadence (the asteroid moves ~0.07 px per 200 s);
  * x_a(t): JPL Horizons' track seen from TESS (tesscut) through the cut-out's WCS, plus an offset along
    and across the track and an along-track rate correction (WCS scale / rotation), fitted on the
    cadences within 2.5 px of the star only: there the asteroid passes through every sub-pixel phase
    (the PRF's phase errors average out) and the local WCS is the star's;
  * A(t) a cubic spline (knots every hour), B_k a level per cadence, f_k the star's missing light in the
    5 cadences around the closest approach (free: the dip).
The three position parameters nonlinear (least squares), the rest linear for each trial; weights from
photon + read noise, errors scaled by the reduced chi^2 and replaced by a block jackknife when larger.

Centre time, two independent constraints:
  1. astrometry: when the fitted asteroid passes the star's CATALOGUE position (Gaia via the TIC, proper
     motion applied) through the same WCS: a local WCS error cancels. The star's own PRF centroid
     (fitted with its TIC neighbours) is only reported: it keeps the PRF's error at one phase, its
     colour and the neighbours (0.1 px = minutes for Kreusa). Error: jackknife + the spread with the
     'near' radius 1.5 / 4 px + the miss floor: a dip proves the occultation, so the true miss is below
     the asteroid's angular radius; what the fitted miss exceeds it by is systematic, taken for the
     along-track direction too (--diameter-km gives the radius, else 0);
  2. the dip: the event lies in the dipped cadence; a dip split over two cadences places it
     (t = boundary + (f2 - f1) T / 2, without the cosmic-ray removal).
  Best: t_conj's Gaussian cut to the dip cadence (mean and 68 % interval), or with the split weighted;
  when they disagree by > 3 sigma, the dip cadence alone (flagged).

Depth: a 200 s FFI sums 100 x 2 s frames; in each block of 10 the highest and lowest value of each
pixel is dropped (CRMITEN, CRBLKSZ). crm_missing simulates this for a box event (a short event in one
block loses its deepest frame); with --diameter-km (or --duration-s) the expected depth range over the
event's phase in the cadence is given, and the chord the measured depth implies (shadow speed from the
Horizons distance and the track's rate).

Writes <folder>.tessocc.json and <folder>-tessocc.png. Test case (488) Kreusa 2023-11-30, S072:
dip 6.11 +- 0.26 % in the cadence 18:21:46-18:25:06 UTC, conjunction 18:23:56 +- 70 s (the miss floor
dominates), best 18:23:41 -55 / +54 s, chord from the depth ~151 km (NEOWISE diameter 168 km).
Times are UTC at the spacecraft, as TESS sees the event.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np

from . import tesscut as tc

AU_KM = 1.495978707e8
SS = 5                    # sub-pixel samples per axis
SUBSTEPS = 5              # asteroid positions per cadence
READ_NOISE_E = 10.0       # per 2 s frame and pixel
QUIET_PX = 4.0            # asteroid at least this far from the star for the PSF (~1 % of its light left)
KNOT_H = 1.0              # asteroid flux spline knot spacing
DIP_CADENCES = 2          # free dips: the cadence of the closest approach +- this many
NEIGHBOUR_DMAG = 5.0      # TIC neighbours up to this much fainter than the star are fitted with it
LOCAL_PX = 2.5            # the asteroid's position is fitted on the cadences this close to the star


# ---------------------------------------------------------------- PSF

@dataclass
class Psf:
    """Pixel-averaged PSF: elliptical Gaussian core (sx, sy, rho) + round halo (share h, width sh)."""
    sx: float = 0.8
    sy: float = 0.8
    rho: float = 0.0
    h: float = 0.1
    sh: float = 2.0

    def stamps(self, xc: np.ndarray, yc: np.ndarray, x0: int, y0: int, n: int) -> np.ndarray:
        """(m, n, n) unit-flux images of point sources at (xc, yc) (0-based pixel centres) on the
        stamp whose first pixel is (x0, y0).

        Args:
            xc (numpy.ndarray): the m sources' columns in pixels.
            yc (numpy.ndarray): the m sources' rows in pixels.
            x0 (int): column of the stamp's first pixel.
            y0 (int): row of the stamp's first pixel.
            n (int): edge length of the stamp in pixels.

        Returns:
            numpy.ndarray: (m, n, n) shares of each source's light.
        """
        xc, yc = np.atleast_1d(xc).astype(float), np.atleast_1d(yc).astype(float)
        off = (np.arange(SS) + 0.5) / SS - 0.5
        g = (np.arange(n)[:, None] + off[None, :]).ravel()               # n*SS sample positions
        dx = (x0 + g)[None, None, :] - xc[:, None, None]
        dy = (y0 + g)[None, :, None] - yc[:, None, None]
        r = min(max(self.rho, -0.95), 0.95)
        q = (dx ** 2 / self.sx ** 2 - 2 * r * dx * dy / (self.sx * self.sy)
             + dy ** 2 / self.sy ** 2) / (1 - r * r)
        core = np.exp(-0.5 * q) / (2 * np.pi * self.sx * self.sy * math.sqrt(1 - r * r))
        halo = np.exp(-0.5 * (dx ** 2 + dy ** 2) / self.sh ** 2) / (2 * np.pi * self.sh ** 2)
        img = (1 - self.h) * core + self.h * halo
        return img.reshape(len(xc), n, SS, n, SS).mean(axis=(2, 4))


def fit_psf(img: np.ndarray, x0: int, y0: int, guess: tuple[float, float]) -> tuple[Psf, float, float, float,
                                                                                    float]:
    """(Psf, x, y, flux, background) of one star on a stamp (least squares).

    Args:
        img (numpy.ndarray): the (n, n) stamp.
        x0 (int): column of its first pixel.
        y0 (int): row of its first pixel.
        guess (tuple[float, float]): the star's (x, y) in pixels, right to 1.5 px.

    Returns:
        tuple[Psf, float, float, float, float]: PSF, x and y in pixels, flux in the stamp's units and
            background per pixel.
    """
    from scipy.optimize import least_squares
    n = img.shape[0]

    def model(p):
        psf = Psf(p[2], p[3], p[4], p[5], p[6])
        a = psf.stamps(p[0], p[1], x0, y0, n)[0].ravel()
        X = np.column_stack([a, np.ones_like(a)])
        beta, *_ = np.linalg.lstsq(X, img.ravel(), rcond=None)
        return X @ beta, beta, psf

    def resid(p):
        return (model(p)[0] - img.ravel()) / math.sqrt(max(np.nanmedian(np.abs(img)), 1.0))

    p0 = [guess[0], guess[1], 0.8, 0.8, 0.0, 0.1, 2.0]
    lo = [guess[0] - 1.5, guess[1] - 1.5, 0.3, 0.3, -0.9, 0.0, 1.0]
    hi = [guess[0] + 1.5, guess[1] + 1.5, 3.0, 3.0, 0.9, 0.6, 5.0]
    r = least_squares(resid, p0, bounds=(lo, hi))
    _, beta, psf = model(r.x)
    return psf, float(r.x[0]), float(r.x[1]), float(beta[0]), float(beta[1])


# ---------------------------------------------------------------- cosmic-ray removal

def crm_missing(ev_start: float, ev_end: float, cad_start: float, num_frm: int = 100, frame_s: float = 2.0,
                int_s: float = 1.98, block: int = 10) -> float:
    """The star's missing share in one cadence for a box event [ev_start, ev_end] (s): 2 s frames,
    in each block the highest and lowest value dropped (noise-free: the deepest frame goes).

    Args:
        ev_start (float): start of the event in s.
        ev_end (float): end of the event in s, on the same clock.
        cad_start (float): start of the cadence in s, on the same clock.
        num_frm (int): frames per cadence, a multiple of block.
        frame_s (float): time from frame to frame in s.
        int_s (float): integration time of a frame in s.
        block (int): frames per cosmic-ray block, at least 3.

    Returns:
        float: the share missing, 0-1 (1: the star gone in the whole cadence).
    """
    i = np.arange(num_frm)
    fs = cad_start + i * frame_s
    o = np.clip(np.minimum(fs + int_s, ev_end) - np.maximum(fs, ev_start), 0, None) / int_s
    v = (1 - o).reshape(-1, block)
    kept = (v.sum(axis=1) - v.max(axis=1) - v.min(axis=1)) / (block - 2)
    return float(1 - kept.mean())


def depth_range(duration_s: float, cadence_s: float, header: dict, samples: int = 400) -> tuple[float, float,
                                                                                               float]:
    """(min, mean, max) of crm_missing over the event's centre anywhere in a cadence starting at 0.

    Args:
        duration_s (float): duration of the event in s.
        cadence_s (float): the cadence in s.
        header (dict): the cube's header values (NUM_FRM, FRAMETIM, INT_TIME, CRBLKSZ, CRMITEN).
        samples (int): event phases tried over the cadence.

    Returns:
        tuple[float, float, float]: smallest, mean and largest missing share, 0-1; all three the plain
            average without cosmic-ray removal.
    """
    num = int(header.get("NUM_FRM") or 100)
    frame = float(header.get("FRAMETIM") or cadence_s / num)
    integ = float(header.get("INT_TIME") or frame * 0.99)
    block = int(header.get("CRBLKSZ") or 10) if header.get("CRMITEN", True) else 1
    if block < 3:                                          # no removal: a plain average
        f = [min(duration_s, cadence_s) / cadence_s]
        return f[0], f[0], f[0]
    tcs = np.linspace(0, num * frame, samples, endpoint=False)
    f = [crm_missing(t - duration_s / 2, t + duration_s / 2, 0.0, num, frame, integ, block) for t in tcs]
    return float(min(f)), float(np.mean(f)), float(max(f))


# ---------------------------------------------------------------- the fit

@dataclass
class Fit:
    """The result (all times unix UTC at the spacecraft, positions in cube pixels)."""
    star_xy: tuple[float, float]
    star_flux: float                                  # e- / s (model PSF total)
    psf: Psf
    offset_along: float                               # px, asteroid vs ephemeris
    offset_across: float
    offset_cov: np.ndarray                            # (4, 4): along, across, x_s, y_s
    t_conj: float
    t_conj_sigma: float
    miss_px: float
    miss_sigma_px: float
    speed_px_s: float
    dips: list[dict]                                  # cadence, start, f, sigma
    chi2_red: float
    best: dict = field(default_factory=dict)
    depth: dict = field(default_factory=dict)
    curves: dict = field(default_factory=dict)        # for the figure
    stamp: dict = field(default_factory=dict)
    star_fit: dict = field(default_factory=dict)      # the star's own PRF centroid (a diagnostic)
    systematic_s: float = 0.0
    miss_floor: dict = field(default_factory=dict)


def _ephemeris_px(cube: tc.Cube, track, times: np.ndarray) -> np.ndarray:
    ra, dec = tc.track_at(track, times)
    x, y = cube.wcs.world_to_pixel_values(ra, dec)
    return np.stack([np.asarray(x, float), np.asarray(y, float)], axis=-1)


def model_psf(cube: tc.Cube, x: float, y: float, prf: str = "auto", log=print):
    """The PSF model at (x, y): MAST's TESS PRF (tessprf), else None (the analytic Psf is fitted).

    Args:
        cube (tesscut.Cube): the series.
        x (float): column in the cube's pixels.
        y (float): row in the cube's pixels.
        prf (str): 'auto', 'tess' (an error when it is not available) or 'gauss'.
        log (Callable[[str], None]): takes messages.

    Returns:
        TessPrf | None: the PRF; None: fit the analytic one.

    Raises:
        Exception: with 'tess' only: why the PRF is not available (no CCD position, no network).
    """
    if prf == "gauss":
        return None
    try:
        from .tessprf import TessPrf
        if not cube.physical:
            raise ValueError("the cube has no CCD position")
        m = TessPrf.for_cube(cube, x, y)
        log(f"TESS PRF: camera {m.where['camera']} CCD {m.where['ccd']}, CCD column {m.where['column']:.0f} "
            f"row {m.where['row']:.0f} ({m.where['folder']})")
        return m
    except Exception as e:
        if prf == "tess":
            raise
        log(f"TESS PRF not available ({e}): analytic PSF (Gaussian core + halo) instead")
        return None


def _fit_star(img: np.ndarray, psf, x0: int, y0: int, guess, sig: np.ndarray, others=()):
    """Star position (x, y), flux, background and the position covariance on one stamp (fixed PSF);
    others: neighbours' pixel offsets from the star (catalogue), fitted with their own fluxes and the
    star's shift (a neighbour left out pulls the star's centre toward it)."""
    from scipy.optimize import least_squares
    n = img.shape[0]
    w = 1.0 / sig.ravel()
    off = np.array(others, float).reshape(-1, 2)

    def solve(p):
        a = psf.stamps(p[0], p[1], x0, y0, n)[0].ravel()
        cols = [a]
        if len(off):
            cols += list(psf.stamps(p[0] + off[:, 0], p[1] + off[:, 1], x0, y0, n).reshape(len(off), -1))
        X = np.column_stack(cols + [np.ones_like(a)])
        beta, *_ = np.linalg.lstsq(X * w[:, None], img.ravel() * w, rcond=None)
        return beta, X

    def resid(p):
        beta, X = solve(p)
        return (X @ beta - img.ravel()) * w

    r = least_squares(resid, list(guess), x_scale=[0.02, 0.02], diff_step=1e-4)
    beta, X = solve(r.x)
    chi2 = float(r.fun @ r.fun / max(len(r.fun) - 3 - len(off) - 2, 1))
    cov = np.linalg.pinv(r.jac.T @ r.jac) * chi2
    return float(r.x[0]), float(r.x[1]), float(beta[0]), float(beta[-1]), cov, chi2


def fit(cube: tc.Cube, idx: np.ndarray, star: tuple[float, float], track, stamp: int = 7,
        log=print, prf: str = "auto", jackknife: int = 10, neighbours=(), systematics: bool = True) -> Fit:
    """Fit the model (module text) to the cadences idx; star = (ra, dec); track = Horizons points
    [(unix, ra, dec, ...)] seen from TESS; prf: 'auto' (TESS PRF, else Gaussian), 'tess', 'gauss'.

    Args:
        cube (tesscut.Cube): the series.
        idx (numpy.ndarray): indices of the cadences, from `tesscut.select`.
        star (tuple[float, float]): RA and Dec in degrees at the event's epoch.
        track (list[tuple]): the asteroid's points in time order, unix seconds and degrees.
        stamp (int): edge length of the stamp in TESS pixels (made odd).
        log (Callable[[str], None]): takes messages.
        prf (str): the PSF model.
        jackknife (int): blocks of cadences left out in turn for the position error (< 3: none).
        neighbours (Sequence[tuple]): stars near the target, (RA, Dec, ...) in degrees, fitted with it.
        systematics (bool): add the spread of the time with the 'near' radius to its error.

    Returns:
        Fit: the result, `best` filled, `depth` and `miss_floor` still empty.

    Raises:
        ValueError: the stamp does not fit on the cut-out, or fewer than 5 cadences have the asteroid
            more than `QUIET_PX` from the star.
    """
    from scipy.interpolate import BSpline
    from scipy.optimize import least_squares
    n = stamp | 1
    sx, sy = cube.pixel(*star)
    x0, y0 = int(round(sx)) - n // 2, int(round(sy)) - n // 2
    h, w = cube.flux.shape[1:]
    if x0 < 0 or y0 < 0 or x0 + n > w or y0 + n > h:
        raise ValueError(f"a {n} x {n} stamp around the star does not fit on the {w} x {h} cut-out")
    Y = cube.flux[idx][:, y0:y0 + n, x0:x0 + n].astype(float)
    good_px = np.isfinite(Y).all(axis=0)
    K, T = len(idx), cube.cadence_s
    mid = cube.mid_unix[idx]
    deadc = float(cube.header.get("DEADC") or 0.8)
    nfr = float(cube.header.get("NUM_FRM") or T / 2) * deadc
    e = np.clip(np.nan_to_num(Y) * T * deadc, 0, None)
    sig = np.sqrt(e + nfr * READ_NOISE_E ** 2) / (T * deadc)              # e- / s per pixel

    sub = (np.arange(SUBSTEPS) + 0.5) / SUBSTEPS - 0.5
    t_sub = mid[:, None] + sub[None, :] * T
    P = _ephemeris_px(cube, track, t_sub.ravel()).reshape(K, SUBSTEPS, 2)
    Pm = P.mean(axis=1)
    dist = np.hypot(Pm[:, 0] - sx, Pm[:, 1] - sy)
    quiet = dist > QUIET_PX
    if quiet.sum() < 5:
        raise ValueError(f"only {quiet.sum()} cadences with the asteroid > {QUIET_PX:.0f} px from the star: "
                         "fetch a longer window (--hours)")
    qimg = np.nanmedian(Y[quiet], axis=0)
    qsig = np.nanmedian(sig[quiet], axis=0) / math.sqrt(quiet.sum())
    psf = model_psf(cube, sx, sy, prf, log)
    if psf is None:
        psf = fit_psf(qimg, x0, y0, (sx, sy))[0]
        log(f"analytic PSF: core {psf.sx:.2f} x {psf.sy:.2f} px (rho {psf.rho:+.2f}), halo {psf.h:.2f} at "
            f"{psf.sh:.2f} px")
    others = []
    for nra, ndec, *_ in neighbours:                       # catalogue offsets from the star, on the stamp
        nx, ny = cube.pixel(nra, ndec)
        if -2 <= nx - x0 <= n + 1 and -2 <= ny - y0 <= n + 1 and math.hypot(nx - sx, ny - sy) > 0.2:
            others.append((nx - sx, ny - sy))
    qx, qy, qflux, qbkg, cov_s, chi2_s = _fit_star(qimg, psf, x0, y0, (sx, sy), qsig, others)
    if others:
        log(f"star fitted with {len(others)} TIC neighbour(s) on the stamp")
    template = (qimg - qbkg) / qflux                                       # the star itself, unit flux
    log(f"star from {quiet.sum()} quiet cadences: ({qx:.3f}, {qy:.3f}) +- {math.sqrt(cov_s[0, 0]):.3f} "
        f"{math.sqrt(cov_s[1, 1]):.3f} px, {qx - sx:+.3f} {qy - sy:+.3f} px from the catalogue / WCS; PRF "
        f"fit chi2/dof {chi2_s:.1f}")

    # direction of motion at the ephemeris' closest approach to the star
    tt = np.arange(mid[0], mid[-1], 1.0)
    Pt = _ephemeris_px(cube, track, tt)
    k_ca = int(np.argmin(np.hypot(Pt[:, 0] - qx, Pt[:, 1] - qy)))
    t_ca = float(tt[k_ca])
    j = min(max(k_ca, 60), len(tt) - 61)
    vel = (Pt[j + 60] - Pt[j - 60]) / 120.0                                # px / s
    speed = float(np.hypot(*vel))
    u = vel / speed
    nrm = np.array([-u[1], u[0]])

    kc = int(np.argmin(np.abs(mid - t_ca)))
    dip_k = [k for k in range(kc - DIP_CADENCES, kc + DIP_CADENCES + 1) if 0 <= k < K]

    span_h = (mid[-1] - mid[0]) / 3600.0
    nk = max(int(round(span_h / KNOT_H)), 1)
    inner = np.linspace(mid[0], mid[-1], nk + 1)
    knots = np.r_[[mid[0]] * 3, inner, [mid[-1]] * 3]
    Bs = BSpline.design_matrix(np.clip(mid, mid[0], mid[-1]), knots, 3).toarray()   # (K, nb)
    nb = Bs.shape[1]

    npx = n * n
    rows_ok = np.repeat(good_px.ravel()[None, :], K, axis=0).ravel()
    wts = (1.0 / sig).reshape(K, -1).ravel()[rows_ok]
    yv = Y.reshape(K, -1).ravel()[rows_ok]
    star_img = np.nan_to_num(template.ravel())
    fixed = [np.tile(star_img, K)]
    for k in dip_k:
        c = np.zeros((K, npx))
        c[k] = -star_img
        fixed.append(c.ravel())
    bk = np.zeros((K * npx, K))
    bk[np.arange(K * npx), np.repeat(np.arange(K), npx)] = 1.0
    fixed_X = np.column_stack(fixed)

    def asteroid(theta):
        # offset along / across + along-track rate correction about the ephemeris' closest approach
        # (absorbs a WCS scale / rotation error over the track: the timing is set at the star)
        Pa = P + (theta[0] + theta[2] * (t_sub - t_ca)[..., None] / 3600.0) * u + theta[1] * nrm
        ast = psf.stamps(Pa[..., 0].ravel(), Pa[..., 1].ravel(), x0, y0, n).reshape(K, SUBSTEPS, npx)
        return ast.mean(axis=1)                                            # (K, npx)

    def solve(theta, keep=None):
        ast = asteroid(theta)
        cols = [(Bs[:, b:b + 1] * ast).ravel() for b in range(nb)]
        X = np.column_stack([fixed_X] + cols + [bk])[rows_ok]
        Xw = X * wts[:, None]
        if keep is None:
            beta, *_ = np.linalg.lstsq(Xw, yv * wts, rcond=None)
        else:
            beta, *_ = np.linalg.lstsq(Xw[keep], (yv * wts)[keep], rcond=None)
        return beta, Xw, X, ast

    def resid(theta, keep=None):
        beta, Xw, *_ = solve(theta, keep)
        r_ = Xw @ beta - yv * wts
        return r_ if keep is None else r_[keep]

    # position from the cadences near the star: the asteroid then sits at nearly the star's sub-pixel
    # phase, so the PRF's phase-dependent error is common to both and cancels in the relative position
    row_k = np.repeat(np.arange(K), npx)[rows_ok]
    near_k = np.flatnonzero(dist < LOCAL_PX)
    if len(near_k) < 8:
        near_k = np.argsort(dist)[:8]
    near = np.isin(row_k, near_k)
    r = least_squares(resid, np.zeros(3), x_scale=[0.05, 0.05, 0.02], diff_step=1e-4, args=(near,))
    beta, Xw, X, ast = solve(r.x)
    res = r.fun
    dof = max(len(res) - (len(beta) - K + len(near_k)) - 3, 1)
    chi2_red = float(res @ res / dof)
    cov_a = np.linalg.pinv(r.jac.T @ r.jac) * chi2_red
    cov_b = np.linalg.pinv(Xw.T @ Xw) * chi2_red
    da, dc, drate = r.x
    # the star's reference: its catalogue position through the cut-out's WCS (Gaia via the TIC, proper
    # motion applied). The asteroid's offset is measured through the same WCS at nearly the same place,
    # so a local WCS error cancels, and over the near cadences the asteroid samples every sub-pixel
    # phase, so the PRF's phase error averages out; the star's own PRF centroid keeps both (one phase,
    # colour, neighbours): it is reported, not used.
    xs, ys = sx, sy
    jk = []
    if jackknife >= 3:                       # leave out one block of cadences at a time
        blocks = np.array_split(near_k, jackknife)
        for blk in blocks:
            keep = near & ~np.isin(row_k, blk)
            rj = least_squares(resid, r.x, x_scale=[0.05, 0.05, 0.02], diff_step=1e-4, args=(keep,))
            jk.append(rj.x)
        jk = np.array(jk)
        cov_jk = np.cov(jk.T) * (len(jk) - 1) ** 2 / len(jk)
        log(f"jackknife over {len(jk)} blocks: along +- {math.sqrt(cov_jk[0, 0]):.4f}, across +- "
            f"{math.sqrt(cov_jk[1, 1]):.4f} px (formal {math.sqrt(cov_a[0, 0]):.4f}, "
            f"{math.sqrt(cov_a[1, 1]):.4f})")
        if np.trace(cov_jk) > np.trace(cov_a):
            cov_a = cov_jk
    cov_t = np.zeros((4, 4))
    cov_t[:2, :2] = cov_a[:2, :2]            # catalogue position: its error (mas) is negligible
    S = float(beta[0])                       # the template has unit flux: its coefficient is the star's
    dips = []
    for i, k in enumerate(dip_k):
        f, s = beta[1 + i] / beta[0], math.sqrt(max(cov_b[1 + i, 1 + i], 0)) / beta[0]
        dips.append({"index": int(k), "frame": int(k) + 1, "start": float(mid[k] - T / 2), "f": float(f),
                     "sigma": float(s), "z": float(f / s) if s > 0 else 0.0})
    log(f"fit: chi2/dof {chi2_red:.2f}; asteroid offset along {da:+.3f} +- {math.sqrt(cov_a[0, 0]):.3f} px, "
        f"across {dc:+.3f} +- {math.sqrt(cov_a[1, 1]):.3f} px from the ephemeris, rate {drate:+.4f} +- "
        f"{math.sqrt(cov_a[2, 2]):.4f} px/h")

    # conjunction: asteroid (ephemeris + offset) passing the star, linear near t_ca
    R0 = Pt[k_ca] + da * u + dc * nrm - np.array([xs, ys])
    vel = vel + drate / 3600.0 * u                                         # the fitted rate near the star
    speed = float(np.hypot(*vel))
    t_conj = t_ca - float(R0 @ vel) / speed ** 2
    miss = float(R0[0] * u[1] - R0[1] * u[0])                              # signed, px
    g_t = -np.array([u @ vel, nrm @ vel, -vel[0], -vel[1]]) / speed ** 2
    g_m = np.array([0.0, nrm[0] * u[1] - nrm[1] * u[0], -u[1], u[0]])
    sig_t = float(math.sqrt(max(g_t @ cov_t @ g_t, 0)))
    sig_m = float(math.sqrt(max(g_m @ cov_t @ g_m, 0)))
    log(f"conjunction from the asteroid's track: {tc.format_utc(t_conj, 2)} UTC +- {sig_t:.1f} s; "
        f"miss {abs(miss) * tc.PIXEL_ARCSEC:.2f}\" +- {sig_m * tc.PIXEL_ARCSEC:.2f}\" (seen from TESS)")

    A = Bs @ beta[1 + len(dip_k):1 + len(dip_k) + nb]
    star_k = np.full(K, np.nan)
    m = good_px.ravel()
    for k in range(K):
        yk = Y[k].ravel()[m] - A[k] * ast[k][m]
        Xk = np.column_stack([star_img[m], np.ones(m.sum())])
        sk = sig[k].ravel()[m]
        b2, *_ = np.linalg.lstsq(Xk / sk[:, None], yk / sk, rcond=None)
        star_k[k] = b2[0] / beta[0]
    full = np.full(K * npx, np.nan)
    full[rows_ok] = X @ beta
    out = Fit((float(xs), float(ys)), S, psf, float(da), float(dc), cov_t, float(t_conj), sig_t, miss, sig_m,
              speed, dips, chi2_red)
    Pf = Pm + (da + drate * (mid - t_ca)[:, None] / 3600.0) * u + dc * nrm
    on_stamp = np.hypot(Pf[:, 0] - xs, Pf[:, 1] - ys) < n / 2 + 1     # elsewhere A(t) is not measured
    out.curves = {"mid": mid, "star": star_k, "asteroid_flux": np.where(on_stamp, A / S, np.nan),
                  "dist_px": np.hypot(Pf[:, 0] - xs, Pf[:, 1] - ys),
                  "t_ca_ephemeris": t_ca}
    out.stamp = {"x0": x0, "y0": y0, "n": n, "data": Y.reshape(K, n, n), "model": full.reshape(K, n, n),
                 "ast_xy": Pf}
    out.star_fit = {"xy": (qx, qy), "minus_catalogue": (qx - sx, qy - sy),
                    "sigma": (math.sqrt(cov_s[0, 0]), math.sqrt(cov_s[1, 1])), "chi2_red": chi2_s,
                    "neighbours": len(others)}
    if systematics:                          # spread of t_conj with the 'near' radius: a floor
        ts = []
        for rad in (1.5, 4.0):
            nk = np.flatnonzero(dist < rad)
            if len(nk) >= 8:
                rr = least_squares(resid, r.x, x_scale=[0.05, 0.05, 0.02], diff_step=1e-4,
                                   args=(np.isin(row_k, nk),))
                a_, c_, v_ = rr.x
                vv = vel - drate / 3600.0 * u + v_ / 3600.0 * u
                R = Pt[k_ca] + a_ * u + c_ * nrm - np.array([xs, ys])
                ts.append(t_ca - float(R @ vv) / float(vv @ vv))
        if ts:
            syst = float(max(abs(t - t_conj) for t in ts))
            out.systematic_s = syst
            out.t_conj_sigma = float(math.hypot(sig_t, syst))
            log("conjunction with the near radius 1.5 / 4 px: "
                + ", ".join(f"{t - t_conj:+.1f} s" for t in ts) + f" -> +- {out.t_conj_sigma:.1f} s in all")
    out.best = best_time(out, T)
    return out


def _truncated(mu: float, s: float, a: float, b: float) -> tuple[float, float, float]:
    """(mean, 16 %, 84 %) of N(mu, s) cut to [a, b]."""
    from scipy.stats import truncnorm
    s = max(s, 1e-3)
    d = truncnorm((a - mu) / s, (b - mu) / s, loc=mu, scale=s)
    return float(d.mean()), float(d.ppf(0.16)), float(d.ppf(0.84))


def best_time(f: Fit, cadence_s: float, z_min: float = 3.0) -> dict:
    """Combine the astrometric conjunction with the dip cadence(s) (module text).

    Args:
        f (Fit): the fit (`t_conj`, its sigma and `dips` are used).
        cadence_s (float): the cadence in s.
        z_min (float): significance from which a cadence counts as dipped, in sigma.

    Returns:
        dict: 't' with its 68 % interval 'lo' .. 'hi' (unix seconds), 'method', 'astrometric' and its
            sigma, 'dip_cadences' (frame numbers); with a dip also 'window', 'consistent' and
            'astrometry_outside_sigma', with one split over two cadences 'split' and 'split_sigma'.
    """
    sig = [d for d in f.dips if d["z"] >= z_min]
    out = {"astrometric": f.t_conj, "astrometric_sigma": f.t_conj_sigma,
           "dip_cadences": [d["frame"] for d in sig]}
    if not sig:
        out.update(method="astrometry only (no dip >= 3 sigma)", t=f.t_conj, lo=f.t_conj - f.t_conj_sigma,
                   hi=f.t_conj + f.t_conj_sigma)
        return out
    sig.sort(key=lambda d: d["start"])
    a, b = sig[0]["start"], sig[-1]["start"] + cadence_s
    s_ = max(f.t_conj_sigma, 1e-3)
    out_by = max(a - f.t_conj, f.t_conj - b, 0.0) / s_
    out.update(window=[a, b], consistent=bool(out_by <= 3), astrometry_outside_sigma=out_by)
    if out_by > 3:                       # they disagree: the dip window alone (uniform), flagged
        half = (b - a) / math.sqrt(12)
        out.update(t=(a + b) / 2, lo=(a + b) / 2 - half, hi=(a + b) / 2 + half,
                   method=f"dip cadence only: the astrometric conjunction is {out_by:.1f} sigma outside it")
        return out
    mean, lo, hi = _truncated(f.t_conj, f.t_conj_sigma, a, b)
    out.update(t=mean, lo=lo, hi=hi,
               method="astrometric conjunction cut to the dip cadence" + ("s" if len(sig) > 1 else ""))
    if len(sig) == 2 and abs(sig[1]["start"] - sig[0]["start"] - cadence_s) < 1:
        f1, f2 = sig[0], sig[1]
        ts = sig[1]["start"] + (f2["f"] - f1["f"]) * cadence_s / 2
        ss = cadence_s / 2 * math.hypot(f1["sigma"], f2["sigma"])
        wa, ws = 1 / max(f.t_conj_sigma, 1e-3) ** 2, 1 / max(ss, 1e-3) ** 2
        out.update(split=ts, split_sigma=ss, t=(wa * f.t_conj + ws * ts) / (wa + ws),
                   method="astrometric conjunction and the split dip, weighted")
        sc = 1 / math.sqrt(wa + ws)
        out.update(lo=out["t"] - sc, hi=out["t"] + sc)
    return out


def miss_floor(f: Fit, cadence_s: float, diameter_km: Optional[float], delta_au: Optional[float],
               log=print) -> None:
    """A dip proves the occultation, so the true miss (from TESS) is below the asteroid's angular
    radius: what the fit's miss exceeds it by is systematic error across the track, taken for the
    along-track error too (time = that / speed) and added to t_conj's sigma; best time redone.

    Args:
        f (Fit): the fit; `miss_floor`, `t_conj_sigma` and `best` are changed in place. Nothing happens
            without a dip of 3 sigma.
        cadence_s (float): the cadence in s.
        diameter_km (float | None): the asteroid's diameter in km (None: radius 0).
        delta_au (float | None): its distance from TESS in au (None: radius 0).
        log (Callable[[str], None]): takes messages.
    """
    if not any(d["z"] >= 3 for d in f.dips):
        return
    r_arcsec = 0.0
    if diameter_km and delta_au:
        r_arcsec = diameter_km / 2 / (delta_au * AU_KM) * 206264.806
    excess_px = max(abs(f.miss_px) * tc.PIXEL_ARCSEC - r_arcsec, 0.0) / tc.PIXEL_ARCSEC
    excess_px = excess_px if excess_px > 2 * f.miss_sigma_px else 0.0
    t_sys = excess_px / f.speed_px_s
    f.miss_floor = {"radius_arcsec": r_arcsec, "excess_px": excess_px, "time_s": t_sys}
    if t_sys > 0:
        f.t_conj_sigma = math.hypot(f.t_conj_sigma, t_sys)
        f.best = best_time(f, cadence_s)
        log(f"the miss {abs(f.miss_px) * tc.PIXEL_ARCSEC:.2f}\" exceeds the asteroid's radius "
            f"{r_arcsec:.3f}\" by {excess_px:.3f} px: systematic, also along the track -> +- {t_sys:.0f} s; "
            f"conjunction +- {f.t_conj_sigma:.0f} s in all")


def depth_check(f: Fit, cube: tc.Cube, diameter_km: Optional[float], duration_s: Optional[float],
                delta_au: Optional[float]) -> dict:
    """Expected depth for the duration (CRM-aware) and the chord the measured depth implies.

    Args:
        f (Fit): the fit.
        cube (tesscut.Cube): the series (cadence and cosmic-ray removal).
        diameter_km (float | None): the asteroid's diameter in km, for the longest event.
        duration_s (float | None): the event's duration in s, instead of the diameter.
        delta_au (float | None): the asteroid's distance from TESS in au.

    Returns:
        dict: what the inputs allow of 'shadow_speed_km_s', 'duration_s', 'expected_f_min' / '_mean' /
            '_max' (missing shares, 0-1), 'observed_f', 'duration_from_depth_s', 'chord_from_depth_km'.
    """
    out = {}
    v_km_s = None
    if delta_au:
        v_km_s = f.speed_px_s * tc.PIXEL_ARCSEC / 206264.806 * delta_au * AU_KM
        out["shadow_speed_km_s"] = v_km_s
    if duration_s is None and diameter_km and v_km_s:
        duration_s = diameter_km / v_km_s
    sig = [d for d in f.dips if d["z"] >= 3]
    f_obs = sum(d["f"] for d in sig) if sig else None
    if duration_s:
        lo, mean, hi = depth_range(duration_s, cube.cadence_s, cube.header)
        out.update(duration_s=duration_s, expected_f_min=lo, expected_f_mean=mean, expected_f_max=hi)
    if f_obs is not None:
        out["observed_f"] = f_obs
        grid = np.linspace(0.5, min(cube.cadence_s, 600), 240)
        means = np.array([depth_range(d, cube.cadence_s, cube.header, 80)[1] for d in grid])
        dur = float(np.interp(f_obs, means, grid))
        out["duration_from_depth_s"] = dur
        if v_km_s:
            out["chord_from_depth_km"] = dur * v_km_s
    return out


# ---------------------------------------------------------------- figure

def figure(f: Fit, path: Path, title: str = "") -> Path:
    """Draw the result: data, model and residual of the deepest cadence, the star's and the asteroid's
    light curves, and the constraints on the centre time.

    Args:
        f (Fit): the fit.
        path (Path): the picture to write (format from its suffix).
        title (str): the figure's title.

    Returns:
        Path: path.
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    st, cv = f.stamp, f.curves
    best = f.best
    t0 = best.get("t", f.t_conj)
    tm = (cv["mid"] - t0) / 60.0
    kd = max(f.dips, key=lambda d: d["z"])["index"]
    fig = plt.figure(figsize=(12, 8.5))
    gs = fig.add_gridspec(3, 3, height_ratios=[1.1, 1, 1])
    ext = (st["x0"] - 0.5, st["x0"] + st["n"] - 0.5, st["y0"] - 0.5, st["y0"] + st["n"] - 0.5)
    d, m = st["data"][kd], st["model"][kd]
    vmin, vmax = np.nanmin(d), np.nanmax(d)
    for i, (img, name) in enumerate(((d, "data"), (m, "model"), (d - m, "residual"))):
        ax = fig.add_subplot(gs[0, i])
        kw = {"vmin": vmin, "vmax": vmax} if i < 2 else {}
        im = ax.imshow(img, origin="lower", extent=ext, cmap="gray" if i < 2 else "coolwarm", **kw)
        ax.plot(*f.star_xy, "+", color="red", ms=12)
        ax.plot(*st["ast_xy"][kd], "x", color="orange", ms=9)
        ax.set_title(f"{name}, cadence {kd + 1} ({tc.format_utc(cv['mid'][kd])[11:19]} mid)", fontsize=9)
        fig.colorbar(im, ax=ax, fraction=0.046)
    ax1 = fig.add_subplot(gs[1, :2])
    ax1.step(tm, cv["star"], where="mid", color="k", lw=0.9, label="star (asteroid, background removed)")
    for dd in f.dips:
        ax1.errorbar((cv["mid"][dd["index"]] - t0) / 60.0, 1 - dd["f"], yerr=dd["sigma"], fmt="o",
                     color="tab:red" if dd["z"] >= 3 else "tab:grey", ms=4)
    ax1.set_ylabel("star flux / S")
    ax1.set_xlim(-90, 90)
    ax1.set_xlabel("minutes from the best centre time")
    ax1.legend(fontsize=8, loc="lower left")
    ax1.axvline(0, color="tab:blue", lw=0.8)
    ax2 = fig.add_subplot(gs[2, :2])
    ax2.plot(tm, cv["asteroid_flux"], color="tab:orange", label="asteroid flux / star")
    ax2b = ax2.twinx()
    ax2b.plot(tm, cv["dist_px"], color="tab:green", lw=0.8, label="distance (px)")
    ax2.set_ylabel("asteroid / star", color="tab:orange")
    ax2b.set_ylabel("distance, TESS px", color="tab:green")
    ax2.set_xlabel(f"minutes from {tc.format_utc(t0, 1)} UTC (best centre time)")
    ax3 = fig.add_subplot(gs[1:, 2])
    tt = np.linspace(-1.0, 1.0, 801) * max(4 * f.t_conj_sigma, 400) + f.t_conj
    g = np.exp(-0.5 * ((tt - f.t_conj) / max(f.t_conj_sigma, 1e-3)) ** 2)
    ax3.plot((tt - t0), g, color="tab:blue", label=f"asteroid track: +-{f.t_conj_sigma:.0f} s")
    if "window" in best:
        a, b = best["window"]
        ax3.axvspan(a - t0, b - t0, color="tab:red", alpha=0.15, label="dip cadence(s)")
    if "split" in best:
        ax3.axvline(best["split"] - t0, color="tab:red", ls="--", label="split dip")
    ax3.axvline(0, color="k", lw=0.8)
    ax3.axvspan(best["lo"] - t0, best["hi"] - t0, color="k", alpha=0.1, label="best, 68 %")
    ax3.set_xlabel("s from the best centre time")
    ax3.set_yticks([])
    ax3.legend(fontsize=8)
    txt = [f"best centre {tc.format_utc(t0, 1)} UTC  (-{t0 - best['lo']:.0f} / +{best['hi'] - t0:.0f} s)",
           f"astrometric {tc.format_utc(f.t_conj, 1)} +- {f.t_conj_sigma:.0f} s",
           f"miss {abs(f.miss_px) * tc.PIXEL_ARCSEC:.2f}\" +- {f.miss_sigma_px * tc.PIXEL_ARCSEC:.2f}\""]
    txt += [f"dip cadence {dd['frame']}: {100 * dd['f']:.2f} +- {100 * dd['sigma']:.2f} %"
            for dd in f.dips if dd["z"] >= 3]
    if f.depth.get("expected_f_mean") is not None:
        txt.append(f"expected for {f.depth['duration_s']:.1f} s (CRM): {100 * f.depth['expected_f_min']:.1f}"
                   f" .. {100 * f.depth['expected_f_max']:.1f} %")
    if f.depth.get("chord_from_depth_km"):
        txt.append(f"chord from depth ~ {f.depth['chord_from_depth_km']:.0f} km")
    ax3.text(0.02, 0.02, "\n".join(txt), transform=ax3.transAxes, fontsize=7.5, va="bottom",
             family="monospace")
    fig.suptitle(title, fontsize=11)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return path


# ---------------------------------------------------------------- from a tesscut folder

def load(folder_or_json: str | Path) -> tuple[dict, Path]:
    """Read the .tesscut.json of a fetched series.

    Args:
        folder_or_json (str | Path): the frame folder or the .tesscut.json itself.

    Returns:
        tuple[dict, Path]: its content and its path.

    Raises:
        FileNotFoundError: there is no such file.
    """
    p = Path(folder_or_json)
    if p.is_dir():
        p = p.with_suffix(".tesscut.json")
    elif p.suffix != ".json":
        p = p.parent / (p.name + ".tesscut.json")
    if not p.exists():
        raise FileNotFoundError(f"{p}: run pystarlight tesscut with --asteroid first")
    return json.loads(p.read_text()), p


def run(folder_or_json, stamp: int = 7, diameter_km: Optional[float] = None,
        duration_s: Optional[float] = None, prf: str = "auto", log=print) -> tuple[Fit, Path, Path]:
    """Fit a fetched series and write <folder>.tessocc.json and <folder>-tessocc.png.

    Args:
        folder_or_json (str | Path): the frame folder of `pystarlight tesscut --asteroid`, or its
            .tesscut.json.
        stamp (int): edge length of the stamp around the star in TESS pixels.
        diameter_km (float | None): the asteroid's diameter in km: expected depth and the miss floor.
        duration_s (float | None): the event's duration in s for the expected depth, instead of the
            diameter.
        prf (str): 'auto', 'tess' or 'gauss', as in `model_psf`.
        log (Callable[[str], None]): takes messages.

    Returns:
        tuple[Fit, Path, Path]: the fit, the JSON file and the figure.

    Raises:
        FileNotFoundError: there is no .tesscut.json.
        ValueError: the series was fetched without an asteroid, or it cannot be fitted (see `fit`).
    """
    info, jpath = load(folder_or_json)
    if "asteroid" not in info:
        raise ValueError("the tesscut result has no asteroid (fetch with --asteroid)")
    cube = tc.read_cube(info["cube"], info.get("source", ""))
    req = info["request"]
    ev = tc.parse_utc(req["event"])
    idx = tc.select(cube, ev - req["hours"] * 3600, ev + req["hours"] * 3600, req.get("keep_flagged", False))
    hz = info["asteroid"]["horizons"]
    track = [(h.get("unix") if h.get("unix") is not None else tc.parse_utc(h["utc"]), h["ra"], h["dec"])
             for h in hz]
    star = (info["target"]["ra"], info["target"]["dec"])
    neighbours = []
    try:                                     # TIC stars around (the star's own entry excluded in fit)
        ep = 1970.0 + ev / (365.25 * 86400.0)
        tmag = None
        for st in tc.tic_cone(star[0], star[1], (stamp / 2 + 3) * tc.PIXEL_ARCSEC, ep, 18.0):
            neighbours.append((st["ra"], st["dec"], st["tmag"], st["name"]))
            if st["name"] == info["target"]["name"]:
                tmag = st["tmag"]
        if tmag is None and neighbours:
            tmag = min(nb[2] for nb in neighbours)
        neighbours = [nb for nb in neighbours if nb[2] <= tmag + NEIGHBOUR_DMAG]
    except Exception as e:
        log(f"MAST TIC (neighbours): {e}; the star is fitted alone")
    f = fit(cube, idx, star, track, stamp, log, prf, neighbours=neighbours)
    deltas = [h.get("delta_au") for h in hz if h.get("delta_au")]
    delta_au = float(np.median(deltas)) if deltas else None
    f.depth = depth_check(f, cube, diameter_km, duration_s, delta_au)
    miss_floor(f, cube.cadence_s, diameter_km, delta_au, log)
    b = f.best
    log(f"best centre time {tc.format_utc(b['t'], 1)} UTC "
        f"(-{b['t'] - b['lo']:.0f} / +{b['hi'] - b['t']:.0f} s): "
        f"{b['method']}")
    for d in f.dips:
        log(f"  cadence {d['frame']:4d} {tc.format_utc(d['start'], 0)[11:]} start: missing "
            f"{100 * d['f']:+6.2f} +- {100 * d['sigma']:.2f} % ({d['z']:+.1f} sigma)")
    if f.depth:
        dd = f.depth
        if "expected_f_mean" in dd:
            log(f"expected depth for {dd['duration_s']:.1f} s with the cosmic-ray removal: "
                f"{100 * dd['expected_f_min']:.2f} .. {100 * dd['expected_f_max']:.2f} % "
                f"(mean {100 * dd['expected_f_mean']:.2f} %)")
        if "chord_from_depth_km" in dd:
            log(f"the measured depth means ~{dd['duration_from_depth_s']:.1f} s = "
                f"~{dd['chord_from_depth_km']:.0f} km chord at {dd['shadow_speed_km_s']:.2f} km/s")
    base = jpath.with_name(jpath.name[: -len(".tesscut.json")])
    out_json = base.with_name(base.name + ".tessocc.json")
    out_png = base.with_name(base.name + "-tessocc.png")
    rep = {"star": info["target"], "asteroid": info["asteroid"]["name"], "sector": info.get("sector"),
           "stamp_px": f.stamp["n"], "psf": getattr(f.psf, "where", None) or f.psf.__dict__,
           "star_xy": f.star_xy, "star_flux_e_s": f.star_flux,
           "offset_along_px": f.offset_along, "offset_across_px": f.offset_across,
           "offset_sigma_px": [float(math.sqrt(f.offset_cov[i, i])) for i in range(2)],
           "conjunction_utc": tc.format_utc(f.t_conj, 2), "conjunction_sigma_s": f.t_conj_sigma,
           "miss_arcsec": abs(f.miss_px) * tc.PIXEL_ARCSEC,
           "miss_sigma_arcsec": f.miss_sigma_px * tc.PIXEL_ARCSEC,
           "speed_px_per_h": f.speed_px_s * 3600, "chi2_red": f.chi2_red, "star_prf_fit": f.star_fit,
           "conjunction_systematic_s": f.systematic_s, "miss_floor": f.miss_floor,
           "dips": [{**d, "start_utc": tc.format_utc(d["start"], 2)} for d in f.dips],
           "best": {k: (tc.format_utc(v, 2) if k in ("t", "lo", "hi", "astrometric", "split") else v)
                    for k, v in f.best.items() if k != "window"}
           | ({"window_utc": [tc.format_utc(x, 2) for x in f.best["window"]]} if "window" in f.best else {}),
           "depth": f.depth, "times": "UTC at the spacecraft (TESS), as seen from TESS",
           "model": "PSF core + halo, asteroid track (Horizons from TESS) + offset, spline flux, background "
                    "per cadence, free dips; see pystarlight/tessocc.py"}
    out_json.write_text(json.dumps(rep, indent=1, default=float))
    figure(f, out_png,
           f"{info['asteroid']['name']} occults {info['target']['name']}, TESS S{info.get('sector')}")
    log(f"wrote {out_json.name}, {out_png.name}")
    return f, out_json, out_png


def main(argv=None) -> int:
    """Command line of `pystarlight tessocc` (module doc).

    Args:
        argv (list[str] | None): arguments without the program name (None: sys.argv).

    Returns:
        int: exit code, 1 after an error (printed to stderr).

    Raises:
        SystemExit: wrong arguments, or --help.
    """
    ap = argparse.ArgumentParser(prog="pystarlight tessocc", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", help="a folder from pystarlight tesscut --asteroid (or its .tesscut.json)")
    ap.add_argument("--stamp", type=int, default=7, help="stamp size around the star, TESS px")
    ap.add_argument("--diameter-km", type=float, help="asteroid diameter: the longest event, expected depth")
    ap.add_argument("--duration-s", type=float, help="event duration instead of the diameter")
    ap.add_argument("--prf", choices=("auto", "tess", "gauss"), default="auto",
                    help="PSF model: MAST's TESS PRF (auto: else the Gaussian) or the Gaussian")
    a = ap.parse_args(argv)
    try:
        run(a.folder, a.stamp, a.diameter_km, a.duration_s, a.prf)
    except (ValueError, FileNotFoundError, LookupError) as e:
        print(f"pystarlight tessocc: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
