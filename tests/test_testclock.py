"""The LED test clock decoder (capture.testclock) on frames rendered from a simulated clock."""

import numpy as np
import pytest

from pystarlight.capture import testclock as tc

CAL = (1, 3)                    # firmware calibration window: seconds 1 .. 3 of each minute, all on


def in_cal(t):
    return CAL[0] <= t % 60 < CAL[1]


def state(t, cal=False):
    """(2, 22) LED states of the clock (current firmware, no GPS lock) at time of day t (s),
    each LED switching after its own delay; with cal, all on (gap aside) in the calibration window."""
    out = np.zeros((2, tc.N), bool)
    if cal and in_cal(t):
        out[:] = True
        out[tc.FAST, tc.GAP] = False
        return out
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


def exact_share(a, T, cal=False):
    """(2, 22) lit share of [a, a + T]: the fast decades exactly (square waves), the slow strip
    sampled (it changes at the second and the half second only)."""
    share = np.mean([state(t, cal) for t in np.linspace(a, a + T, 400 if T > 1e-3 else 27)], axis=0)
    pieces = [(a, a + T, False)]
    if cal:                                          # split at the calibration window's edges
        m0 = np.floor(a / 60) * 60
        edges = sorted({x for k in (0, 60) for x in (m0 + k + CAL[0], m0 + k + CAL[1]) if a < x < a + T})
        bounds = [a] + edges + [a + T]
        pieces = [(x, y, in_cal(0.5 * (x + y))) for x, y in zip(bounds[:-1], bounds[1:])]
    for j in range(20):
        d, i = divmod(j, 5)
        S = tc.STEP_S * 10 ** d
        P, phi = 10 * S, (i + 1) * S + tc.delay_us(tc.FAST, j) * 1e-6

        def F(x, P=P, phi=phi):
            y = x - phi
            return P / 2 * np.floor(y / P) + min(y % P, P / 2)
        share[tc.FAST, j] = sum((y - x) if inside else F(y) - F(x) for x, y, inside in pieces) / T
    return share


def render(a, T, rng, W=1000, H=120, pitch=40.0, spill=0.0, cal=False):
    """A frame exposed from clock time a for T s: LED 0 at the right (mirrored), Gaussian
    spots, a dim 23rd LED beyond LED 21 (light from its neighbour)."""
    share = exact_share(a, T, cal)
    img = 100.0 + rng.normal(0, 2, (H, W))
    yy, xx = np.mgrid[-10:11, -10:11]
    spot = np.exp(-(xx ** 2 + yy ** 2) / (2 * 3.0 ** 2))
    for s, y in ((tc.SLOW, 30), (tc.FAST, 90)):
        for j in range(tc.N + 1):
            amp = 30.0 if j == tc.N else 1000.0 * share[s, j]
            x = int(920 - pitch * j)
            img[y - 10:y + 11, x - 10:x + 11] += amp * spot
            for nb in (j - 1, j + 1):                   # halo: some light on the neighbours
                if 0 <= nb < tc.N and j < tc.N:
                    xn = int(920 - pitch * nb)
                    img[y - 10:y + 11, xn - 10:xn + 11] += spill * amp * spot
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
    assert sm["rms_us"] < 3 and abs(sm["free"]["length"] - 26e-6) < 3e-6
    assert abs(sm["free"]["start"] - offset) < 3e-6
    assert "clock - stamp" in tc.summary_text(sm, T)


def test_no_clock_in_the_frame():
    rng = np.random.default_rng(1)
    with pytest.raises(ValueError):
        tc.locate([100 + rng.normal(0, 2, (120, 1000)) for _ in range(5)])


def test_edge_at_a_carry():
    """LED 4 goes off (9 -> 0, a 1 ms carry) late in the exposure: the 1 ms LED latches ~1.6 µs
    after it, after the exposure, so the frame shows the 1 ms digit before the carry."""
    rng = np.random.default_rng(5)
    T = 26e-6
    carry = 45296.346                                  # 12:34:56.3460: 1 ms digit 5 -> 6
    t4 = carry + tc.delay_us(tc.FAST, 4) * 1e-6
    a = t4 - 0.92 * T                                  # LED 4 lit 92 % of the exposure
    starts = np.r_[45296.3 + np.arange(40) / 54.0, a]
    frames = [render(x, T, rng) for x in starts]
    lay = tc.locate(frames[:40], starts[:40])
    lv = tc.levels([lay.flux(f) for f in frames[:40]])
    r = tc.decode(lay.flux(frames[-1]), lv, a, T)
    assert r.valid and r.edge[0] == 4 and not r.edge[2]
    assert abs(r.start - a) < 3e-6


@pytest.mark.parametrize("spill", [0.0, 0.016])
def test_long_exposure(spill):
    """9.7 fps, 99 ms: the 100 ms decade times each frame (one LED switching, sometimes none);
    with 1.6 % of each LED's light on its neighbours (a small stop's halo) as in a real recording."""
    rng = np.random.default_rng(7)
    T, offset = 0.099, -0.0493
    a = 45296.3 + 0.0137 + np.arange(60) / 9.7      # not 10 fps: that meets the decade in one phase
    frames = [render(x, T, rng, spill=spill) for x in a]
    stamps = a - offset
    lay = tc.locate(frames[::2], stamps[::2], T)
    fl = np.array([lay.flux(f) for f in frames])
    lv = tc.levels(fl)
    reads = [tc.decode(f, lv, stamps[k], T) for k, f in enumerate(fl)]
    assert sum(r.valid for r in reads) >= 0.9 * len(reads)
    timed = [(r, x) for r, x in zip(reads, a) if r.start is not None]
    assert len(timed) >= 0.8 * len(reads)
    assert all(15 <= r.edges[0][0] < 20 for r, _ in timed)
    assert max(abs(r.start - x) for r, x in timed) < 0.5e-3
    assert abs(lv.cross[tc.FAST] - spill) < 0.004
    sm = tc.summarize(fl, stamps, T)
    assert abs(sm["offset"] - offset) < 100e-6
    assert 0 < sm["rising"] < sm["events"] and abs(sm["free"]["length"] - 0.099) < 1e-3
    up = [r.offset for r in reads if r.edge and r.edge[2]]
    down = [r.offset for r in reads if r.edge and not r.edge[2]]
    assert abs(np.mean(up) - np.mean(down)) < 300e-6          # no split by direction


def test_exposure_of_single_frames():
    """6 fps, 160 ms: two 100 ms steps in most frames give each frame's start and length."""
    rng = np.random.default_rng(11)
    T = 0.160
    a = 45296.3 + 0.0237 + np.arange(36) / 6.0 + rng.uniform(0, 0.05, 36)
    frames = [render(x, T, rng) for x in a]
    lay = tc.locate(frames, a, T)
    fl = np.array([lay.flux(f) for f in frames])
    lv = tc.levels(fl)
    reads = [tc.decode(f, lv, x, T) for f, x in zip(fl, a)]
    both = [(r, x) for r, x in zip(reads, a) if r.length is not None]
    assert len(both) >= 10
    assert max(abs(r.length - T) for r, _ in both) < 2e-3
    assert max(abs(r.start - x) for r, x in both) < 1e-3


def test_calibration_window_at_one_fps():
    """1 fps, 0.5 s, the same phase in every frame: no LED is ever fully lit by the clock's own
    pattern, so the levels come from the calibration window (all LEDs on, seconds 1-3)."""
    rng = np.random.default_rng(13)
    T, offset = 0.499994, -0.0905
    a = 45296.3 + 0.615 + np.arange(70)                # exposures from x.915 s, as recorded
    frames = [render(x, T, rng, cal=True) for x in a]
    stamps = a - offset
    lay = tc.locate(frames[::2], stamps[::2], T)
    fl = np.array([lay.flux(f) for f in frames])
    assert len(tc.calibration_frames(fl)) == 2          # 12:35:01.915 and 12:36:01.915
    lv = tc.levels(fl)
    assert lv.cal == 2
    reads = [tc.decode(f, lv, stamps[k], T) for k, f in enumerate(fl)]
    why = [r.why for r in reads if not r.valid]
    assert why.count("calibration (all LEDs on)") >= 2           # (frames mostly inside count too)
    assert why.count("calibration (all LEDs on)") + why.count("touches the calibration window") == 6
    timed = [(r, x) for r, x in zip(reads, a) if r.start is not None]
    assert len(timed) >= 60
    assert max(abs(r.start - x) for r, x in timed) < 0.01 * T
