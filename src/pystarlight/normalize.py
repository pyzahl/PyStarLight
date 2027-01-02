"""Light-curve normalisation with reference stars.

NEW CODE: PyMovie itself only extracts raw signals and leaves normalisation to PyOTE.
This follows the usual PyOTE practice: divide the target by a smoothed reference,
then scale so the reference's average level is kept.
"""

from __future__ import annotations

from typing import Optional, Sequence

import numpy as np
from scipy.signal import savgol_filter


def combine_references(refs: Sequence[np.ndarray], weights: Optional[Sequence[float]] = None) -> np.ndarray:
    """Weighted sum of several reference-star signals (equal weights by default).

    Args:
        refs (sequence of numpy.ndarray): the signals, one array per star, all of the same length.
        weights (sequence of float | None): weight per star; None: 1 each.

    Returns:
        numpy.ndarray: the combined signal per row.
    """
    refs = np.asarray(refs, dtype=float)
    w = np.ones(len(refs)) if weights is None else np.asarray(weights, dtype=float)
    return np.tensordot(w, refs, axes=1)


def smooth(y: np.ndarray, window: int, method: str = 'savgol', polyorder: int = 2) -> np.ndarray:
    """Smooth a reference curve.

    Args:
        y (numpy.ndarray): the values.
        window (int): window length in rows (made odd and at most len(y)); <= 1 returns y unchanged.
        method (str): 'savgol' (Savitzky-Golay), 'mean' (running mean) or 'median' (running median).
        polyorder (int): polynomial order of the Savitzky-Golay filter.

    Returns:
        numpy.ndarray: the smoothed values, same length as y.

    Raises:
        ValueError: an unknown method.
    """
    y = np.asarray(y, dtype=float)
    if window <= 1:
        return y
    window = min(window | 1, len(y) - (1 - len(y) % 2))   # odd and <= len(y)
    if method == 'savgol':
        return savgol_filter(y, window, min(polyorder, window - 1), mode='interp')
    pad = window // 2
    yp = np.pad(y, pad, mode='edge')
    if method == 'mean':
        return np.convolve(yp, np.ones(window) / window, mode='valid')
    if method == 'median':
        from numpy.lib.stride_tricks import sliding_window_view
        return np.median(sliding_window_view(yp, window), axis=1)
    raise ValueError(method)


def normalize(target: np.ndarray, reference: np.ndarray, window: int = 101,
              method: str = 'savgol', min_ref_fraction: float = 0.05) -> np.ndarray:
    """target * mean(ref_s) / ref_s, ref_s = smoothed reference.

    Removes transparency changes and clouds common to both stars while keeping the target in its
    own units. Points where the smoothed reference falls below min_ref_fraction of its median are
    set to NaN (cloud, star lost).

    Args:
        target (numpy.ndarray): the target's signal per row.
        reference (numpy.ndarray): the reference signal per row (one star or combined).
        window (int): smoothing window of the reference in rows (`smooth`).
        method (str): smoothing method (`smooth`).
        min_ref_fraction (float): smoothed reference below this x its median -> NaN.

    Returns:
        numpy.ndarray: the normalised target per row, in the target's units.
    """
    target = np.asarray(target, dtype=float)
    ref_s = smooth(reference, window, method)
    bad = ref_s < min_ref_fraction * np.nanmedian(ref_s)
    ref_s = np.where(bad, np.nan, ref_s)
    return target * np.nanmean(ref_s) / ref_s


def relative_flux(target: np.ndarray, reference: np.ndarray) -> np.ndarray:
    """Plain ratio target / reference (differential photometry).

    Args:
        target (numpy.ndarray): the target's signal per row.
        reference (numpy.ndarray): the reference signal per row.

    Returns:
        numpy.ndarray: target / reference per row.
    """
    return np.asarray(target, dtype=float) / np.asarray(reference, dtype=float)


def delta_magnitude(ratio: np.ndarray, reference_mag: Optional[float] = None) -> np.ndarray:
    """-2.5 log10(ratio); add reference_mag to get the target magnitude.

    Args:
        ratio (numpy.ndarray): flux ratios target / reference.
        reference_mag (float | None): the reference's magnitude, added when given.

    Returns:
        numpy.ndarray: magnitude differences (or magnitudes); NaN / inf where ratio <= 0.
    """
    with np.errstate(divide='ignore', invalid='ignore'):
        dm = -2.5 * np.log10(np.asarray(ratio, dtype=float))
    return dm if reference_mag is None else dm + reference_mag


def baseline_normalize(y: np.ndarray, baseline: slice | np.ndarray) -> np.ndarray:
    """Scale so the median over the baseline (a slice or boolean mask) is 1.0.

    Args:
        y (numpy.ndarray): the values.
        baseline (slice | numpy.ndarray): the baseline rows: a slice or a boolean mask.

    Returns:
        numpy.ndarray: y / median(y[baseline]).
    """
    y = np.asarray(y, dtype=float)
    return y / np.nanmedian(y[baseline])


def snr(y: np.ndarray, baseline: slice | np.ndarray) -> float:
    """Baseline mean / baseline std: the usual occultation-quality figure.

    Args:
        y (numpy.ndarray): the values.
        baseline (slice | numpy.ndarray): the baseline rows: a slice or a boolean mask.

    Returns:
        float: mean / standard deviation of y over the baseline (NaN-aware).
    """
    b = np.asarray(y, dtype=float)[baseline]
    return float(np.nanmean(b) / np.nanstd(b))


def magnitudes(signals: dict, references: Sequence[str], ref_mags: Optional[dict] = None,
               window: int = 101, method: str = 'savgol') -> tuple[dict, bool]:
    """Magnitude curves on the scale of the references' catalogue magnitudes.

    The references with a magnitude (ref_mags, e.g. Gaia G) form one ensemble star of magnitude
    -2.5 log10(sum 10^(-0.4 m)), whose summed signal (smoothed over `window` rows, as in normalize)
    gives each row's zero point, so clouds and extinction drop out as in the normalised curve.
    Without any reference magnitude the curves are relative to the ensemble (0 = as bright as all
    references together). Rows without positive signal are NaN.

    Math slides: gscale.

    Args:
        signals (dict): {name: signal per row}, the references included.
        references (sequence of str): names of the reference stars.
        ref_mags (dict | None): {reference name: catalogue magnitude}; None or empty: relative.
        window (int): smoothing window of the ensemble in rows.
        method (str): smoothing method (`smooth`).

    Returns:
        tuple[dict, bool]: ({name: magnitudes per row}, calibrated: True when on the catalogue scale).
    """
    ens, m_ens, calibrated = ensemble(signals, references, ref_mags, window, method)
    out = {}
    with np.errstate(divide='ignore', invalid='ignore'):
        for name, s in signals.items():
            s = np.asarray(s, dtype=float)
            out[name] = np.where(s > 0, m_ens - 2.5 * np.log10(s / ens), np.nan)
    return out, calibrated


def ensemble(signals: dict, references: Sequence[str], ref_mags: Optional[dict] = None,
             window: int = 101, method: str = 'savgol') -> tuple[np.ndarray, float, bool]:
    """The smoothed ensemble of the references and its magnitude, as used by magnitudes.

    A signal s has the magnitude m_ens - 2.5 log10(s / ensemble), so s / ensemble is its flux on a
    linear scale (also for s <= 0, e.g. an occulted star, which has no magnitude). Only the references
    with a catalogue magnitude form the ensemble when any has one.

    Math slides: gscale.

    Args:
        signals (dict): {name: signal per row}.
        references (sequence of str): names of the reference stars.
        ref_mags (dict | None): {reference name: catalogue magnitude}.
        window (int): smoothing window in rows.
        method (str): smoothing method (`smooth`).

    Returns:
        tuple[numpy.ndarray, float, bool]: (ensemble signal per row, NaN where <= 0; its magnitude
        m_ens (0 when not calibrated); calibrated).

    Raises:
        ValueError: no reference stars.
    """
    with_mag = [r for r in references if ref_mags and ref_mags.get(r) is not None]
    used = with_mag or list(references)
    if not used:
        raise ValueError('no reference stars to normalise with')
    ens = smooth(combine_references([signals[r] for r in used]), window, method)
    ens = np.where(ens > 0, ens, np.nan)
    m_ens = -2.5 * np.log10(sum(10 ** (-0.4 * ref_mags[r]) for r in with_mag)) if with_mag else 0.0
    return ens, float(m_ens), bool(with_mag)
