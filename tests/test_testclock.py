"""The LED test clock decoder (capture.testclock) on frames rendered from a simulated clock."""

import numpy as np
import pytest

from pystarlight.capture import testclock as tc


def state(t):
    """(2, 22) LED states of the clock (current firmware, no GPS lock) at time of day t (s),
    each LED switching after its own delay."""
    out = np.zeros((2, tc.N), bool)
    for s in (tc.SLOW, tc.FAST):
        for j in range(tc.N):
            u = t - tc.delay_us(s, j) * 1e-6
            sec = int(np.floor(u))
            sub = u - sec
            if s == tc.FAST:
                if j < 20:
                    d, i = divmod(j, 5)
                    st = int(np.floor(sub / (tc.STEP_S * 10 ** d) + 1e-9)) % 10
                    out[s, j] = tc.JOHNSON[st][i]
                else:
                    out[s, j] = j == tc.REF
            else:
                half0 = sub < 0.5
                codes = {"h": tc.gray(sec // 3600 % 24 + 20), "m": tc.gray(sec // 60 % 60 + 2),
                         "s": tc.gray(sec % 60 + 2)}
                for name, first, _ in tc.FIELDS:
                    if first <= j < first + 6:
                        out[s, j] = (codes[name] >> (j - first)) & 1
                if j in tc.COLONS or j == tc.ON:
                    out[s, j] = half0
                if j == tc.FIX:
                    out[s, j] = not half0
    return out


def render(a, T, rng, W=1000, H=120, pitch=40.0):
    """A frame exposed from clock time a for T s: LED 0 at the right (mirrored), Gaussian
    spots, a dim 23rd LED beyond LED 21 (light from its neighbour)."""
    ts = np.linspace(a, a + T, 27)
    share = np.mean([state(t) for t in ts], axis=0)
    img = 100.0 + rng.normal(0, 2, (H, W))
    yy, xx = np.mgrid[-10:11, -10:11]
    spot = np.exp(-(xx ** 2 + yy ** 2) / (2 * 3.0 ** 2))
    for s, y in ((tc.SLOW, 30), (tc.FAST, 90)):
        for j in range(tc.N + 1):
            amp = 30.0 if j == tc.N else 1000.0 * share[s, j]
            x = int(920 - pitch * j)
            img[y - 10:y + 11, x - 10:x + 11] += amp * spot
    return img


def test_bits_and_johnson():
    for v in range(64):
        assert tc.ungray(tc.gray(v)) == v
    assert tc.INV[(1, 1, 0, 0, 0)] == 2 and tc.INV[(0, 0, 0, 1, 1)] == 8
    assert tc.hms(45296.12346) == "12:34:56.1235" and tc.hms(45299.99996) == "12:35:00.0000"


def test_clock_against_stamps():
    rng = np.random.default_rng(3)
    T, fps, offset = 26e-6, 54.0, -0.0432          # clock - stamp
    t0 = 12 * 3600 + 34 * 60 + 56.3 + 0.0123
    a = t0 + np.arange(80) / fps                    # exposure starts, clock time
    frames = [render(x, T, rng) for x in a]
    stamps = a - offset
    ks = np.linspace(0, len(frames) - 1, 40).astype(int)
    lay = tc.locate([frames[k] for k in ks], stamps[ks])
    assert "right" in lay.note and "ambiguous" not in lay.note
    assert abs(lay.xy[tc.FAST, 0, 0] - 920) < 2 and abs(lay.xy[tc.SLOW, tc.FIX, 0] - 80) < 2
    fl = np.array([lay.flux(f) for f in frames])
    lv = tc.levels(fl)
    reads = [tc.decode(f, lv, stamps[k], T) for k, f in enumerate(fl)]
    assert sum(r.valid for r in reads) >= 0.9 * len(reads)
    assert all(r.valid or r.why.startswith("a carry") for r in reads)
    assert {r.lock for r in reads} == {"no lock"}
    for r, x in zip(reads, a):
        if not r.valid:
            continue
        assert x - tc.STEP_S - 30e-6 < r.tod < x + 30e-6
        if r.start is not None:
            assert abs(r.start - x) < 3e-6
    sm = tc.summarize(fl, stamps, T)
    assert sm["events"] >= 10 and 0 < sm["rising"] < sm["events"]
    assert abs(sm["offset"] - offset) < 3e-6
    assert sm["rms_us"] < 3 and abs(sm["exposure_fit_us"] - 26) < 3
    assert "clock - stamp" in tc.summary_text(sm, T)


def test_no_clock_in_the_frame():
    rng = np.random.default_rng(1)
    with pytest.raises(ValueError):
        tc.locate([100 + rng.normal(0, 2, (120, 1000)) for _ in range(5)])
