"""The clock face: an APA102 / SK9822 LED strip showing GPS time HH:MM:SS.ssss in BCD, 4 LEDs per digit.
The one definition shared by the decoder, the simulator and (mirrored by hand: keep in step) the firmware
in firmware/testclock_esp32.

Strip order (index 0 is next to the data input): the fast digits first, because each LED switches when its
data arrives, DELAY_PER_LED later than the one before. Mount the strip so the input end is on the right:
the time then reads left to right.

    0      REF     always on: brightness reference for the binary threshold, and where the strip is
    1      FIX     on while the GPS has a fix and the clock is locked to the PPS
    2      gap
    3-6    D4      0.1 ms digit (bit 0 first: LED 3 = 1, 4 = 2, 5 = 4, 6 = 8)
    7      gap
    8-11   D3      1 ms digit
    ...            then D2 10 ms, D1 100 ms, S1 seconds, S10 tens of seconds, M1, M10, H1, H10,
                   each 4 LEDs after one dark gap LED (gaps keep the digits apart in the image)

Times are UTC seconds of the day on the GPS's PPS scale. A digit of step s and base b shows
floor(t / s) mod b; the hours count to 24.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Digit:
    name: str
    step: float          # s per count
    base: int            # counts per cycle (10, or 6 for tens of seconds / minutes)
    first: int           # strip index of bit 0


DIGIT_SPECS = (('D4', 1e-4, 10), ('D3', 1e-3, 10), ('D2', 1e-2, 10), ('D1', 0.1, 10),
               ('S1', 1.0, 10), ('S10', 10.0, 6), ('M1', 60.0, 10), ('M10', 600.0, 6),
               ('H1', 3600.0, 10), ('H10', 36000.0, 3))
REF, FIX = 0, 1
DIGITS = []
_i = 2
for _name, _step, _base in DIGIT_SPECS:
    _i += 1                                      # the dark gap before each digit
    DIGITS.append(Digit(_name, _step, _base, _i))
    _i += 4
DIGITS = tuple(DIGITS)
N_LEDS = _i                                      # 52: REF, FIX, 10 x (gap + 4)
BY_NAME = {d.name: d for d in DIGITS}
FRACTION = ('D1', 'D2', 'D3', 'D4')              # the digits that place the exposure within the second
SPI_HZ = 20e6                                    # the firmware's strip clock
DELAY_PER_LED = 32 / SPI_HZ                      # one 32-bit LED frame: LED i switches i x this later


def names() -> dict[int, str]:
    """Strip index -> name ('REF', 'D4.1', 'S10.4', ...); gaps are left out."""
    out = {REF: 'REF', FIX: 'FIX'}
    for d in DIGITS:
        for b in range(4):
            out[d.first + b] = f'{d.name}.{1 << b}'
    return out


def digit_value(d: Digit, t) -> np.ndarray:
    """The digit's value at UTC second of the day t (vectorised)."""
    ticks = np.round(np.asarray(t, dtype=float) * 1e7).astype(np.int64)     # 0.1 us: no float edge errors
    if d.name in ('H1', 'H10'):
        hours = ticks // 36_000_000_000 % 24
        return hours % 10 if d.name == 'H1' else hours // 10
    n = ticks // round(d.step * 1e7)
    return n % d.base


def state(t: float, fix: bool = True) -> np.ndarray:
    """The LEDs (bool, N_LEDS) at UTC second of the day t. Without a fix only REF is on (the firmware
    blanks the face rather than show an untrusted time)."""
    on = np.zeros(N_LEDS, bool)
    on[REF] = True
    if not fix:
        return on
    on[FIX] = True
    for d in DIGITS:
        v = int(digit_value(d, t))
        for b in range(4):
            on[d.first + b] = bool(v >> b & 1)
    return on


def lit_time(d: Digit, bit: int, x) -> np.ndarray:
    """Seconds bit `bit` of digit d has been lit between t = 0 and t = x (x >= 0, vectorised). Exact for
    the digits with a plain cycle (all but the hours, which an exposure never needs)."""
    x = np.asarray(x, dtype=float)
    cycle = d.step * d.base
    whole, rest = np.floor(x / cycle), np.mod(x, cycle)
    on = [v for v in range(d.base) if v >> bit & 1]
    total = whole * d.step * len(on)
    for v in on:
        total = total + np.clip(rest - v * d.step, 0.0, d.step)
    return total


def exposure_shares(d: Digit, start: float, length: float, delay: float = 0.0) -> np.ndarray:
    """Share of the exposure [start, start + length] each of the digit's 4 LEDs was lit (0..1). delay: the
    LEDs switch this much after the GPS time (strip and firmware latency)."""
    a = start - delay
    return np.array([(lit_time(d, b, a + length) - lit_time(d, b, a)) / length for b in range(4)])


def led_delay(index: int, offset: float = 0.0) -> float:
    """When LED `index` switches after its tick: offset (the firmware's start latency, measured) plus the
    data's way along the strip."""
    return offset + index * DELAY_PER_LED
