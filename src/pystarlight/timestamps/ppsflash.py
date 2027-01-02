"""GPS 1PPS LED flash timing: frame times from a GPS-driven LED that lights the field once a second.

NEW CODE. An LED driven by a GPS receiver's timepulse (u-blox default: on at each full UTC second,
for 100 ms) shines into the optics: every frame that sees the flash is brighter by a roughly fixed
amount. How much depends on the LED and how it reaches the sensor, so the level is measured from the
recording itself, never assumed.

Per frame: the level is a trimmed mean of the frame (or of a region), the baseline a running median
without the flash frames, the excess = level - baseline. A flash is a run of frames whose excess
stands > `DETECT_SIGMA` x the noise above it; its full-on amplitude A comes from the frames inside the
run (lit for their whole exposure). The frames at its ends are lit for a part of their exposure, share
s = excess / A, which places the edge inside that exposure (start a, length T):

    rising edge  t_on  = a + T (1 - s)        falling edge  t_off = a + T s

An edge between two exposures (dead time, both frames 0 / 1) is only known to lie in that gap: the
middle of the gap is taken, its error is gap / sqrt(12). With the pulse length W known, t_off - W is a
second estimate of the same second mark; the two are averaged when they agree.

The frames need a provisional time scale that is right to well within half a second at each flash:
- 'stamps': the recording's own time stamps (camera clock, PC clock, NTP, a driver's buffer times):
  the flashes then measure the stamps' offset (and its drift) from UTC; dropped frames are already
  in the stamps;
- 'start': a start time typed in for frame 0 and the frame rate: the flashes give the true time of
  each second, frames between flashes are interpolated, and a second with fewer frames than the
  others shows dropped frames (where in that second cannot be told).
Each flash's edge is assigned to the nearest UTC second after removing the common offset (circular
mean of all edges' fractional seconds), so the provisional times may be off by up to +-0.5 s as a
whole; an error of whole seconds cannot be seen. Flashes off the second grid (a car's lights, a
satellite glint) are left out.

The offset model `offset(t)` (provisional minus UTC) is either a straight line through all flashes
('line': a steady clock; smooths the edge noise) or linear between neighbouring flashes ('interp':
dropped frames, a wandering clock). 'auto' takes the line when its residuals are not larger than the
edges' own errors (x 2).

Rolling shutter: the frame level averages all rows, so the times found belong to the middle row of
the region measured. Give the region (`roi`) around the target's rows for the target's own times.

The exposure T: given, else the recording's (EXPOSURE-S, INSTRUMENT-SHUTTER, EXPTIME), else measured
from flashes with both edges partial (needs W), else the frame interval (video: exposure = frame).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional, Sequence

import numpy as np

from .timing import parse_time

PULSE_S = 0.1          # u-blox timepulse default length (UBX-CFG-TP5)
DETECT_SIGMA = 6.0     # a flash frame stands this many noise sigmas above the baseline
PARTIAL_SIGMA = 3.0    # an end frame counts as partly lit above this many sigmas (of its share)
TRIM = 0.005           # the brightest pixels left out of the frame level (stars, hot pixels)


# --------------------------------------------------------------------------- frame levels

def frame_level(image: np.ndarray, roi: Optional[Sequence[int]] = None, step: int = 4) -> float:
    """The frame's brightness: mean of every `step`-th pixel without the brightest TRIM share.

    Args:
        image (np.ndarray): the frame, 2-D.
        roi (sequence of int | None): (x0, y0, x1, y1) region, pixel coordinates, end exclusive.
        step (int): sample every step-th row and column (speed; the flash lights the whole region).

    Returns:
        float: the level in counts.
    """
    if roi is not None:
        x0, y0, x1, y1 = (int(v) for v in roi)
        image = image[y0:y1, x0:x1]
    a = np.asarray(image[::step, ::step], dtype=np.float64).ravel()
    if a.size == 0:
        return float('nan')
    k = int(a.size * (1 - TRIM))
    if 0 < k < a.size:
        a = np.partition(a, k)[:k]
    return float(a.mean())


def unix_time(date: Optional[str], time: Optional[str]) -> float:
    """'YYYY-MM-DD' + 'HH:MM:SS.ffff' (UTC) -> Unix seconds; NaN without both.

    Args:
        date (str | None): the date.
        time (str | None): the time of day.

    Returns:
        float: seconds since 1970-01-01 UTC, or NaN.
    """
    sec = parse_time(time)
    if not date or not math.isfinite(sec):
        return float('nan')
    try:
        d = datetime.strptime(date.strip()[:10], '%Y-%m-%d').replace(tzinfo=timezone.utc)
    except ValueError:
        return float('nan')
    return d.timestamp() + sec


def parse_utc(text: str, date: Optional[str] = None) -> float:
    """A typed UTC time -> Unix seconds: 'YYYY-MM-DDTHH:MM:SS[.f]' (or with a space), or 'HH:MM:SS[.f]'
    with `date`.

    Args:
        text (str): the time.
        date (str | None): 'YYYY-MM-DD' for a time without a date.

    Returns:
        float: Unix seconds.

    Raises:
        ValueError: not a time, or no date.
    """
    t = text.strip().rstrip('Z')
    if 'T' in t or ' ' in t:
        d, tod = t.replace(' ', 'T', 1).split('T', 1)
    else:
        d, tod = date, t
    if not d:
        raise ValueError(f'{text!r}: no date (give YYYY-MM-DDTHH:MM:SS)')
    u = unix_time(d, tod)
    if not math.isfinite(u):
        raise ValueError(f'{text!r} is not a UTC time')
    return u


def format_utc(u: float) -> tuple[str, str]:
    """Unix seconds -> ('YYYY-MM-DD', 'HH:MM:SS.ffffff').

    Args:
        u (float): Unix seconds.

    Returns:
        tuple[str, str]: date and time of day, UTC.
    """
    whole = math.floor(u)
    us = int(round((u - whole) * 1e6))
    if us >= 1000000:
        whole, us = whole + 1, us - 1000000
    d = datetime.fromtimestamp(whole, tz=timezone.utc)
    return d.strftime('%Y-%m-%d'), d.strftime('%H:%M:%S') + f'.{us:06d}'


def exposure_of(metadata: dict) -> Optional[float]:
    """The exposure in seconds as the recording states it (EXPOSURE-S, INSTRUMENT-SHUTTER in ns,
    EXPTIME / EXPOSURE in s), else None.

    Args:
        metadata (dict): the reader's metadata.

    Returns:
        float | None: the exposure.
    """
    m = {str(k).upper(): v for k, v in (metadata or {}).items()}
    for key, scale in (('EXPOSURE-S', 1.0), ('INSTRUMENT-SHUTTER', 1e-9), ('EXPTIME', 1.0),
                       ('EXPOSURE', 1.0)):
        try:
            v = float(m.get(key)) * scale
        except (TypeError, ValueError):
            continue
        if v > 0 and math.isfinite(v):
            return v
    return None


# --------------------------------------------------------------------------- results

@dataclass
class Flash:
    first: int                 # first frame with flash light
    last: int                  # last frame with flash light
    amplitude: float           # full-on excess, counts
    rise: float                # rising edge, provisional time (Unix s)
    rise_err: float
    fall: float = float('nan')     # falling edge, provisional time
    fall_err: float = float('nan')
    edge: float = float('nan')     # the second mark (rise, or rise and fall - W combined)
    edge_err: float = float('nan')
    second: int = 0            # the UTC second it marks (Unix s)
    offset: float = float('nan')   # edge - second: the provisional times' error there
    used: bool = True
    note: str = ''


@dataclass
class FlashTiming:
    mode: str                  # 'stamps' or 'start'
    t_prov: np.ndarray         # provisional exposure start per frame (Unix s)
    levels: np.ndarray
    baseline: np.ndarray
    excess: np.ndarray
    noise: float               # per-frame noise of the level, counts
    interval: float            # median frame interval, s
    exposure: float            # s
    exposure_from: str
    pulse_s: float
    flashes: list[Flash] = field(default_factory=list)
    model: str = 'interp'      # 'line' or 'interp', as used
    line: tuple[float, float, float] = (0.0, 0.0, 0.0)   # offset = a + b (t - t_ref): (a, b, t_ref)
    residual_rms: float = float('nan')     # used flashes' offsets about the model, s
    gaps: list[tuple[int, int, float]] = field(default_factory=list)  # (UTC second, frames, expected)
    fps: float = float('nan')  # frames per UTC second, measured between flashes
    notes: list[str] = field(default_factory=list)
    fields: Optional[str] = None   # interlaced: 'tff' / 'bff', the series is fields (2 per frame)

    @property
    def used(self) -> list[Flash]:
        """The flashes on the second grid that the offset model uses."""
        return [f for f in self.flashes if f.used]

    def offset_at(self, t: np.ndarray | float) -> np.ndarray:
        """The provisional times' offset from UTC at provisional time t (s).

        Args:
            t (np.ndarray | float): provisional times.

        Returns:
            np.ndarray: offset(t), provisional minus UTC.
        """
        t = np.asarray(t, dtype=float)
        a, b, t_ref = self.line
        lin = a + b * (t - t_ref)
        use = self.used
        if self.model == 'line' or len(use) < 2:
            return lin
        kt = np.array([f.edge for f in use])
        ko = np.array([f.offset for f in use])
        out = np.interp(t, kt, ko)
        lo, hi = t < kt[0], t > kt[-1]          # outside: the line's slope from the end flashes
        out = np.where(lo, ko[0] + b * (t - kt[0]), out)
        return np.where(hi, ko[-1] + b * (t - kt[-1]), out)

    def corrected(self) -> np.ndarray:
        """UTC exposure start of every frame.

        Returns:
            numpy.ndarray: Unix seconds, NaN where the frame had no provisional time.
        """
        return self.t_prov - self.offset_at(self.t_prov)

    def summary(self) -> dict:
        """The result as plain values (for JSON and the report).

        Returns:
            dict: mode, frames, interval, exposure (and its source), pulse, noise, flashes found / used,
            offsets (median, min, max), drift, model, residuals, frames per second, irregular seconds,
            notes.
        """
        use = self.used
        off = np.array([f.offset for f in use]) if use else np.array([np.nan])
        return {
            'mode': self.mode, 'frames': int(len(self.t_prov)), 'fields': self.fields,
            'interval_s': self.interval,
            'exposure_s': self.exposure, 'exposure_from': self.exposure_from, 'pulse_s': self.pulse_s,
            'noise_counts': self.noise, 'flashes_found': len(self.flashes), 'flashes_used': len(use),
            'amplitude_counts': float(np.median([f.amplitude for f in use])) if use else None,
            'offset_median_s': float(np.median(off)), 'offset_min_s': float(np.min(off)),
            'offset_max_s': float(np.max(off)), 'drift_ppm': self.line[1] * 1e6, 'model': self.model,
            'residual_rms_s': self.residual_rms,
            'edge_error_median_s': float(np.median([f.edge_err for f in use])) if use else None,
            'frames_per_second': self.fps,
            'irregular_seconds': [{'second_utc': ' '.join(format_utc(s)), 'frames': n, 'expected': e}
                                  for s, n, e in self.gaps],
            'notes': list(self.notes),
        }

    def lines(self) -> list[str]:
        """The result as text lines.

        Returns:
            list[str]: the lines.
        """
        s = self.summary()
        what = f"fields ({'top' if self.fields == 'tff' else 'bottom'} field first)" if self.fields \
            else 'frames'
        out = [f"{s['frames']} {what}, interval {s['interval_s'] * 1e3:.3f} ms, exposure "
               f"{s['exposure_s'] * 1e3:.3f} ms ({s['exposure_from']}), pulse {s['pulse_s'] * 1e3:.0f} ms",
               f"flashes: {s['flashes_used']} used of {s['flashes_found']} found, level "
               f"{s['amplitude_counts'] or 0:.1f} counts over noise {s['noise_counts']:.2f}"]
        if self.used:
            out.append(f"provisional times ({self.mode}) minus UTC: median "
                       f"{s['offset_median_s'] * 1e3:+.3f} ms ({s['offset_min_s'] * 1e3:+.3f} .. "
                       f"{s['offset_max_s'] * 1e3:+.3f}), drift "
                       f"{s['drift_ppm']:+.1f} ppm")
            out.append(f"model {s['model']}: residuals {s['residual_rms_s'] * 1e3:.3f} ms rms, edge error "
                       f"{s['edge_error_median_s'] * 1e3:.3f} ms (median)")
            out.append(f"{s['frames_per_second']:.3f} frames per UTC second; irregular seconds: "
                       f"{len(self.gaps)}")
        for g in s['irregular_seconds'][:10]:
            out.append(f"  {g['second_utc']}: {g['frames']} frames, expected {g['expected']:.2f}")
        out += self.notes
        return out


# --------------------------------------------------------------------------- analysis

def _robust_sigma(x: np.ndarray) -> float:
    x = x[np.isfinite(x)]
    if x.size < 3:
        return float('nan')
    return float(1.4826 * np.median(np.abs(x - np.median(x))))


def _baseline(levels: np.ndarray, window: int) -> tuple[np.ndarray, np.ndarray, float]:
    """(baseline, flash-free mask, noise): running median of the frames without flash light."""
    from scipy.ndimage import median_filter, percentile_filter
    n = len(levels)
    window = max(5, min(window, n) | 1)
    noise = _robust_sigma(np.diff(levels)) / math.sqrt(2)      # edges are a small share of the steps
    if not noise > 0:
        noise = max(_robust_sigma(levels), 1e-9)
    base1 = percentile_filter(levels, 20, size=window, mode='nearest')
    lit = levels - base1 > DETECT_SIGMA * noise
    lit = lit | np.roll(lit, 1) | np.roll(lit, -1)               # their partly lit neighbours too
    calm = ~lit
    idx = np.flatnonzero(calm)
    if idx.size < 3:
        return base1, calm, noise
    smooth = median_filter(levels[idx], size=max(3, min(window, idx.size) | 1), mode='nearest')
    return np.interp(np.arange(n), idx, smooth), calm, noise


def _gap_edge(lo: float, hi: float, err_share: float) -> tuple[float, float]:
    """An edge somewhere in [lo, hi]: the middle and its error (uniform)."""
    if hi < lo:
        lo = hi = 0.5 * (lo + hi)
    return 0.5 * (lo + hi), math.hypot((hi - lo) / math.sqrt(12), err_share)


def _edges(a: np.ndarray, s: np.ndarray, i0: int, i1: int, T: float, W: float, sig_s: float):
    """Rising and falling edge (time, error) of a flash on frames i0..i1 (share array s)."""
    n = len(s)
    part = PARTIAL_SIGMA * sig_s
    err_part = T * sig_s
    prev_ok = i0 - 1 >= 0 and np.isfinite(a[i0 - 1])
    next_ok = i1 + 1 < n and np.isfinite(a[i1 + 1])
    single = i0 == i1 and s[i0] < 1 - part and not (prev_ok and s[i0 - 1] > part) \
        and not (next_ok and s[i1 + 1] > part)
    if single:
        # the whole flash within one exposure (plus dead time): its start lies where W still fits
        lo = max(a[i0 - 1] + T if prev_ok else a[i0] - W, a[i0] - W)
        hi = min(a[i0] + T, a[i1 + 1] - W if next_ok else a[i0] + T)
        rise = _gap_edge(lo, hi, err_part)
        return rise, (float('nan'), float('nan'))
    # rising edge
    if s[i0] < 1 - part:
        rise = (a[i0] + T * (1 - s[i0]), err_part)
    elif prev_ok and s[i0 - 1] > part:
        rise = (a[i0 - 1] + T * (1 - s[i0 - 1]), err_part)
    elif prev_ok:
        rise = _gap_edge(a[i0 - 1] + T, a[i0], err_part)
    else:
        rise = (float('nan'), float('nan'))
    # falling edge
    if s[i1] < 1 - part:
        fall = (a[i1] + T * s[i1], err_part)
    elif next_ok and s[i1 + 1] > part:
        fall = (a[i1 + 1] + T * s[i1 + 1], err_part)
    elif next_ok:
        fall = _gap_edge(a[i1] + T, a[i1 + 1], err_part)
    else:
        fall = (float('nan'), float('nan'))
    return rise, fall


def _exposure_from_flashes(a, s, runs, W, sig_s, interval) -> Optional[float]:
    """T from flashes with both ends partly lit: T (s_on + s_off - 1) = W - (a_off - a_on)."""
    part = PARTIAL_SIGMA * sig_s
    est = []
    for i0, i1 in runs:
        cands_on = [k for k in (i0 - 1, i0) if 0 <= k < len(s) and part < s[k] < 1 - part]
        cands_off = [k for k in (i1, i1 + 1) if 0 <= k < len(s) and part < s[k] < 1 - part]
        if len(cands_on) != 1 or len(cands_off) != 1 or cands_on[0] >= cands_off[0]:
            continue
        p, q = cands_on[0], cands_off[0]
        den = s[p] + s[q] - 1
        if abs(den) < 0.1:
            continue
        T = (W - (a[q] - a[p])) / den
        if 0.05 * interval < T < 1.05 * interval:
            est.append(T)
    return float(np.median(est)) if len(est) >= 3 else None


def find_flashes(levels: np.ndarray, t_prov: np.ndarray, exposure: Optional[float] = None,
                 pulse_s: float = PULSE_S, mode: str = 'stamps', fit: str = 'auto') -> FlashTiming:
    """Find the 1PPS flashes in a series of frame levels and model the time scale's offset from UTC.

    Args:
        levels (np.ndarray): frame level per frame (`frame_level`).
        t_prov (np.ndarray): provisional exposure start per frame, Unix s (NaN: unknown, frame skipped).
        exposure (float | None): exposure in s; None: measured from the flashes (needs pulse_s), else
            the frame interval.
        pulse_s (float): the LED's on time per second (0: unknown; then only rising edges count).
        mode (str): 'stamps' or 'start', how t_prov was made (for the report).
        fit (str): offset model 'auto', 'line' or 'interp'.

    Returns:
        FlashTiming: flashes, offset model, irregular seconds, notes.

    Raises:
        ValueError: too few frames or no flash found.
    """
    levels = np.asarray(levels, dtype=float)
    a = np.asarray(t_prov, dtype=float)
    n = len(levels)
    if n < 10:
        raise ValueError('too few frames')
    steps = np.diff(a)
    steps = steps[np.isfinite(steps) & (steps > 0)]
    if steps.size == 0:
        raise ValueError('no provisional frame times')
    interval = float(np.median(steps))
    window = int(round(3.0 / interval)) | 1                      # 3 s
    base, calm, noise = _baseline(levels, window)
    exc = levels - base
    thr = DETECT_SIGMA * noise
    hot = exc > thr
    runs = []
    k = 0
    while k < n:
        if hot[k]:
            j = k
            while j + 1 < n and hot[j + 1]:
                j += 1
            runs.append((k, j))
            k = j + 1
        else:
            k += 1
    if not runs:
        raise ValueError(f'no flash found (noise {noise:.2f} counts; threshold {thr:.1f})')
    inner = np.concatenate([exc[i0 + 1:i1] for i0, i1 in runs if i1 - i0 >= 2] or [np.array([])])
    notes = []
    if inner.size:
        amp_all = float(np.median(inner))
    elif pulse_s > 0:                    # no fully lit frame anywhere: the flash's total light = W / interval
        amp_all = float(np.median([exc[max(i0 - 1, 0):i1 + 2].clip(0).sum() * interval / pulse_s
                                   for i0, i1 in runs]))
        notes.append('no frame lit for its whole exposure: flash level from the pulse length')
    else:
        amp_all = float(np.median([exc[i0:i1 + 1].max() for i0, i1 in runs]))
        notes.append('no frame lit for its whole exposure and no pulse length: level = brightest frame')
    sig_s_all = noise / amp_all
    T, T_from = exposure, 'given'
    if not T:
        if pulse_s > 0:
            T = _exposure_from_flashes(a, np.clip(exc / amp_all, 0, 1.5), runs, pulse_s, sig_s_all,
                                       interval)
            T_from = 'measured from the flashes'
        if not T:
            T, T_from = interval, 'frame interval (not recorded)'
            notes.append('exposure unknown, taken as the frame interval: if it is shorter, the times come '
                         'out early by up to the difference (give the exposure)')
    T = float(T)

    flashes = []
    for i0, i1 in runs:
        own = exc[i0 + 1:i1] if i1 - i0 >= 2 else None
        amp = float(np.median(own)) if own is not None and own.size else amp_all
        sig_s = noise / amp
        s = np.clip(exc / amp, 0.0, 1.0)
        (r, re), (fl, fe) = _edges(a, s, i0, i1, T, pulse_s, sig_s)
        f = Flash(i0, i1, amp, r, re, fl, fe)
        if abs(amp / amp_all - 1) > 0.25:
            f.note = f'flash level {amp / amp_all:.2f} x the median'
        edge, err = r, re
        if pulse_s > 0 and math.isfinite(fl):
            other = fl - pulse_s
            if not math.isfinite(r):
                edge, err = other, fe
            elif abs(other - r) < 3 * math.hypot(re, fe) + 1e-6:
                w1, w2 = 1 / max(re, 1e-7) ** 2, 1 / max(fe, 1e-7) ** 2
                edge, err = (w1 * r + w2 * other) / (w1 + w2), (w1 + w2) ** -0.5
            else:
                f.note = (f.note + '; ' if f.note else '') + \
                    f'on time {1e3 * (fl - r):.1f} ms, not the pulse {1e3 * pulse_s:.0f} ms: rising edge only'
        f.edge, f.edge_err = edge, err
        if not math.isfinite(edge):
            f.used = False
            f.note = 'at the start or end of the recording'
        flashes.append(f)

    on = np.array([f.fall - f.rise for f in flashes if math.isfinite(f.fall) and math.isfinite(f.rise)])
    if on.size >= 3:
        on_med = float(np.median(on))
        if pulse_s > 0 and abs(on_med - pulse_s) > max(0.1 * pulse_s, 3 * interval):
            notes.append(f'the LED is on for {on_med * 1e3:.1f} ms, not the pulse {pulse_s * 1e3:.0f} ms '
                         'given: set the pulse length (rising edges only were used)')
        elif pulse_s <= 0:
            notes.append(f'the LED is on for {on_med * 1e3:.1f} ms (median)')
    _assign_seconds(flashes)
    timing = FlashTiming(mode, a, levels, base, exc, noise, interval, T, T_from, pulse_s, flashes,
                         notes=notes)
    _fit_model(timing, fit)
    _frame_counts(timing)
    return timing


def _assign_seconds(flashes: list[Flash]) -> None:
    """Nearest UTC second for every flash after the common offset; off-grid flashes not used."""
    use = [f for f in flashes if f.used]
    if not use:
        return
    ph = np.array([f.edge % 1.0 for f in use]) * 2 * math.pi
    d0 = math.atan2(np.sin(ph).mean(), np.cos(ph).mean()) / (2 * math.pi)
    for f in use:
        f.second = int(round(f.edge - d0))
        f.offset = f.edge - f.second
    # off the grid: away from BOTH neighbours (after the common drift); a step in the offsets (dropped
    # frames with a typed start) parts a flash from one neighbour only
    off = np.array([f.offset for f in use])
    sec = np.array([f.second for f in use], dtype=float)
    err = np.array([f.edge_err for f in use])
    if len(use) >= 3:
        slope = float(np.median(np.diff(off) / np.maximum(np.diff(sec), 1)))
        step = np.diff(off) - slope * np.diff(sec)                 # between neighbours
        scale = max(_robust_sigma(step), float(np.median(err)), 1e-4)
        dev_prev = np.concatenate([[np.inf], step])
        dev_next = np.concatenate([step, [np.inf]])
        dev = np.where(np.abs(dev_prev) < np.abs(dev_next), dev_prev, -dev_next)
        for f, d in zip(use, dev):
            if abs(d) > 5 * scale and abs(d) > 3 * f.edge_err:
                f.used = False
                f.note = (f.note + '; ' if f.note else '') + f'off the second grid by {d * 1e3:+.1f} ms'
    # two flashes on one second: keep the one nearer the grid
    by_sec: dict[int, Flash] = {}
    for f in [f for f in use if f.used]:
        g = by_sec.get(f.second)
        if g is None:
            by_sec[f.second] = f
            continue
        worse = f if abs(f.offset - np.median(off)) > abs(g.offset - np.median(off)) else g
        worse.used = False
        worse.note = (worse.note + '; ' if worse.note else '') + 'second flash on the same second'
        by_sec[f.second] = g if worse is f else f


def _fit_model(timing: FlashTiming, fit: str) -> None:
    use = timing.used
    if not use:
        split = sum('not the pulse' in f.note for f in timing.flashes) > len(timing.flashes) // 2
        raise ValueError('no flash on the second grid' + (
            ' (flashes split into pieces: interlaced video? try fields auto, or the other field order)'
            if split else ''))
    t = np.array([f.edge for f in use])
    o = np.array([f.offset for f in use])
    w = 1 / np.maximum(np.array([f.edge_err for f in use]), 1e-6) ** 2
    t_ref = float(np.median(t))
    if len(use) >= 2:
        b, a = np.polyfit(t - t_ref, o, 1, w=np.sqrt(w))
    else:
        a, b = float(o[0]), 0.0
    timing.line = (float(a), float(b), t_ref)
    res_line = o - (a + b * (t - t_ref))
    rms_line = float(np.sqrt(np.mean(res_line ** 2)))
    err_med = float(np.median([f.edge_err for f in use]))
    if fit == 'auto':
        fit = 'line' if rms_line <= 2 * err_med + 1e-6 or len(use) < 3 else 'interp'
    timing.model = fit
    timing.residual_rms = rms_line
    if fit == 'interp':         # each flash exact; the scatter shows how the clock wanders
        timing.notes.append(f'offsets wander {rms_line * 1e3:.3f} ms rms about a line: linear between '
                            'flashes')
        if len(use) >= 3:       # drift (and the slope outside the flashes) robust to steps (dropped frames)
            b = float(np.median(np.diff(o) / np.diff(t)))
            timing.line = (float(np.median(o - b * (t - t_ref))), b, t_ref)


def _frame_counts(timing: FlashTiming) -> None:
    """Frames per UTC second between neighbouring flashes; seconds with a frame more or less."""
    use = timing.used
    if len(use) < 3:
        return
    utc = timing.corrected()
    ok = np.isfinite(utc)
    starts = np.sort(utc[ok])
    secs = np.array([f.second for f in use], dtype=float)
    counts = np.diff(np.searchsorted(starts, secs))
    spans = np.diff(secs)
    fps = float(np.median(counts / spans))
    timing.fps = fps
    dev = counts - fps * spans
    if timing.mode == 'stamps':                 # the stamps themselves show where frames were lost
        a = timing.t_prov
        ok = np.isfinite(a)
        idx = np.flatnonzero(ok)
        lost = np.round(np.diff(a[idx]) / timing.interval) - 1
        unit = 'fields' if timing.fields else 'frames'
        for k in np.flatnonzero(lost > 0):
            u = float(utc[idx[k + 1]])
            sec = int(math.floor(u))
            timing.gaps.append((sec, int(round(fps - lost[k])), fps))
        n_lost = int(lost[lost > 0].sum())
        timing.notes.append(f'time stamps: {n_lost} {unit} missing' if n_lost else
                            f'time stamps: no {unit[:-1]} missing')
        return
    for i, (s, c, sp) in enumerate(zip(secs[:-1], counts, spans)):
        if abs(dev[i]) <= 0.75:
            continue
        # a frame starting right at a second boundary counts in one second, then the next (+1 / -1):
        # not a lost frame
        if any(0 <= j < len(dev) and abs(dev[j]) > 0.75 and abs(dev[i] + dev[j]) <= 0.75
               for j in (i - 1, i + 1)):
            continue
        timing.gaps.append((int(s), int(c), float(fps * sp)))
    if timing.gaps and timing.mode == 'start':
        timing.notes.append('seconds with frames missing: the frames in such a second are placed evenly, '
                            'off by up to the missing frames x the interval (where they dropped is unknown)')


# --------------------------------------------------------------------------- from a movie

def read_levels(reader, roi: Optional[Sequence[int]] = None, step: int = 4,
                progress: Optional[Callable[[int, int], None]] = None, fields: bool = False
                ) -> tuple[np.ndarray, list[Optional[str]], list[Optional[str]]]:
    """Frame levels and the recording's dates and times, one pass over the movie.

    Args:
        reader (MovieReader): the open movie.
        roi (sequence of int | None): (x0, y0, x1, y1) region for the level (frame rows).
        step (int): pixel sampling step.
        progress (callable | None): called with (frames done, total) every 500 frames.
        fields (bool): interlaced: the level of each field (even rows, odd rows) apart.

    Returns:
        tuple: (levels (n,) or (n, 2) [top field, bottom field], dates, times).
    """
    n = len(reader)
    levels = np.empty((n, 2) if fields else n)
    dates: list[Optional[str]] = [None] * n
    times: list[Optional[str]] = [None] * n
    froi = None if roi is None else (roi[0], int(roi[1]) // 2, roi[2], (int(roi[3]) + 1) // 2)
    for i, fr in enumerate(reader.frames()):
        if fields:
            levels[i, 0] = frame_level(fr.image[0::2], froi, step)
            levels[i, 1] = frame_level(fr.image[1::2], froi, step)
        else:
            levels[i] = frame_level(fr.image, roi, step)
        dates[i], times[i] = fr.date, fr.time
        if progress and i % 500 == 0:
            progress(i, n)
    return levels, dates, times


def provisional_times(dates, times, metadata: dict, fmt: str = '', start: Optional[float] = None,
                      fps: Optional[float] = None, exposure: Optional[float] = None
                      ) -> tuple[np.ndarray, str, str]:
    """Provisional exposure start per frame: the recording's stamps moved to the exposure start, or
    start + i / fps.

    Args:
        dates (list): per-frame dates.
        times (list): per-frame times of day.
        metadata (dict): the reader's metadata (TIMESTAMP-REFERENCE, fps).
        fmt (str): the format ('RAVF', 'ADV', 'FITS', ...) for the time stamps' reference.
        start (float | None): Unix time of frame 0's exposure start, typed in; overrides the stamps.
        fps (float | None): frame rate for `start`; default the recording's.
        exposure (float | None): exposure, s, to move middle / end stamps to the start.

    Returns:
        tuple: (times, mode 'stamps' / 'start', how).

    Raises:
        ValueError: no stamps and no start, or no frame rate.
    """
    from ..station import time_reference
    n = len(times)
    if start is None:
        t = np.array([unix_time(d, tm) for d, tm in zip(dates, times)])
        good = np.isfinite(t)
        if good.sum() >= max(10, n // 2):
            ref, _ = time_reference(metadata, fmt)
            shift = {'middle': -0.5, 'end': -1.0}.get(ref, 0.0) * (exposure or 0.0)
            how = f'recording time stamps ({ref} of exposure'
            how += f', moved {shift * 1e3:+.3f} ms to the start)' if shift else ')'
            if ref in ('middle', 'end') and not exposure:
                how += '; exposure unknown: not moved'
            return t + shift, 'stamps', how
        raise ValueError('the recording has no usable time stamps: give the start time of frame 0')
    rate = fps or metadata.get('fps') or metadata.get('FPS')
    try:
        rate = float(rate)
    except (TypeError, ValueError):
        rate = 0.0
    if not rate > 0:
        raise ValueError('no frame rate: give fps')
    return start + np.arange(n) / rate, 'start', f'typed start + frame / {rate:g} fps'


def weave(levels2: np.ndarray, tff: bool) -> np.ndarray:
    """Field levels (n, 2) [top, bottom] -> one series in time order.

    Args:
        levels2 (np.ndarray): per frame, the top and the bottom field's level.
        tff (bool): top field first.

    Returns:
        np.ndarray: 2 n levels, the first field of each frame first.
    """
    return (levels2 if tff else levels2[:, ::-1]).ravel()


def field_starts(t_frames: np.ndarray) -> np.ndarray:
    """Provisional start of each field: frame start, and half a frame interval later.

    Args:
        t_frames (np.ndarray): provisional frame times.

    Returns:
        np.ndarray: 2 n times.
    """
    t = np.asarray(t_frames, dtype=float)
    steps = np.diff(t)
    steps = steps[np.isfinite(steps) & (steps > 0)]
    half = 0.5 * float(np.median(steps)) if steps.size else 0.0
    return np.column_stack([t, t + half]).ravel()


def field_order(levels2: np.ndarray) -> tuple[bool, float]:
    """Which field comes first, from the flashes: in time order a flash's light rises and falls once;
    the wrong order makes it zigzag at the edges (more up and down).

    Args:
        levels2 (np.ndarray): (n, 2) field levels [top, bottom].

    Returns:
        tuple[bool, float]: (top field first, confidence = zigzag of the other order / of this one).
    """
    from scipy.ndimage import median_filter
    lv = levels2.mean(axis=1)
    noise = _robust_sigma(np.diff(levels2.ravel())) / math.sqrt(2)
    base = median_filter(lv, size=min(len(lv), 151) | 1, mode='nearest')
    hot = np.abs(levels2 - base[:, None]).max(axis=1) > DETECT_SIGMA * max(noise, 1e-9)
    hot = hot | np.roll(hot, 1) | np.roll(hot, -1)
    idx = np.flatnonzero(hot)
    if idx.size == 0:
        return True, 1.0
    tv = []
    for tff in (True, False):
        s = (levels2 if tff else levels2[:, ::-1])
        total = 0.0
        for run in np.split(idx, np.flatnonzero(np.diff(idx) > 1) + 1):
            total += np.abs(np.diff(s[run].ravel())).sum()
        tv.append(total)
    tff = tv[0] <= tv[1]
    return tff, float(max(tv) / max(min(tv), 1e-9))


def analyse_movie(reader, start: Optional[float] = None, fps: Optional[float] = None,
                  exposure: Optional[float] = None, pulse_s: float = PULSE_S,
                  roi: Optional[Sequence[int]] = None, fit: str = 'auto', fmt: str = '',
                  progress: Optional[Callable[[int, int], None]] = None,
                  fields: str = 'off') -> FlashTiming:
    """Read a movie once and find its 1PPS flash timing (see the module docstring).

    Args:
        reader (MovieReader): the open movie.
        start (float | None): Unix time of frame 0's exposure start (no or bad stamps); None: the stamps.
        fps (float | None): frame rate with `start`.
        exposure (float | None): exposure, s; None: the recording's, else measured / the frame interval.
        pulse_s (float): LED on time per second, s (0: unknown).
        roi (sequence of int | None): (x0, y0, x1, y1) region the LED lights (and whose middle row the
            times belong to).
        fit (str): 'auto', 'line' or 'interp'.
        fmt (str): the format name (station.movie_format) for the stamps' reference.
        progress (callable | None): (done, total).
        fields (str): interlaced video: 'off' (frames), 'tff' / 'bff' (top / bottom field first), 'auto'
            (the order found from the flashes). Each field is then its own exposure with its own time
            (2 per frame, half a frame interval apart): twice the time resolution.

    Returns:
        FlashTiming: the result; `corrected()` gives each frame's (field's) UTC exposure start.
    """
    use_fields = fields in ('tff', 'bff', 'auto')
    levels, dates, times = read_levels(reader, roi, progress=progress, fields=use_fields)
    rec_exp = exposure_of(reader.metadata)
    exp = exposure or rec_exp
    t_prov, mode, how = provisional_times(dates, times, reader.metadata, fmt, start, fps, exp)
    order_note = ''
    if use_fields:
        levels = levels.copy()                   # the two fields' levels on one footing (grabber offsets)
        levels[:, 1] -= float(np.nanmedian(levels[:, 1] - levels[:, 0]))
        if fields == 'auto':
            tff, conf = field_order(levels)
            order_note = f"field order from the flashes: {'top' if tff else 'bottom'} field first " \
                         f"(zigzag ratio {conf:.2f}{', unsure' if conf < 1.3 else ''})"
        else:
            tff = fields == 'tff'
        levels = weave(levels, tff)
        t_prov = field_starts(t_prov)
        step = np.diff(t_prov)
        half = float(np.nanmedian(step[np.isfinite(step)])) if np.isfinite(step).any() else 0.0
        if not exposure and rec_exp and rec_exp > 1.5 * half:    # a frame's exposure: a field gets half
            exp = None
            order_note += ('; ' if order_note else '') + \
                f'recorded exposure {rec_exp * 1e3:.1f} ms is a frame period: a field integrates at most ' \
                'one field period'
    timing = find_flashes(levels, t_prov, exp, pulse_s, mode, fit)
    if use_fields:
        timing.fields = 'tff' if tff else 'bff'
    if exposure:
        timing.exposure_from = 'given'
    elif exp:
        timing.exposure_from = 'recording'
    timing.notes.insert(0, f'provisional times: {how}')
    if order_note:
        timing.notes.insert(1, order_note)
    return timing
