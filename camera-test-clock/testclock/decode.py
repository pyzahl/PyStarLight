"""From LED brightness to the exposure window of a frame.

Each LED of the BCD face collects light in proportion to the time it was lit during the exposure. Its
brightness over its brightness when lit for the whole exposure is that share (0..1), and the shares are a
known function of the exposure start and length (face.exposure_shares). A digit slower than the exposure
reads plainly; the faster ones show blends of the values they ran through, and fitting those blends places
the exposure to a small fraction of the fastest digit's step. The fit runs from coarse to fine (100 ms and
10 ms digits over the whole second, then the 1 ms and 0.1 ms digits around the best places), so the fast
digits cannot alias. The integer second, minute and hour come from the slow digits.

Needs linear LEDs (not saturated) that do not overlap in the image.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from . import face


@dataclass
class Decoded:
    start: float                 # exposure start, UTC s of the day (GPS scale); NaN when not decoded
    length: float                # exposure length, s
    ok: bool
    rms: float = float('nan')    # rms of the fitted shares' residuals
    hms: str = ''                # the start as HH:MM:SS.ssssss
    notes: list = field(default_factory=list)

    @property
    def mid(self) -> float:
        return self.start + self.length / 2


def _model(digits, starts, lengths, delays: dict) -> np.ndarray:
    """Shares of every LED of `digits` for each (start, length): shape (starts, lengths, 4 x digits)."""
    a = np.asarray(starts, dtype=float)[:, None]
    t = np.asarray(lengths, dtype=float)[None, :]
    cols = []
    for d in digits:
        for b in range(4):
            x = a - delays.get(d.first + b, 0.0)
            cols.append((face.lit_time(d, b, x + t) - face.lit_time(d, b, x)) / t)
    return np.stack(cols, axis=2)


def _chi(shares: dict, names, starts, lengths, delays) -> np.ndarray:
    digits = [face.BY_NAME[n] for n in names]
    f = np.concatenate([np.asarray(shares[n], dtype=float) for n in names])
    return np.sum((_model(digits, starts, lengths, delays) - f) ** 2, axis=2)


def _best(c: np.ndarray, starts, lengths, k: int, sep: float) -> list:
    """The k best (start, length) of chi grid c, at least `sep` apart in start."""
    order = np.argsort(c.min(axis=1))
    picks = []
    for i in order:
        if all(abs(starts[i] - p[0]) >= sep for p in picks):
            picks.append((float(starts[i]), float(lengths[int(np.argmin(c[i]))])))
            if len(picks) == k:
                break
    return picks


def fit_fraction(shares: dict, length: Optional[float] = None, delays: Optional[dict] = None
                 ) -> tuple[float, float, float]:
    """(exposure start within the second, length, rms) from the shares of D1 .. D4 (D1 needed). Each stage
    adds the next faster digit and searches one step of the previous digit around the best places, so
    the right slot is never left out. length given: only the start is fitted. delays: strip index -> s."""
    delays = delays or {}
    names = [n for n in face.FRACTION if n in shares]
    lengths = np.array([length]) if length is not None else np.geomspace(5e-5, 2.0, 400)
    cands = [(0.5, None)]
    span = 0.5
    for k, name in enumerate(names):            # D1, D2, D3, D4: coarse to fine
        step = face.BY_NAME[name].step / 40
        new = []
        for a0, _ in cands:
            g = a0 + np.arange(-span, span + step / 2, step)
            c = _chi(shares, names[:k + 1], g, lengths, delays)
            new += [(a, t, float(c[np.searchsorted(g, a), np.searchsorted(lengths, t)]))
                    for a, t in _best(c, g, lengths, 3, face.BY_NAME[name].step / 2)]
        new.sort(key=lambda x: x[2])
        cands = [(a, t) for a, t, _ in new[:4]]
        span = face.BY_NAME[name].step         # the next stage searches one step of this digit
    best = None
    for a0, t0 in cands:                         # final: fine start, and the length around its value
        for span, step, factor in ((2e-5, 2e-7, 1.3), (5e-7, 1e-8, 1.02)):
            g = a0 + np.arange(-span, span + step / 2, step)
            tl = np.array([t0]) if length is not None else t0 * np.geomspace(1 / factor, factor, 41)
            c = _chi(shares, names, g, tl, delays)
            i, j = np.unravel_index(int(np.argmin(c)), c.shape)
            a0, t0 = float(g[i]), float(tl[j])
        rms = float(np.sqrt(c[i, j] / (4 * len(names))))
        if best is None or rms < best[2]:
            best = (a0 % 1.0, t0, rms)
    return best


def _slow_shares(start: float, length: float, samples: int = 801) -> dict:
    """Predicted shares of the slow digits' LEDs (numerically: they change only on whole seconds)."""
    t = start + np.linspace(0.0, length, samples)
    return {d.name: np.array([np.mean(face.digit_value(d, t) >> b & 1) for b in range(4)])
            for d in face.DIGITS if d.name not in face.FRACTION}


def _value(shares) -> int:
    return sum(1 << b for b, s in enumerate(shares) if s > 0.5)


def hms(t: float) -> str:
    t = t % 86400
    return f'{int(t // 3600):02d}:{int(t % 3600 // 60):02d}:{t % 60:09.6f}'


def decode(shares: dict, length_hint: Optional[float] = None, fit_length: bool = True,
           delays: Optional[dict] = None) -> Decoded:
    """The exposure window of one frame from {digit name: its 4 LEDs' shares, bit 0 first}. length_hint:
    the nominal exposure (s), taken as known with fit_length False. delays: strip index -> s late."""
    out = Decoded(float('nan'), float('nan'), False)
    if 'D1' not in shares:
        out.notes.append('the 100 ms digit is missing')
        return out
    known = None if fit_length or not length_hint else float(length_hint)
    frac, out.length, out.rms = fit_fraction(shares, known, delays)
    if out.length >= 0.9:
        out.notes.append('exposure of a second or more: the second is uncertain')
    vals = {n: _value(shares[n]) for n in ('S1', 'S10', 'M1', 'M10', 'H1', 'H10') if n in shares}
    if len(vals) < 6:
        out.notes.append('slow digits missing: the time of day is not decoded, only the fraction')
        out.start = frac
        return out
    if vals['S1'] > 9 or vals['S10'] > 5 or vals['M1'] > 9 or vals['M10'] > 5 or vals['H1'] > 9 \
            or vals['H10'] > 2:
        out.notes.append(f'a digit out of range: {vals}')
        return out
    sec = ((vals['H10'] * 10 + vals['H1']) * 3600 + (vals['M10'] * 10 + vals['M1']) * 60
           + vals['S10'] * 10 + vals['S1'])
    # the code shows the second covering most of the exposure: of it and its neighbours, the one whose
    # predicted slow-digit shares fit
    slow = [n for n in vals]

    def misfit(s0):
        pred = _slow_shares(s0 + frac, out.length)
        return sum(float(np.sum((pred[n] - np.asarray(shares[n], dtype=float)) ** 2)) for n in slow)
    sec = min((sec - 1, sec, sec + 1), key=misfit)
    out.start = (sec % 86400) + frac
    out.ok, out.hms = True, hms(out.start)
    return out
