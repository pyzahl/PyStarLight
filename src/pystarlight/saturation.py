"""Saturated stars: found per aperture and frame, and kept out of the evaluation.

NEW CODE. A star whose brightest pixel reaches the ADC's full scale is clipped: its measured
flux is too low, and by an amount that follows the seeing (a sharper image clips more), so it
neither normalises the target (the ensemble wobbles with the seeing, clouds dim it less) nor
gives a magnitude zero point. Both photometry modes lose flux; optimal extraction more than
the circle (its weights are largest in the clipped core). Such stars are not repaired (no
masking of the core): they are left out of the references, check-star comparisons and the
zero point, with a warning. Tracking still uses them (a clipped star is still symmetric).

    level, how = full_scale(metadata, dtype)        # e.g. (4095, '12-bit (IMAGE-BIT-DEPTH)')
    rep = report(lc, level)                          # {name: fraction of frames saturated}
"""

from __future__ import annotations

from typing import Optional

import numpy as np

FRACTION = 0.9          # a pixel at >= this x full scale counts as saturated (non-linear before)
MAX_FRACTION = 0.01     # a star saturated in more frames than this is left out of the evaluation


def full_scale(metadata: Optional[dict], max_value=None) -> tuple[Optional[float], str]:
    """The full-scale pixel value as the recording itself states it.

    From its bit depth (RAVF IMAGE-BIT-DEPTH, SER PixelDepthPerPlane, FITS BITPIX ...) or the
    reader's max_value (ADV MaxPixelValue). ASTRID RAVF (10 bit left-aligned in 16) states none.

    Args:
        metadata (dict | None): the recording's header values (keys in any case).
        max_value (float | None): the reader's maximum pixel value, if it has one.

    Returns:
        tuple[float | None, str]: (full scale, how it is known), (None, '') when not stated.
    """
    if max_value:
        return float(max_value), 'MaxPixelValue'
    m = {str(k).upper(): v for k, v in (metadata or {}).items()}
    for key in ('IMAGE-BIT-DEPTH', 'PIXELDEPTHPERPLANE', 'IMAGE-BITPIX', 'BITPIX', 'BITPIX-DEPTH'):
        try:
            bits = int(float(m[key]))
        except (KeyError, TypeError, ValueError):
            continue
        if 1 < bits <= 32:
            return float(2 ** bits - 1), f'{bits}-bit ({key})'
    return None, ''


def ceiling(peaks: np.ndarray, min_repeats: int = 5) -> Optional[float]:
    """A clip level seen in the data: the highest brightest-pixel value, when it occurs exactly in at
    least min_repeats frames (a clipped star hits the same number again and again).

    Args:
        peaks (numpy.ndarray): brightest-pixel values (any apertures, any frames).
        min_repeats (int): how often the top value must occur.

    Returns:
        float | None: the ceiling, None when there is none.
    """
    p = np.asarray(peaks, dtype=float)
    p = p[np.isfinite(p)]
    if not p.size:
        return None
    top = p.max()
    return float(top) if top > 0 and np.count_nonzero(p == top) >= min_repeats else None


def level_of(lc, metadata=None, dtype=None, max_value=None) -> tuple[Optional[float], str]:
    """The saturation level for a run.

    The recording's full scale (full_scale), else a ceiling the apertures' brightest pixels keep
    hitting (right-aligned data without a depth), else the data type's (255 for 8 bit, 65535 for 16:
    left-aligned data, e.g. ASTRID).

    Args:
        lc (LightCurves): the run (its 'maxpx' columns).
        metadata (dict | None): header values; None: lc.metadata.
        dtype (numpy.dtype | None): the frames' data type.
        max_value (float | None): the reader's maximum pixel value.

    Returns:
        tuple[float | None, str]: (level, how it is known), (None, '') when unknown.
    """
    level, how = full_scale(metadata if metadata is not None else getattr(lc, 'metadata', {}), max_value)
    if level is not None:
        return level, how
    peaks = np.concatenate([np.asarray(lc[n]['maxpx'], dtype=float) for n in lc.names
                            if 'maxpx' in lc.columns[n]] or [np.zeros(0)])
    top = ceiling(peaks)
    if top is not None:
        return top, 'ceiling in the data'
    if dtype is not None and np.dtype(dtype).kind == 'u':
        return float(np.iinfo(np.dtype(dtype)).max), f'{np.dtype(dtype).itemsize * 8}-bit data'
    return None, ''


def report(lc, level: Optional[float], names=None, fraction: float = FRACTION) -> dict:
    """How often each aperture's brightest pixel reaches the saturation level.

    Args:
        lc (LightCurves): the run (its 'maxpx' columns).
        level (float | None): the saturation level (level_of); None / 0: not known.
        names (iterable of str | None): apertures to report; None: all.
        fraction (float): a pixel at >= fraction x level counts as saturated.

    Returns:
        dict: {aperture: fraction of its frames saturated}; {} when the level is not known.
    """
    if not level:
        return {}
    out = {}
    for n in names or lc.names:
        if n not in lc.columns or 'maxpx' not in lc.columns[n]:
            continue
        p = np.asarray(lc[n]['maxpx'], dtype=float)
        ok = np.isfinite(p)
        out[n] = float(np.count_nonzero(p[ok] >= fraction * level) / max(1, np.count_nonzero(ok)))
    return out


def split(names, rep: dict, max_fraction: float = MAX_FRACTION) -> tuple[list, list]:
    """Split apertures into kept and left out (saturated in too many frames).

    Args:
        names (iterable of str): aperture names.
        rep (dict): report()'s {aperture: fraction of frames saturated}.
        max_fraction (float): left out when saturated in more than this fraction of frames.

    Returns:
        tuple[list, list]: (names kept, names left out), each in the given order.
    """
    bad = [n for n in names if rep.get(n, 0.0) > max_fraction]
    return [n for n in names if n not in bad], bad


def describe(rep: dict, names=None) -> str:
    """'ref2 72 %, check1 3 %' for the apertures with saturated frames.

    Args:
        rep (dict): report()'s {aperture: fraction of frames saturated}.
        names (iterable of str | None): only these apertures; None: all.

    Returns:
        str: the list, '' when none is saturated.
    """
    return ', '.join(f'{n} {100 * f:.0f} %' for n, f in rep.items()
                     if f > 0 and (names is None or n in names))
