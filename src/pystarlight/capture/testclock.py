"""Decoder of the camera test clock (camera-test-clock/ in the repo: an ESP32 driving two 22-LED
strips, layout in camera-test-clock/README.md) for manual inspection in the player. numpy only.

The two strips, LED 0 at the data input:

  fast: Johnson decades 0.1 / 1 / 10 / 100 ms (LEDs 0-4, 5-9, 10-14, 15-19), gap 20, REF 21
  slow: Gray seconds (0-5), colon 6, minutes (7-12), colon 13, hours (14-19), ON 20, FIX 21
        (Gray of s + 2, m + 2, h + 20, LSB at the lower LED; ON and FIX both on with a GPS lock,
        alternating without one; older firmware: gaps for the colons, FIX dark without a lock)

`locate(images, stamps)` finds the strips in a few frames: the two bright bands (strips along the
sensor rows), the LED pitch from the band's profile, the fast strip and its direction from its one
dark slot (the gap next to REF), the slow strip's ends by trying each placement and keeping the
one whose decoded times agree with the frames' stamps (or decode at all, without stamps).
`levels` takes each LED's own on and off level from a set of frames, `decode` reads one frame:
the clock's H:M:S and 0.1 ms step, partly lit LEDs, and with exactly one partly lit LED of the
0.1 ms decade the exposure start to a few microseconds (its share of the exposure places the
switch: t = start + T (1 - s) when it comes on, start + T s when it goes off). `summarize` does
this over a whole file, as the analysis scripts of the clock tests did.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

N = 22                                  # LEDs per strip
SLOW, FAST = 0, 1                       # strip index in all (2, 22) arrays
SPI_HZ, LEAD_US, SLOW_START_US = 20e6, 12.0, 10.0
STEP_S = 1e-4                           # the fastest decade's step
FIELDS = (("h", 14, 20), ("m", 7, 2), ("s", 0, 2))      # name, first LED, Gray code offset
SLOW_DATA = [j for j in range(20) if j not in (6, 13)]
COLONS, ON, FIX, GAP, REF = (6, 13), 20, 21, 20, 21
JOHNSON = {s: tuple(int(((s - i - 1) % 10) < 5) for i in range(5)) for s in range(10)}
INV = {v: k for k, v in JOHNSON.items()}
PART_LO, PART_HI = 0.06, 0.94           # share of a partly lit LED (fast strip)
SLOW_PART = (0.15, 0.85)                # slow strip: its on levels wander by up to ~7 % (neighbours)


def delay_us(strip, j):
    """When LED j of a strip shows a new step, relative to the step's time (µs): the firmware
    starts the transfer LEAD_US early, each LED latches as its 32 bits pass (20 MHz), the slow
    strip's transfer starts ~10 µs after the fast one's."""
    return -LEAD_US + (32 + 32 * j) / SPI_HZ * 1e6 + (SLOW_START_US if strip == SLOW else 0.0)


def gray(v):
    return v ^ (v >> 1)


def ungray(g):
    v = 0
    while g:
        v ^= g
        g >>= 1
    return v


def hms(tod, digits=4):
    """Seconds of the day -> 'HH:MM:SS.ffff'."""
    tod = round(tod % 86400.0, digits) % 86400.0        # 59.99996 s shows as the next minute
    h, rem = divmod(tod, 3600.0)
    m, s = divmod(rem, 60.0)
    w = 3 + digits if digits else 2
    return f"{int(h):02d}:{int(m):02d}:{s:0{w}.{digits}f}"


def wrap_day(dt):
    """A difference of times of day into -12 h .. +12 h."""
    return (dt + 43200.0) % 86400.0 - 43200.0


# ---------------------------------------------------------------------------
# Where the LEDs are
# ---------------------------------------------------------------------------
@dataclass
class Layout:
    xy: np.ndarray                      # (2, 22, 2): x, y of each LED, [SLOW] / [FAST], LED order
    radius: float
    note: str = ""

    def flux(self, img):
        """(2, 22) light of each LED: sum of image - background (the frame's median) in a disc."""
        img = np.asarray(img, np.float32)
        return _disc_sums(img, self.xy.reshape(-1, 2), self.radius).reshape(2, N)


def _disc_sums(img, xy, r):
    """Sum of img - its median (every 4th pixel: the sky / dark frame) in a disc of radius r
    around each (x, y)."""
    bg = float(np.median(img[::4, ::4]))
    h, w = img.shape
    out = np.zeros(len(xy))
    for k, (x, y) in enumerate(xy):
        x0, x1 = max(0, int(x - r)), min(w, int(x + r) + 2)
        y0, y1 = max(0, int(y - r)), min(h, int(y + r) + 2)
        if x0 >= x1 or y0 >= y1:
            continue
        yy, xx = np.ogrid[y0:y1, x0:x1]
        m = (xx - x) ** 2 + (yy - y) ** 2 < r * r
        out[k] = float(img[y0:y1, x0:x1][m].sum()) - bg * int(m.sum())
    return out


def _smooth(v, n):
    return np.convolve(v, np.ones(n) / n, mode="same")


def _bands(mx):
    """The two brightest horizontal bands of the max image: [(y0, y1, yc)], top first."""
    bg = np.median(mx)
    prof = _smooth(np.clip(mx - bg, 0, None).sum(axis=1), 5)
    above = prof > 0.25 * prof.max()
    segs, start = [], None
    for y, a in enumerate(np.append(above, False)):
        if a and start is None:
            start = y
        elif not a and start is not None:
            segs.append((start, y))
            start = None
    if len(segs) < 2:
        raise ValueError("two LED strips not found (one bright band only): are both strips in "
                         "the frame, along the sensor rows?")
    segs = sorted(segs, key=lambda s: -prof[s[0]:s[1]].sum())[:2]
    out = []
    for y0, y1 in sorted(segs):
        half = (y1 - y0) // 2 + 2
        a, b = max(0, y0 - half), min(len(prof), y1 + half)
        yc = float(np.sum(np.arange(y0, y1) * prof[y0:y1]) / prof[y0:y1].sum())
        out.append((a, b, yc))
    return out


def _pitch(col):
    """The first clear repeat of a band's profile (px), or None. Half of a slow strip's LEDs may
    stay dark all along: then it repeats at two LEDs, the fast strip gives the pitch."""
    c = col - col.mean()
    ac = np.correlate(c, c, mode="full")[len(c) - 1:]
    lags = [k for k in range(4, len(c) // 15)
            if ac[k] > ac[k - 1] and ac[k] >= ac[k + 1] and ac[k] > 0.2 * ac[0]]
    return float(lags[0]) if lags else None


def _slots(col, p0):
    """LED pitch (refined) and the x of every LED-sized slot along a band's column profile."""
    w = len(col)
    x = np.arange(w)
    best = None
    for p in np.arange(0.97 * p0, 1.03 * p0, 0.05):
        for a in np.arange(0.0, p, 0.5):
            xs = np.arange(a, w - 1, p)
            v = np.interp(xs, x, col).mean()
            if best is None or v > best[0]:
                best = (v, a, p)
    _, a, p = best
    return p, np.arange(a, w - 1, p)


def _slot_flux(images, xs, yc, r):
    xy = np.column_stack([xs, np.full(len(xs), yc)])
    return np.array([_disc_sums(img, xy, r) for img in images])     # (frames, slots)


def locate(images, stamps=None, exposure=None):
    """Layout of the clock in these frames (a few dozen, spread over the recording; stamps:
    their times of day in s, start of exposure, or None; exposure in s, or None)."""
    images = [np.asarray(im, np.float32) for im in images]
    mx = np.max(images, axis=0)
    bands = _bands(mx)
    bg = np.median(mx)
    cols = [_smooth(np.clip(mx[y0:y1] - bg, 0, None).sum(axis=0), 5) for y0, y1, _ in bands]
    pitches = [p for p in map(_pitch, cols) if p]
    if not pitches:
        raise ValueError("no regular LED spacing found along the strips")
    found = []
    for (_, _, yc), col in zip(bands, cols):
        p, xs = _slots(col, min(pitches))
        fl = _slot_flux(images, xs, yc, 0.4 * p)
        found.append(dict(yc=yc, p=p, xs=xs, fl=fl))
    # the fast strip: REF always on next to the dark gap, the 20 decade LEDs seen lit (at long
    # exposures its faster decades are a steady half: not "the strip that changes most")

    def fast_cands(b):
        top, low = b["fl"].max(axis=0), b["fl"].min(axis=0)
        lit = top > 0.3 * np.sort(top)[-20:].mean()
        steady = lit & (low > 0.5 * top)
        out = []                                            # (decade LEDs seen lit, direction, slots)
        for d in (1, -1):                                   # +1: LED 0 at the left
            for e in range(len(lit)):
                idx = [e - d * (REF - j) for j in range(N)]
                if min(idx) < 0 or max(idx) >= len(lit):
                    continue
                # at a frame rate commensurate with a decade (50 fps: 20 x 1 ms) a decade may show
                # the same state in every frame, so not all of them need be lit
                if steady[e] and not lit[idx[GAP]]:
                    out.append((int(sum(lit[idx[j]] for j in range(GAP))), d, idx))
        return sorted(out, key=lambda c: -c[0])

    cands = [fast_cands(b) for b in found]
    best = [c[0][0] if c else -1 for c in cands]
    fi = int(np.argmax(best))
    fast, slow, cands = found[fi], found[1 - fi], cands[fi]
    if not cands or cands[0][0] < 10 or (len(cands) > 1 and cands[1][0] == cands[0][0]) \
            or best[1 - fi] == best[fi]:
        raise ValueError("fast strip not recognised: no single dark gap next to an always-on REF")
    _, d, fidx = cands[0]
    xy = np.zeros((2, N, 2))
    xy[FAST, :, 0], xy[FAST, :, 1] = fast["xs"][fidx], fast["yc"]
    radius = 0.4 * fast["p"]
    # the slow strip: mounted with the fast one, LED j above LED j (owner): the fast strip's
    # columns, moved by the small offset between the two strips' LED grids (under half a pitch)
    dx = (slow["xs"][0] - fast["xs"][0] + 0.5 * fast["p"]) % fast["p"] - 0.5 * fast["p"]
    x0 = xy[FAST, 0, 0]
    xy[SLOW, :, 0] = x0 + dx + (xy[FAST, :, 0] - x0) * slow["p"] / fast["p"]
    xy[SLOW, :, 1] = slow["yc"]
    note = f"pitch {fast['p']:.1f} px, LED 0 at the {'left' if d > 0 else 'right'}"
    if abs(dx) > 0.25 * fast["p"]:
        note += f"; strips {dx:+.0f} px apart in x"
    lay = Layout(xy, radius, note)
    if stamps is not None:                               # a check, not a choice
        fl = np.array([lay.flux(im) for im in images])
        lv = levels(fl)
        if not any(decode(f, lv, stamps[k], exposure).valid for k, f in enumerate(fl)):
            lay.note += "; no frame reads: check the LED marks"
    return lay


# ---------------------------------------------------------------------------
# Levels and decoding
# ---------------------------------------------------------------------------
BLOCKS = {SLOW: [range(0, 6), range(7, 13), range(14, 20), COLONS, (ON,), (FIX,)],
          FAST: [range(0, 5), range(5, 10), range(10, 15), range(15, 20), (GAP,), (REF,)]}


@dataclass
class Levels:
    lo: np.ndarray                      # (2, 22) off level of each LED
    hi: np.ndarray                      # (2, 22) full-on level (whole exposure lit)
    lit: np.ndarray                     # (2, 22) bool: seen lit in these frames
    cross: np.ndarray = field(default_factory=lambda: np.zeros(2))   # spill from each neighbour
    cal: int = 0                        # calibration frames the on levels came from
    own: np.ndarray | None = None       # (2, 22) bool: on level seen in the clip's own frames
    noise: np.ndarray = field(default_factory=lambda: np.zeros((2, N)))   # share rms, fully on / off


def unmix(f, cross):
    """LED light without the spill of its two neighbours (halo, defocus, a small stop's
    diffraction): f - c (f[j-1] + f[j+1]) per strip, f (..., 2, 22)."""
    f = np.asarray(f, float)
    out = f.copy()
    for s in range(2):
        nb = np.zeros(f.shape[:-2] + (N,))
        nb[..., 1:] += np.clip(f[..., s, :-1], 0, None)
        nb[..., :-1] += np.clip(f[..., s, 1:], 0, None)
        out[..., s, :] -= cross[s] * nb
    return out


def _spill(fl, lv):
    """Per strip: the share of each neighbour's light an LED shows while it is clearly off."""
    sh = (fl - lv.lo) / np.where(lv.hi - lv.lo > 0, lv.hi - lv.lo, 1.0)
    c = np.zeros(2)
    for s in range(2):
        ys, xs = [], []
        for j in range(1, N - 1):
            off = sh[:, s, j] < 0.02
            if off.sum() < 10:
                continue
            nb = fl[off, s, j - 1] + fl[off, s, j + 1]
            ys.append(fl[off, s, j] - np.median(fl[off, s, j]))
            xs.append(nb - np.median(nb))
        if xs:
            x, y = np.concatenate(xs), np.concatenate(ys)
            if np.sum(x * x) > 0:
                c[s] = float(np.clip(np.sum(x * y) / np.sum(x * x), 0.0, 0.1))
    return c


def levels(fluxes):
    """Levels of the LED light (see _levels_core), with each LED's share noise (rms in the frames
    where it is clearly on or off: faint LEDs, e.g. red seconds through a small stop, ~8 %)."""
    fl = np.asarray(fluxes, float)
    lv = _levels_core(fl)
    sh = (unmix(fl, lv.cross) - lv.lo) / np.where(lv.hi - lv.lo > 0, lv.hi - lv.lo, 1.0)
    for s in range(2):
        for j in range(N):
            x = sh[:, s, j]
            parts = [x[x > 0.75] - 1, x[x < 0.25]]
            dev = np.concatenate([p for p in parts if len(p) >= 3]) if any(len(p) >= 3 for p in parts) else []
            lv.noise[s, j] = float(1.4826 * np.median(np.abs(dev - np.median(dev)))) if len(dev) >= 6 else 0.0
    return lv


def _levels_core(fluxes):
    """Levels (below) of the LED light with the neighbours' spill taken out first: an LED's full
    level is mostly seen with lit neighbours, so without that a partly lit LED next to dark ones
    reads ~1.5 % low (a 2.4 ms split between LEDs coming on and going off at 99 ms, small stop)."""
    fl = np.asarray(fluxes, float)
    c = _spill(fl, _levels(fl))
    u = unmix(fl, c)
    cal = calibration_frames(u)
    if not len(cal):
        lv = _levels(u)
        lv.cross = c
        return lv
    # the clock's all-on window: levels from the other frames (the window and the frames next to it
    # left out); an LED never fully lit there takes its level in the window, scaled by REF (ON on
    # the slow strip) outside / inside it: with all LEDs on the strips dim by ~1.5-2 % (supply)
    near = np.unique(np.clip(np.r_[cal - 1, cal, cal + 1], 0, len(u) - 1))
    rest = np.setdiff1d(np.arange(len(u)), near)
    lv = _levels(u[rest] if len(rest) >= 3 else u)
    lv.cross, lv.cal = c, len(cal)
    on = np.median(u[cal], axis=0)
    scale = np.ones(2)
    if len(rest) >= 3:
        scale[FAST] = np.median(u[rest, FAST, REF]) / on[FAST, REF]
        x = u[rest, SLOW, ON]
        top = x[x > 0.97 * x.max()]
        scale[SLOW] = np.median(top) / on[SLOW, ON] if len(top) >= 3 else scale[FAST]
    for s in range(2):
        for j in range(N):
            ref = on[s, j] * scale[s]
            if s == FAST and j == GAP or ref - lv.lo[s, j] <= 0:
                continue
            # its own level only if seen fully lit: a constant partial share (commensurate rate)
            # also looks "steady at its brightest"
            if not lv.own[s, j] or lv.hi[s, j] - lv.lo[s, j] < 0.95 * (ref - lv.lo[s, j]):
                lv.hi[s, j], lv.lit[s, j], lv.own[s, j] = float(ref), True, False
    return lv


def calibration_frames(fl):
    """Frames inside the clock's calibration window (firmware CAL_START_S / CAL_LEN_S: all LEDs on
    for a moment each minute, when its switch is on): every LED lit in the recording (gap aside)
    at >= 60 % of its brightest (in the window the strips sag: the red seconds LEDs to ~75 %).
    Never by chance: all 18 Gray bits lit, the slow strip would have to read 22:40:40."""
    fl = np.asarray(fl, float)
    mx = fl.max(axis=0)
    mn = fl.min(axis=0)
    dark = np.array([np.median(mn[s][mn[s] < 0.3 * mx[s]]) if np.any(mn[s] < 0.3 * mx[s]) else mn[s].min()
                     for s in range(2)])[:, None]
    use = mx - dark > 0.2 * (mx - dark).max(axis=1, keepdims=True)
    use[FAST, GAP] = False
    if use[SLOW, :20].sum() < 15:                   # the Gray bits must be part of it
        return np.zeros(0, int)
    ok = np.all(((fl - dark) >= 0.6 * (mx - dark)) | ~use, axis=(1, 2))
    cand = np.flatnonzero(ok)
    if len(cand) > 1:               # frames only partly inside the window are dimmer: keep the full ones
        span = np.where(mx - dark > 0, mx - dark, 1)
        lvl = np.array([np.median(((fl[k] - dark) / span)[use]) for k in cand])
        cand = cand[lvl >= 0.92 * lvl.max()]
    return cand


def _levels(fluxes):
    """Each LED's own off / on level from frames (K, 2, 22): medians of the frames clearly off /
    on (the extremes sit a few noise sigma out, which a long exposure turns into time: T x share
    error). An LED not seen fully on in at least 3 frames (never lit, or lit only partly, e.g. a
    minute bit during the one frame of its change) takes its block's on level (same colour); one
    never seen off the strip's dark level. 'Lit at all' is judged within the block: the colours
    differ by ~4x (red seconds against a magenta ON)."""
    fl = np.asarray(fluxes, float)
    mx, mn = fl.max(axis=0), fl.min(axis=0)
    lo, hi, lit = np.zeros((2, N)), np.zeros((2, N)), np.zeros((2, N), bool)
    own = np.zeros((2, N), bool)
    for s in range(2):
        # dark: from the LEDs seen off (most of a strip may stay lit through a short recording:
        # minutes and hours bits; their minima are lit levels)
        # (at a frame rate commensurate with the clock an LED may show the same small share in every
        # frame: take the gap, dark by design, or the darkest LEDs, bits that stay off)
        if s == FAST and mx[s, GAP] < 0.1 * mx[s].max():
            dark = float(np.median(fl[:, s, GAP]))
        else:
            dark = float(np.median(np.sort(mn[s])[:3]))
        full = float(np.max(mx[s] - dark))
        on_hi, count = np.zeros(N), np.zeros(N, int)
        for blk in BLOCKS[s]:
            b = list(blk)
            bmax = max(mx[s, j] - dark for j in b)
            for j in b:
                lit[s, j] = mx[s, j] - dark > max(0.05 * full, 0.3 * bmax)
                x = fl[:, s, j]
                top = x >= mx[s, j] - 0.05 * abs(mx[s, j] - dark)
                on_hi[j], count[j] = float(np.median(x[top])), int(top.sum())
        lit_hi = [on_hi[j] for j in range(N) if lit[s, j] and count[j] >= 3]
        strip_hi = float(np.median(lit_hi)) if lit_hi else dark + 1.0
        for blk in BLOCKS[s]:
            b = list(blk)
            ref = [on_hi[j] for j in b if lit[s, j] and count[j] >= 3]
            block_hi = float(np.median(ref)) if ref else strip_hi
            for j in b:
                ok = lit[s, j] and count[j] >= 3 and on_hi[j] - dark >= 0.6 * (block_hi - dark)
                own[s, j] = ok
                hi[s, j] = on_hi[j] if ok else block_hi
                lit[s, j] = lit[s, j] or ok
                x, span = fl[:, s, j], hi[s, j] - dark
                low = x < mn[s, j] + 0.05 * span
                # its own off level only when seen (nearly) off: at a frame rate commensurate with
                # the clock a LED may show the same partial share in every frame
                # (dim LEDs, the red seconds, sit ~10 % of their span above the strip's dark: scattered
                # light; a constant partial share at a commensurate rate is higher, e.g. 17 %)
                lo[s, j] = float(np.median(x[low])) if mn[s, j] - dark < 0.15 * span and low.sum() >= 3 \
                    else dark
    return Levels(lo, hi, lit, own=own)


@dataclass
class Reading:
    share: np.ndarray                   # (2, 22) lit share of the exposure
    on: np.ndarray                      # (2, 22) bool
    partial: list                       # [(strip, led, share)] of data LEDs partly lit
    valid: bool = False
    why: str = ""
    hms: tuple | None = None            # (h, m, s) of the clock
    states: list | None = None          # Johnson states [0.1 ms, 1 ms, 10 ms, 100 ms]
    tod: float | None = None            # clock time of day at the 0.1 ms step seen (s)
    start: float | None = None          # exposure start by the clock (one switching 0.1 ms LED)
    edge: tuple | None = None           # (led, share, rising) of that LED (the first)
    edges: list = field(default_factory=list)   # [(led, share, rising, t_switch)] long exposures
    length: float | None = None         # exposure length of this frame from >= 2 switching LEDs (s)
    offset: float | None = None         # clock - stamp (s): start, else the step's begin
    lock: str = ""                      # GPS lock of the clock: 'locked' / 'no lock' / '?'
    notes: list = field(default_factory=list)

    def text(self):
        """Lines for a panel."""
        if not self.valid:
            return [f"no time: {self.why}"]
        out = [f"clock {hms(self.tod)}"
               + (f"  exposure start {hms(self.start, 6)}" if self.start is not None else
                  "  (start within this 0.1 ms step)")]
        if self.edge:
            j, s, rising = self.edge
            out.append(f"0.1 ms LED {j} {'comes on' if rising else 'goes off'} in the exposure, "
                       f"lit {100 * s:.0f} %")
        return out + self.notes


def decode(f, lv, stamp=None, exposure=None):
    """Read one frame: f (2, 22) LED light, lv its Levels, stamp the frame's start of exposure
    (time of day, s) or None, exposure its length (s) or None (no exposure start then)."""
    span = np.where(lv.hi - lv.lo > 0, lv.hi - lv.lo, 1.0)
    share = (unmix(f, lv.cross) - lv.lo) / span
    on = share > 0.5
    partial = [(FAST, j, float(share[FAST, j])) for j in range(20)
               if PART_LO < share[FAST, j] < PART_HI and lv.lit[FAST, j]]
    # slow strip: partly lit only clearly beyond its noise (faint red seconds: ~8 %)
    partial += [(SLOW, j, float(share[SLOW, j])) for j in SLOW_DATA
                if max(SLOW_PART[0], 4 * lv.noise[SLOW, j]) < share[SLOW, j]
                < min(SLOW_PART[1], 1 - 4 * lv.noise[SLOW, j]) and lv.lit[SLOW, j]]
    r = Reading(share, on, partial)
    a, b = bool(on[SLOW, ON]), bool(on[SLOW, FIX])
    r.lock = "locked" if a and b else "no lock" if a != b else "?"
    gray_bits = share[SLOW, SLOW_DATA]
    if np.all(gray_bits > 0.6):             # all 18 Gray bits on: only the calibration window does that
        r.why = "calibration (all LEDs on)"
        return r
    if np.all(gray_bits > PART_LO):         # every Gray bit at least partly lit: part of the exposure in it
        r.why = "touches the calibration window"
        return r
    if exposure and exposure >= STEP_S:
        return _decode_long(r, lv, stamp, exposure)
    # Gray time of day
    if any(s == SLOW for s, _, _ in partial):
        r.notes.append("the second changes during the exposure (slow LEDs partly lit)")
    vals = {}
    for name, first, off in FIELDS:
        code = sum(int(on[SLOW, first + k]) << k for k in range(6))
        vals[name] = ungray(code) - off
    h, m, s = vals["h"], vals["m"], vals["s"]
    r.hms = (h, m, s)
    if not (0 <= h < 24 and 0 <= m < 60 and 0 <= s < 60):
        r.why = f"slow strip code out of range (h {h}, m {m}, s {s})"
        return r
    # Johnson decades; a partly lit LED of the 0.1 ms decade gives the two states around its switch
    fp = [(j, sh) for st, j, sh in partial if st == FAST]
    slow_dec = [j for j, _ in fp if j >= 5]
    if slow_dec:                    # a carry (1 ms or more) during the exposure: not one state
        r.why = f"a carry during the exposure (LEDs {', '.join(str(j) for j in slow_dec)} partly lit)"
        return r
    bits = [int(x) for x in on[FAST, :20]]
    states = [INV.get(tuple(bits[5 * d:5 * d + 5])) for d in range(4)]
    edge = None
    first = [(j, sh) for j, sh in fp if j < 5]
    if len(first) == 1 and not slow_dec:
        j, sh = first[0]
        p0 = bits[:5]
        p0[j] = 0
        p1 = list(p0)
        p1[j] = 1
        s0, s1 = INV.get(tuple(p0)), INV.get(tuple(p1))
        if s0 is not None and s1 is not None:
            if (s0 + 1) % 10 == s1:
                edge, states[0] = (j, sh, True), s0          # comes on at the start of s1 = s0 + 1
            elif (s1 + 1) % 10 == s0:
                edge, states[0] = (j, sh, False), s1         # goes off at the start of s0 = s1 + 1
    elif len(first) > 1:
        r.notes.append("several 0.1 ms LEDs partly lit: exposure longer than one step?")
    if None in states:
        r.why = "no valid Johnson state on the fast strip (" + ", ".join(
            "?" if st is None else str(st) for st in states) + ")"
        return r
    r.states = states
    frac = sum(st * STEP_S * 10 ** d for d, st in enumerate(states))
    r.tod = h * 3600 + m * 60 + s + frac
    if edge is not None:
        # the switch: the step after the state before it. At a carry (9 -> 0, LED 4 off) the slower
        # decades' and the seconds' LEDs latch a few µs after LED 4 (data passes LED by LED): in a
        # frame that reads at all they still show the state before the carry, so always count
        # from the state before (+ 0.1 ms) and never from the 0 after it
        r.tod += STEP_S
    r.valid = True
    if edge is not None and exposure:
        j, sh, rising = edge
        t_switch = r.tod + delay_us(FAST, j) * 1e-6
        r.start = t_switch - (exposure * (1 - sh) if rising else exposure * sh)
        r.edge = edge
        r.edges = [(j, sh, rising, t_switch)]
    elif edge is not None:
        r.edge = edge
    if stamp is not None and np.isfinite(stamp):
        r.offset = wrap_day((r.start if r.start is not None else r.tod) - stamp)
    return r


def _decade_runs(bits, part, shares):
    """States before an exposure in which the partly lit LEDs `part` of a Johnson decade each
    switched once: [(state before, [(led, step 1.., rising)])]. Step k goes from state s to s + 1
    and changes LED s % 5 (on below 5, off from 5); the other LEDs keep their state's value."""
    n = len(part)
    out = []
    for s0 in range(10):
        steps = [((s0 + k) % 5, k + 1, (s0 + k) % 10 < 5) for k in range(n)]
        if sorted(j for j, _, _ in steps) != sorted(part):
            continue
        if any(bits[j] != JOHNSON[s0][j] for j in range(5) if j not in part):
            continue
        # order in time: a LED coming on earlier is lit longer, one going off earlier shorter
        t = [(1 - shares[j]) if up else shares[j] for j, _, up in steps]
        if any(t[k] > t[k + 1] + 0.05 for k in range(n - 1)):
            continue
        out.append((s0, steps))
    return out


def _decode_long(r, lv, stamp, exposure):
    """Exposures of 0.1 ms and longer: the slowest decade whose LEDs switch at most once in the
    exposure (T < 5 steps) times it; faster decades are averaged out and not read. Each partly
    lit LED of that decade gives the start, t_switch - T (1 - s) coming on, t_switch - T s
    going off; carries into slower decades and the seconds are followed through (a carry LED that
    latched after the exposure shows the state before it: counted from the state before)."""
    T = exposure
    usable = [d for d in range(4) if T < 5 * STEP_S * 10 ** d]
    if not usable:
        r.why = f"exposure {T:.2f} s: too long for the decades (< 0.5 s)"
        return r
    d0 = usable[0]
    S = STEP_S * 10 ** d0
    sh, on = r.share, r.on
    r.partial = [(st, j, x) for st, j, x in r.partial if st == SLOW or j >= 5 * d0]
    part = {d: [j - 5 * d for st, j, _ in r.partial if st == FAST and 5 * d <= j < 5 * d + 5]
            for d in range(d0, 4)}
    bits = {d: [int(x) for x in on[FAST, 5 * d:5 * d + 5]] for d in range(d0, 4)}
    runs = _decade_runs(bits[d0], part[d0], sh[FAST, 5 * d0:5 * d0 + 5])
    if len(runs) > 1:
        # up to 5 LEDs switching (T near 5 steps): only the right order gives the same start from
        # every LED (t_switch - T (1 - s) coming on, - T s going off); keep it when clearly best
        def spread(run):
            st = [k * S + delay_us(FAST, 5 * d0 + j) * 1e-6 - (T * (1 - sh[FAST, 5 * d0 + j]) if up
                                                               else T * sh[FAST, 5 * d0 + j])
                  for j, k, up in run[1]]
            return float(np.ptp(st)) if len(st) > 1 else 0.0
        ranked = sorted(runs, key=spread)
        if spread(ranked[0]) < 0.3 * S and spread(ranked[1]) > 3 * max(spread(ranked[0]), 0.02 * S):
            runs = ranked[:1]
    if len(runs) != 1:
        r.why = (f"the {S * 1e3:g} ms decade does not read" if not runs else
                 f"the {S * 1e3:g} ms decade reads {len(runs)} ways")
        return r
    s0, steps = runs[0]
    # a carry into the next decade happens inside the exposure when this one passes 9 -> 0; its LED
    # latches µs later: partly lit, or still the state before (never the state after)
    carry = any((s0 + k - 1) % 10 == 9 for _, k, _ in steps)
    # when in the exposure the carry came: the share of LED 4 going off (9 -> 0) is the part
    # before it. Slower LEDs fully lit or dark show the state before it when it came late, the
    # state after it when it came early (long exposures); partly lit: the state before
    after = carry and float(sh[FAST, 5 * d0 + 4]) < 0.5
    pre = {d0: s0}
    for d in range(d0 + 1, 4):
        st = None
        if not part[d]:
            st = INV.get(tuple(bits[d]))
            if st is not None and after and carry:         # only where the carry reaches
                st = (st - 1) % 10
        elif len(part[d]) == 1 and carry:
            j = part[d][0]
            p0, p1 = list(bits[d]), list(bits[d])
            p0[j], p1[j] = 0, 1
            a, b = INV.get(tuple(p0)), INV.get(tuple(p1))
            if a is not None and b == (a + 1) % 10:
                st = a
            elif b is not None and a == (b + 1) % 10:
                st = b
        if st is None:
            r.why = f"the {STEP_S * 10 ** d * 1e3:g} ms decade does not read"
            return r
        pre[d] = st
        carry = carry and st == 9
    full_second = carry                              # the 100 ms decade passes 9 -> 0 inside
    # Gray seconds: partly lit LEDs only with a full second inside; then the value before it
    sp = [j for st, j, _ in r.partial if st == SLOW]
    vals = []
    for combo in range(1 << len(sp)):
        b2 = on[SLOW].copy()
        for k, j in enumerate(sp):
            b2[j] = bool(combo >> k & 1)
        v = [ungray(sum(int(b2[first + k]) << k for k in range(6))) - off for _, first, off in FIELDS]
        if 0 <= v[0] < 24 and 0 <= v[1] < 60 and 0 <= v[2] < 60:
            vals.append(v[0] * 3600 + v[1] * 60 + v[2])
    if sp and full_second:
        pairs = [v for v in vals if (v + 1) % 86400 in vals]
        sec = pairs[0] if len(pairs) == 1 else None
    elif sp:
        sec = None
    else:
        sec = vals[0] if vals else None
        if sec is not None and full_second and after:
            sec = (sec - 1) % 86400
    if sec is None:
        r.why = "the seconds do not read" + (" (a change not matched by the decades)" if sp else "")
        return r
    r.hms = (sec // 3600, sec // 60 % 60, sec % 60)
    r.states = [pre.get(d) for d in range(4)]
    v0 = sec + sum(pre[d] * STEP_S * 10 ** d for d in range(d0, 4))
    r.valid = True
    if not steps:                                    # inside one step of this decade
        r.tod = v0
        r.notes.append(f"exposure inside one {S * 1e3:g} ms step: start within it")
    else:
        starts, r.edges = [], []
        for j, k, up in steps:
            jj = 5 * d0 + j
            t_sw = v0 + k * S + delay_us(FAST, jj) * 1e-6
            x = float(sh[FAST, jj])
            starts.append(t_sw - (T * (1 - x) if up else T * x))
            r.edges.append((jj, x, up, t_sw))
        r.tod = v0 + S
        r.start = float(np.mean(starts))
        r.edge = (r.edges[0][0], r.edges[0][1], r.edges[0][2])
        if len(r.edges) > 1:
            # start and length of this frame alone: t = start + T (1 - s) coming on, start + T s
            # going off, one equation per switching LED (switches one step apart)
            A = np.array([[1.0, (1 - x) if up else x] for _, x, up, _ in r.edges])
            y = np.array([t_sw for *_, t_sw in r.edges]) - r.edges[0][3]
            (a0, Tf), *_ = np.linalg.lstsq(A, y, rcond=None)
            if 0.5 * T < Tf < 2 * T:
                r.start, r.length = float(a0 + r.edges[0][3]), float(Tf)
                r.notes.append(f"{len(r.edges)} LEDs switched: this frame's exposure {Tf * 1e3:.2f} ms")
    r.notes.append(f"timed by the {S * 1e3:g} ms decade (exposure {T * 1e3:g} ms)")
    if stamp is not None and np.isfinite(stamp):
        r.offset = wrap_day((r.start if r.start is not None else r.tod) - stamp)
    return r


# ---------------------------------------------------------------------------
# A whole file
# ---------------------------------------------------------------------------
def summarize(fluxes, stamps, exposure):
    """Clock against the stamps over frames (K, 2, 22) with stamps (K,) (time of day, s) and the
    recorded exposure (s): dict with the whole-frame decode and, from the frames with one
    switching 0.1 ms LED, offset, drift, scatter and the exposure that fits best."""
    fl = np.asarray(fluxes, float)
    stamps = np.asarray(stamps, float)
    lv = levels(fl)
    reads = [decode(f, lv, stamps[k], exposure) for k, f in enumerate(fl)]
    out = {"frames": len(reads), "valid": sum(r.valid for r in reads),
           "calibration": sum(r.why.startswith("calibration") for r in reads)}
    clean = np.array([r.offset for r in reads if r.valid and r.edge is None and not r.partial
                      and r.offset is not None])
    if len(clean):
        out["step_offset"] = (float(np.median(clean)), float(clean.min()), float(clean.max()), len(clean))
    ev = [(k, r) for k, r in enumerate(reads) if r.valid and r.edges]
    out["events"] = len(ev)
    if len(ev) < 4 or not exposure:
        return out
    k = np.array([e[0] for e in ev])
    t = stamps[k] - stamps[k[0]]
    edges = [r.edges for _, r in ev]
    rising = np.array([sum(up for _, _, up, _ in ed) > len(ed) / 2 for ed in edges])

    def offsets(T):
        return wrap_day(np.array([np.mean([t_sw - (T * (1 - x) if up else T * x) for _, x, up, t_sw in ed])
                                  for ed in edges]) - stamps[k])

    def fit(T):
        o = offsets(T)
        A = np.column_stack([np.ones_like(o), t])
        good = np.abs(o - np.median(o)) < max(1e-3, 0.2 * T)    # a misread second is 1 s off
        c = np.zeros(2)
        for _ in range(4):
            if good.sum() < 3:
                break
            c = np.linalg.lstsq(A[good], o[good], rcond=None)[0]
            res = o - A @ c
            mad = 1.4826 * np.median(np.abs(res[good] - np.median(res[good])))
            good = np.abs(res - np.median(res[good])) < max(50e-6, 5 * mad)
        res = o - A @ c
        return c, res, good

    out["rising"] = int(rising.sum())
    c, res, good = fit(exposure)
    out.update(offset=float(c[0]), drift_ppm=float(c[1] * 1e6), rms_us=float(np.std(res[good]) * 1e6),
               outliers=int((~good).sum()))
    if good.sum() > 3:
        out["offset_err_us"] = out["rms_us"] / np.sqrt(good.sum())
    lens = np.array([r.length for _, r in ev if r.length is not None])
    if len(lens) >= 3:
        out["frame_length"] = (float(np.median(lens)), float(np.std(lens)), len(lens))
    # start, drift and exposure length free, over every switching LED of every frame:
    # t_switch - stamp = start + drift t + T (1 - s) coming on, + T s going off
    rows, ys = [], []
    for (kk, r), tk in zip(ev, t):
        for _, x, up, t_sw in r.edges:
            rows.append([1.0, tk, (1 - x) if up else x])
            ys.append(wrap_day(t_sw - stamps[kk]))
    A, y = np.array(rows), np.array(ys)
    if len(y) >= 6 and np.ptp(A[:, 2]) > 0.2:
        y0 = y - exposure * A[:, 2]
        good = np.abs(y0 - np.median(y0)) < max(1e-3, 0.2 * exposure)
        for _ in range(4):
            if good.sum() < 6:
                break
            c = np.linalg.lstsq(A[good], y[good], rcond=None)[0]
            res = y - A @ c
            mad = 1.4826 * np.median(np.abs(res[good] - np.median(res[good])))
            good = np.abs(res - np.median(res[good])) < max(20e-6, 5 * mad)
        if good.sum() >= 6:
            cov = np.linalg.inv(A[good].T @ A[good]) * np.var(res[good], ddof=3)
            e = np.sqrt(np.diag(cov))
            out["free"] = dict(start=float(c[0]), start_err=float(e[0]), length=float(c[2]),
                               length_err=float(e[2]), drift_ppm=float(c[1] * 1e6),
                               rms_us=float(np.std(res[good]) * 1e6), edges=int(good.sum()))
    return out


def summary_text(sm, exposure=None):
    lines = [f"{sm['valid']} of {sm['frames']} frames read"
             + (f", {sm['calibration']} in the calibration window" if sm.get("calibration") else "")]
    if "step_offset" in sm:
        med, lo, hi, n = sm["step_offset"]
        lines.append(f"clock - stamp, {n} whole frames: {med * 1e3:+.2f} ms "
                     f"({lo * 1e3:+.2f} .. {hi * 1e3:+.2f}; each to its 0.1 ms step)")
    lines.append(f"{sm['events']} frames with a switching LED"
                 + (f" ({sm['rising']} coming on)" if "rising" in sm else ""))
    if "offset" in sm:
        lines.append(f"clock - stamp at the first: {sm['offset'] * 1e3:+.4f} ms, "
                     f"drift {sm['drift_ppm']:+.2f} ppm")
        lines.append(f"scatter {sm['rms_us']:.2f} µs rms, {sm['outliers']} outliers"
                     + (f", offset ± {sm['offset_err_us']:.2f} µs" if "offset_err_us" in sm else "")
                     + (f" (exposure {exposure * 1e6:.1f} µs)" if exposure else ""))
    if "frame_length" in sm:
        med, sd, n = sm["frame_length"]
        lines.append(f"exposure of single frames ({n} with 2+ LEDs switching): {med * 1e3:.3f} ms, "
                     f"{sd * 1e6:.0f} µs rms")
    if "free" in sm:
        f = sm["free"]
        lines.append(f"from all {f['edges']} switching LEDs (clock - stamp at the first frame):")
        lines.append(f"  start {f['start'] * 1e3:+.4f} ms ± {f['start_err'] * 1e6:.1f} µs, "
                     f"end {(f['start'] + f['length']) * 1e3:+.4f} ms, "
                     f"centre {(f['start'] + f['length'] / 2) * 1e3:+.4f} ms")
        lines.append(f"  exposure {f['length'] * 1e3:.4f} ms ± {f['length_err'] * 1e6:.1f} µs"
                     + (f" (recorded {exposure * 1e3:.4f} ms)" if exposure else ""))
    return "\n".join(lines)
