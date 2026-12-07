"""Simulated double-star light curves: step fit + doublestar.label, success rates and example figure.
Not a pytest test (tests/test_doublestar.py holds those); run by hand:

    uv run python tests/sim_doublestar.py [OUT_DIR] [SEEDS]      # default: a temporary folder, 40

prints, per case x section length x noise, the % right / flagged ambiguous / wrong / not found, and
writes OUT_DIR/ds_examples.png (one example per case and noise, sections of 3-4 frames).

Frames integrate over the exposure (a step inside a frame gives a partial frame), the events start at a
random sub-frame phase. Sections (the levels between steps) last L frames.
"""
import sys
import tempfile
from collections import defaultdict

import matplotlib

matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np

from pystarlight import doublestar as ds
from pystarlight import steps

OUT = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix='sim_doublestar_')
N = 220                     # frames
START = 90                  # first step near this frame
SEEDS = int(sys.argv[2]) if len(sys.argv) > 2 else 40

CASES = {                   # name: (true order, shares of star 1, 2)
    'isolated D1 R1 D2 R2': ('D1 R1 D2 R2', (0.62, 0.38)),
    'overlap D1 D2 R1 R2': ('D1 D2 R1 R2', (0.62, 0.38)),
    'nested D1 D2 R2 R1': ('D1 D2 R2 R1', (0.62, 0.38)),
    'faint first D2 D1 R1 R2': ('D2 D1 R1 R2', (0.62, 0.38)),
    'faint first D2 D1 R2 R1': ('D2 D1 R2 R1', (0.62, 0.38)),
    'isolated D2 R2 D1 R1': ('D2 R2 D1 R1', (0.62, 0.38)),
    'equal stars D1 D2 R1 R2': ('D1 D2 R1 R2', (0.5, 0.5)),
    'one star twice D1 R1 D1 R1': ('D1 R1 D1 R1', (0.8, 0.0)),
}
NOISES = (0.02, 0.10, 0.20, 0.35)       # per frame, baseline flux 1 (star 2 takes 0.38)
SECTIONS = (20, 8, (3, 4))              # frames per section; (3, 4): 3 or 4 at random


def simulate(order, shares, section, noise, rng):
    """t (frames), y, true step times. Steps section frames apart (+ random sub-frame phase)."""
    toks = order.split()
    lens = [section if isinstance(section, int) else int(rng.integers(section[0], section[1] + 1))
            for _ in toks[:-1]]
    t0 = START + rng.random()
    times = np.concatenate([[t0], t0 + np.cumsum(lens)])
    hidden = {1: [], 2: []}
    for tok, tm in zip(toks, times):
        hidden[int(tok[1])].append(tm)
    edges = np.arange(N + 1, dtype=float)
    y = np.ones(N)
    for star, ts in hidden.items():
        for d, r in zip(ts[::2], ts[1::2]):     # fraction of each frame the star is hidden
            ov = np.clip(np.minimum(edges[1:], r) - np.maximum(edges[:-1], d), 0, 1)
            y -= shares[star - 1] * ov
    return np.arange(N) + 0.5, y + rng.normal(0, noise, N), times


def in_time(order):
    """'D2 D1 R1 R2' -> 'D1 D2 R2 R1': the stars renumbered by their first D, as doublestar does."""
    first = list(dict.fromkeys(tok[1] for tok in order.split()))
    return ' '.join(tok[0] + str(first.index(tok[1]) + 1) for tok in order.split())


def same(order, got, shares):
    """Right answer: the order with the stars numbered in time (equal stars: the light curve cannot
    tell D1 D2 R1 R2 from D1 D2 R2 R1, flagged ambiguous)."""
    return got == in_time(order)


def run_one(order, shares, section, noise, seed):
    rng = np.random.default_rng(seed)
    t, y, times = simulate(order, shares, section, noise, rng)
    fit = steps.fit_steps(t, y)
    kinds = ' '.join(tr.kind for tr in fit.transitions)
    want = ' '.join(x[0] for x in order.split())
    if kinds != want:
        return 'steps', None, None
    lab = ds.label(fit)
    if lab is None or not lab.consistent:
        return 'no label', lab, None
    dt = np.array([tr.time for tr in fit.transitions]) - times
    if not same(order, lab.order, shares):
        return ('wrong, ambiguous' if lab.ambiguous else 'wrong'), lab, dt
    return ('right, ambiguous' if lab.ambiguous else 'right'), lab, dt


def table():
    rows = []
    for name, (order, shares) in CASES.items():
        for section in SECTIONS:
            for noise in NOISES:
                c, probs, terr = defaultdict(int), [], []
                for seed in range(SEEDS):
                    res, lab, dt = run_one(order, shares, section, noise, seed)
                    c[res] += 1
                    if res.startswith('right'):
                        probs.append(lab.probability)
                        terr.extend(np.abs(dt))
                rows.append((name, section, noise, dict(c), np.median(probs) if probs else np.nan,
                             np.sqrt(np.mean(np.square(terr))) if terr else np.nan))
    return rows


def _sec(s):
    return f'{s[0]}-{s[1]}' if isinstance(s, tuple) else str(s)


def show(rows):
    print(f"{'case':28s} {'frames':>6s} {'noise':>5s} | {'right':>5s} {'ambig':>5s} {'wrong':>5s} "
          f"{'w/amb':>5s} {'nolab':>5s} {'steps':>5s} | {'P med':>5s} {'t rms':>6s}")
    last = None
    for name, section, noise, c, p, terr in rows:
        if name != last:
            print('-' * 88)
            last = name
        pct = [f"{100 * c.get(k, 0) / SEEDS:5.0f}" for k in
               ('right', 'right, ambiguous', 'wrong', 'wrong, ambiguous', 'no label', 'steps')]
        print(f"{name:28s} {_sec(section):>6s} {noise:5.2f} | {' '.join(pct)} | {p:5.2f} {terr:6.2f}")


COLORS = {1: '#1f4e9e', 2: '#c4560c'}


def figure(path):
    """One example per case (rows) and noise (columns), the shortest sections (3-4 frames)."""
    fig, axes = plt.subplots(len(CASES), len(NOISES), figsize=(4.2 * len(NOISES), 2.1 * len(CASES)),
                             sharex=True)
    for i, (order, shares) in enumerate(CASES.values()):
        for j, noise in enumerate(NOISES):
            ax = axes[i, j]
            rng = np.random.default_rng(1000 + i)
            t, y, times = simulate(order, shares, (3, 4), noise, rng)
            ax.plot(t, y, '.', ms=3, color='0.45')
            fit = steps.fit_steps(t, y)
            res, lab, _ = run_one(order, shares, (3, 4), noise, 1000 + i)
            if fit.transitions:
                ax.step(fit.t, fit.model(), where='post', color='k', lw=1.2)
                lab2 = ds.label(fit)
                if lab2 is not None and lab2.consistent:
                    for k, tr in enumerate(fit.transitions):
                        ax.annotate(lab2.labels[k], (tr.time, (tr.before + tr.after) / 2),
                                    xytext=(-3 if tr.kind == 'D' else 3, 0), textcoords='offset points',
                                    ha='right' if tr.kind == 'D' else 'left', va='center', fontsize=8,
                                    fontweight='bold', color=COLORS.get(lab2.star[k], 'g'))
                    got = f'{lab2.order}  P {lab2.probability:.2f}'
                else:
                    got = 'no consistent labelling'
            else:
                got = 'no steps found'
            for tm, tok in zip(times, order.split()):
                ax.axvline(tm, color=COLORS[int(tok[1])], lw=0.6, ls=':')
            ax.set_xlim(START - 12, START + 28)
            ax.set_ylim(-0.6 if noise > 0.15 else -0.15, 1.6 if noise > 0.15 else 1.15)
            ax.set_title(f'{got}   [{res}]', fontsize=8,
                         color='g' if res == 'right' else ('#b8860b' if res.startswith('right') else 'r'))
            if j == 0:
                ax.set_ylabel(f'{order}\n' + (f'{shares[0]:.2f}/{shares[1]:.2f}' if shares[1] else
                                              f'{shares[0]:.2f} twice'), fontsize=8)
            if i == 0:
                ax.text(0.5, 1.25, f'noise {noise:.2f} per frame', transform=ax.transAxes, ha='center',
                        fontsize=10, fontweight='bold')
            if i == len(CASES) - 1:
                ax.set_xlabel('frame')
    fig.suptitle('Double-star step labelling, sections of 3-4 frames (dotted: true steps, star 1 blue, '
                 'star 2 orange)', y=0.995)
    fig.tight_layout()
    fig.savefig(path, dpi=110)


if __name__ == '__main__':
    figure(f'{OUT}/ds_examples.png')
    print(f'example figure: {OUT}/ds_examples.png')
    show(table())
