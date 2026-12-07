"""Which star does each step belong to? D / R labels for double (or once more occulted) stars.

A step fit (steps.StepFit) of a double star shows up to two D and two R steps in any of the orders
the geometry allows; each star goes D before its own R:

    D1 R1 D2 R2   isolated (the second star's chord starts after the first one's ends)
    D1 D2 R1 R2   overlapping, first in first out
    D1 D2 R2 R1   nested (the second star's chord inside the first one's)
    ... and the same with the stars swapped.

Every assignment of the fit's transitions to stars (each star alternating D, R, D, R ..., starting
with D and ending with R) is tried. The level model is: flux = baseline - the sum of the shares of the
stars hidden at that level, fitted by weighted least squares to the fit's levels (the level errors and
a 1 % floor). A star's share must be positive and the shares may not add up to more than the baseline
(light from a neighbour in the aperture may make them add up to less). Score: chi^2 + BIC (ln of the
number of levels per parameter), so one star hidden twice (a satellite, a second body) wins over two
stars when the two dips are equally deep. Stars are numbered in time: star 1 is the one that
disappears first (D1 before D2), whichever is brighter; each star's share says which is.

Hints sharpen the choice, ideally from a double-star catalogue (WDS, Gaia DR3 non-single stars, Gaia
DR4 once out): the brighter star's share of the pair's light (from the magnitude difference) and the
time by which the second star's event follows the first one's (from separation and position angle
along the asteroid's motion: `Hints.from_pair`). A known double with only one D and R: which of the
two stars was hidden. An order given by hand (`Hints.order`, e.g. 'D1 D2 R2 R1') is taken as it is;
its shares are fitted all the same.

The result (`Labelling`) gives each transition its label (D1, R2 ...), the shares, the probability of
the chosen assignment against the others, `ambiguous` when that is below `AMBIGUOUS_BELOW` (equal
shares: D1 D2 R? R? cannot be told apart from the light curve) and the alternatives.

    lab = doublestar.label(fit, Hints.from_pair(delta_mag=0.8, sep_mas=12, pa_deg=40,
                                                distance_au=2.47, speed_km_s=13.9, motion_pa_deg=250))
    lab.labels      # ['D1', 'D2', 'R1', 'R2']
"""

from __future__ import annotations

import itertools
import math
import re
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

AU_KM = 1.495978707e8
MAS = math.pi / 648e6               # 1 mas in rad
FLOOR = 0.01                        # systematic floor of the level errors, fraction of the top level
AMBIGUOUS_BELOW = 0.9               # the best assignment's probability below this: ambiguous
MAX_STEPS = 12                      # more transitions than this are not labelled (2^12 assignments)


@dataclass
class Hints:
    """What is known about the star besides the light curve. share: the brighter star's (catalogue
    A's) share of the pair's light, 0.5..1; lead_s: the fainter (B) star's mid-event time minus the
    brighter one's (s); both judged on the shares, whatever the stars' numbers in time; order: the
    order by hand, e.g. 'D1 D2 R2 R1' (overrides the search); source: where the hints come from."""
    share: Optional[float] = None
    share_sigma: float = 0.05
    lead_s: Optional[float] = None
    lead_sigma: float = 0.5
    order: str = ''
    source: str = ''

    @property
    def double(self) -> bool:
        """The star is known to be double."""
        return self.share is not None or self.lead_s is not None

    @staticmethod
    def share_of(delta_mag: float) -> float:
        """The brighter star's share of the light for a magnitude difference delta_mag (>= 0)."""
        return 1.0 / (1.0 + 10 ** (-0.4 * abs(delta_mag)))

    @classmethod
    def from_pair(cls, delta_mag: Optional[float] = None, sep_mas: Optional[float] = None,
                  pa_deg: Optional[float] = None, distance_au: Optional[float] = None,
                  speed_km_s: Optional[float] = None, motion_pa_deg: Optional[float] = None,
                  delta_mag_sigma: float = 0.2, sep_sigma_mas: Optional[float] = None,
                  pa_sigma_deg: float = 5.0, order: str = '', source: str = '') -> Hints:
        """Hints from a double star's catalogue data: delta_mag (secondary - primary), separation
        (mas) and position angle of the secondary from the primary (deg, N through E), with the
        asteroid's distance, shadow speed and direction of motion on the sky (asteroid.shadow_geometry).
        The asteroid reaches the secondary later by sep cos(PA - motion PA) x distance / speed."""
        share = share_sigma = None
        if delta_mag is not None:
            share = cls.share_of(delta_mag)
            share_sigma = max(abs(cls.share_of(abs(delta_mag) + delta_mag_sigma) - share), 0.02)
        lead = lead_sigma = None
        if None not in (sep_mas, pa_deg, distance_au, speed_km_s, motion_pa_deg) and speed_km_s > 0:
            km_per_mas = distance_au * AU_KM * MAS
            ang = math.radians(pa_deg - motion_pa_deg)
            lead = sep_mas * math.cos(ang) * km_per_mas / speed_km_s
            ssig = sep_sigma_mas if sep_sigma_mas is not None else 0.1 * sep_mas
            lead_sigma = math.hypot(ssig * math.cos(ang),
                                    sep_mas * math.sin(ang) * math.radians(pa_sigma_deg)) \
                * km_per_mas / speed_km_s
            lead_sigma = max(lead_sigma, 0.1)
        return cls(share=share, share_sigma=share_sigma or 0.05, lead_s=lead, lead_sigma=lead_sigma or 0.5,
                   order=order, source=source)

    @classmethod
    def from_dict(cls, d: dict) -> Hints:
        """From a <movie>.double.json: {"order": "D1 D2 R2 R1", "delta_mag": 0.8, "sep_mas": 12,
        "pa_deg": 40, "distance_au": .., "speed_km_s": .., "motion_pa_deg": .., "share": ..,
        "lead_s": .., "source": "WDS"}; every key optional."""
        def num(k):
            v = d.get(k)
            return None if v is None or v == '' else float(v)
        h = cls.from_pair(num('delta_mag'), num('sep_mas'), num('pa_deg'), num('distance_au'),
                          num('speed_km_s'), num('motion_pa_deg'),
                          delta_mag_sigma=num('delta_mag_sigma') or 0.2,
                          order=str(d.get('order') or ''), source=str(d.get('source') or ''))
        if num('share') is not None:
            h.share = max(num('share'), 1 - num('share'))
            h.share_sigma = num('share_sigma') or 0.05
        if num('lead_s') is not None:
            h.lead_s, h.lead_sigma = num('lead_s'), num('lead_sigma') or 0.5
        return h

    def with_geometry(self, distance_au: float, speed_km_s: float, motion_pa_deg: float,
                      pair: dict) -> Hints:
        """These hints with the lead from a pair dict (sep_mas, pa_deg) once the geometry is known."""
        g = Hints.from_pair(pair.get('delta_mag'), pair.get('sep_mas'), pair.get('pa_deg'),
                            distance_au, speed_km_s, motion_pa_deg)
        if self.lead_s is None and g.lead_s is not None:
            self.lead_s, self.lead_sigma = g.lead_s, g.lead_sigma
        return self


@dataclass
class Labelling:
    labels: list                    # per transition: 'D1', 'R1', 'D2', ...
    star: list                      # per transition: 1, 2, ...
    n_stars: int
    shares: list                    # per star: share of the baseline flux
    share_errors: list
    baseline: float
    chi2: float
    probability: float              # of this assignment among all tried (1 for an order by hand)
    source: str                     # 'auto', 'hints', 'user'
    alternatives: list = field(default_factory=list)    # [{'order', 'probability', 'shares'}]
    notes: list = field(default_factory=list)

    @property
    def order(self) -> str:
        return ' '.join(self.labels)

    @property
    def consistent(self) -> bool:
        """The levels fit the assignment (chi^2 below 25 + 3 per degree of freedom)."""
        dof = max(len(self.labels) + 1 - 1 - self.n_stars, 1)
        return self.chi2 <= 25 + 3 * dof

    @property
    def ambiguous(self) -> bool:
        return self.probability < AMBIGUOUS_BELOW

    def events(self) -> list:
        """(d, r, star) per occultation: the transition numbers of each star's D and the R after it."""
        out, open_d = [], {}
        for i, (lab, s) in enumerate(zip(self.labels, self.star)):
            if lab[0] == 'D':
                open_d[s] = i
            elif s in open_d:
                out.append((open_d.pop(s), i, s))
        return sorted(out)

    def as_dict(self) -> dict:
        def num(v, nd=4):
            return round(float(v), nd) if v is not None and np.isfinite(v) else None
        tot = sum(self.shares)
        return {'order': self.order, 'labels': list(self.labels), 'stars': self.n_stars,
                'source': self.source, 'consistent': self.consistent, 'probability': num(self.probability, 3),
                'ambiguous': self.ambiguous,
                'share_of_baseline': [num(s) for s in self.shares],
                'share_error': [num(e) for e in self.share_errors],
                'share_of_pair': ([num(s / tot) for s in self.shares]
                                  if self.n_stars > 1 and tot > 0 else None),
                'alternatives': self.alternatives, 'notes': list(self.notes)}


def parse_order(text: str) -> list:
    """'D1 D2 R2 R1', 'D1-R1-D2-R2', 'DA DB RB RA', 'd1,r1' -> [('D', 1), ('D', 2), ...]."""
    toks = re.findall(r'([DRdr])\s*([1-9ABCabc])', text or '')
    if not toks or ''.join(k + s for k, s in toks).upper() != re.sub(r'[^DRA-C1-9]', '', text.upper()):
        raise ValueError(f'star order {text!r}: give D/R with a star number, e.g. "D1 D2 R2 R1"')
    return [(k.upper(), int(s) if s.isdigit() else 'ABC'.index(s.upper()) + 1) for k, s in toks]


def _valid(kinds, assign, n) -> bool:
    """Each star used, its steps alternating D, R, ... from D to R."""
    for s in range(n):
        seq = [k for k, a in zip(kinds, assign) if a == s]
        if not seq or seq[0] != 'D' or seq[-1] != 'R' or any(x == y for x, y in zip(seq, seq[1:])):
            return False
    return True


def _hidden(kinds, assign, n) -> np.ndarray:
    """(levels, n): 1 where the star is hidden during the level."""
    h = np.zeros((len(kinds) + 1, n))
    for i, (k, a) in enumerate(zip(kinds, assign)):
        h[i + 1:] = h[i]
        h[i + 1, a] = 1.0 if k == 'D' else 0.0
    return h


def _solve(levels, errors, hidden):
    """Weighted least squares of flux = b - hidden @ s: (b, s, errors of s, chi2)."""
    a = np.column_stack([np.ones(len(levels)), -hidden])
    w = 1.0 / errors
    p, *_ = np.linalg.lstsq(a * w[:, None], levels * w, rcond=None)
    r = (levels - a @ p) * w
    try:
        cov = np.linalg.inv((a * w[:, None]).T @ (a * w[:, None]))
        err = np.sqrt(np.clip(np.diag(cov), 0, None))
    except np.linalg.LinAlgError:
        err = np.full(len(p), np.nan)
    return float(p[0]), p[1:], err[1:], float(r @ r)


def _clean_levels(fit):
    """(values, errors) of the fit's levels from the rows whose whole exposure lies inside the level
    (a row a step falls in is part of both levels: in a 3-frame level it biases the share), at
    least 2 rows, else the fit's level. Errors from the scatter, at least the fit's noise."""
    t, y, dt = np.asarray(fit.t, dtype=float), np.asarray(fit.y, dtype=float), float(fit.dt)
    edges = [t[0] - dt, *[tr.time for tr in fit.transitions], t[-1] + dt]
    vals, errs = [], []
    for j, lv in enumerate(fit.levels):
        inner = y[(t - dt / 2 >= edges[j]) & (t + dt / 2 <= edges[j + 1])]
        if inner.size < 2:
            vals.append(lv.value)
            errs.append(lv.error)
            continue
        scatter = 1.4826 * float(np.median(np.abs(inner - np.median(inner)))) if inner.size > 2 else 0.0
        vals.append(float(inner.mean()))
        errs.append(max(scatter, fit.noise) / math.sqrt(inner.size))
    return np.array(vals, dtype=float), np.array(errs, dtype=float)


def _times(fit):
    return [tr.time for tr in fit.transitions]


def _mid_times(times, kinds, assign, n):
    """Per star: the middle of its first occultation."""
    mids = []
    for s in range(n):
        idx = [i for i, a in enumerate(assign) if a == s]
        d = next(i for i in idx if kinds[i] == 'D')
        r = next(i for i in idx if kinds[i] == 'R' and i > d)
        mids.append((times[d] + times[r]) / 2)
    return mids


def _score(fit, kinds, assign, n, hints, levels, errors, top):
    """(score, chi2, b, shares, errors, notes) of one assignment with stars numbered by first use;
    None when impossible."""
    hidden = _hidden(kinds, assign, n)
    b, s, se, chi2 = _solve(levels, errors, hidden)
    if np.any(s <= 0):
        return None
    excess = s.sum() - b
    if excess > 0:                          # more light hidden than there is, beyond the shares' errors
        chi2 += (excess / math.hypot(math.sqrt(float(np.nansum(np.square(se)))), FLOOR * top)) ** 2
    prior = 0.0
    if hints is not None and hints.double:
        if n >= 2:
            order = np.argsort(-s)
            pair = s[order[0]] + s[order[1]]
            if hints.share is not None:
                prior += ((s[order[0]] / pair - hints.share) / hints.share_sigma) ** 2
            if hints.lead_s is not None:
                mids = _mid_times(_times(fit), kinds, assign, n)
                lead, want = mids[order[1]] - mids[order[0]], hints.lead_s
                if hints.share is None or hints.share - 0.5 < 2 * hints.share_sigma:
                    lead, want = abs(lead), abs(want)   # which star is 1 is not known: the size only
                prior += ((lead - want) / hints.lead_sigma) ** 2
    score = chi2 + prior + (1 + n) * math.log(len(levels))
    return score, chi2, b, s, se


def _relabel(kinds, assign):
    """Labels with the stars numbered in time (assign numbers them by first use: the first D is
    star 1's)."""
    rank = {j: j + 1 for j in set(assign)}
    stars = [rank[a] for a in assign]
    return [f'{k}{s}' for k, s in zip(kinds, stars)], stars, rank


def _single_star_choice(share_of_base, hints):
    """A known double with one star hidden: which one (1 or 2) and the prior's chi2 term."""
    f = hints.share
    c1 = ((share_of_base - f) / hints.share_sigma) ** 2
    c2 = ((share_of_base - (1 - f)) / hints.share_sigma) ** 2
    return (1, c1) if c1 <= c2 else (2, c2)


def label(fit, hints: Optional[Hints] = None, max_stars: int = 2) -> Optional[Labelling]:
    """The most likely assignment of the step fit's transitions to stars (see the module text);
    None when the fit has no D followed by an R, or more than MAX_STEPS transitions."""
    trs = list(fit.transitions)
    kinds = [tr.kind for tr in trs]
    m = len(kinds)
    if m < 2 or m > MAX_STEPS or 'D' not in kinds or 'R' not in kinds:
        return None
    levels, errors = _clean_levels(fit)
    top = float(np.nanmax(levels)) or 1.0
    errors = np.hypot(errors, FLOOR * top)
    if hints is not None and hints.order:
        return _by_hand(fit, kinds, hints, levels, errors, top)
    found = {}
    for n in range(1, max_stars + 1):
        for assign in itertools.product(range(n), repeat=m):
            if any(assign[i] > max(assign[:i], default=-1) + 1 for i in range(m)):
                continue                    # stars numbered by first use: no duplicates by renaming
            if not _valid(kinds, assign, n):
                continue
            res = _score(fit, kinds, assign, n, hints, levels, errors, top)
            if res is None:
                continue
            score, chi2, b, s, se = res
            notes = []
            if n == 1 and hints is not None and hints.share is not None:
                star, c = _single_star_choice(s[0] / b, hints)
                score += c
                notes.append(f"known double: only the {('brighter', 'fainter')[star - 1]} star (catalogue "
                             f"{'AB'[star - 1]}) hidden, the other one missed")
            labels, stars, rank = _relabel(kinds, assign)
            key = tuple(labels)
            if key not in found or score < found[key][0]:
                order = sorted(range(n), key=lambda j: rank[j])
                found[key] = (score, chi2, b, [float(s[j]) for j in order], [float(se[j]) for j in order],
                              labels, stars, n, notes)
    if not found:
        return None
    ranked = sorted(found.values(), key=lambda v: v[0])
    best = ranked[0][0]
    w = np.array([math.exp(-(v[0] - best) / 2) for v in ranked])
    w /= w.sum()
    score, chi2, b, shares, serr, labels, stars, n, notes = ranked[0]
    alts = [{'order': ' '.join(v[5]), 'probability': round(float(p), 3),
             'share_of_baseline': [round(x, 4) for x in v[3]]}
            for v, p in zip(ranked[1:4], w[1:4]) if p >= 0.001]
    lab = Labelling(labels=labels, star=stars, n_stars=n, shares=shares, share_errors=serr, baseline=b,
                    chi2=chi2, probability=float(w[0]),
                    source='hints' if hints is not None and hints.double else 'auto',
                    alternatives=alts, notes=notes)
    _explain(lab, hints)
    return lab


def _by_hand(fit, kinds, hints, levels, errors, top) -> Labelling:
    given = parse_order(hints.order)
    if [k for k, _ in given] != kinds:
        raise ValueError(f"star order {hints.order!r} does not match the step fit's steps "
                         f"{' '.join(kinds)}")
    names = sorted({s for _, s in given})
    assign = [names.index(s) for _, s in given]
    n = len(names)
    if not _valid(kinds, assign, n):
        raise ValueError(f'star order {hints.order!r}: each star must go D before R, alternating')
    hidden = _hidden(kinds, assign, n)
    b, s, se, chi2 = _solve(levels, errors, hidden)
    lab = Labelling(labels=[f'{k}{st}' for k, st in given], star=[st for _, st in given], n_stars=n,
                    shares=[float(x) for x in s], share_errors=[float(x) for x in se], baseline=b,
                    chi2=chi2, probability=1.0, source='user')
    if np.any(s <= 0):
        lab.notes.append('the order by hand does not fit the levels: a star brings back less light than '
                         'it took away')
    _explain(lab, hints)
    return lab


def _explain(lab: Labelling, hints):
    """Notes for the reader."""
    events = lab.events()
    per_star = {s: sum(1 for e in events if e[2] == s) for s in set(lab.star)}
    if any(c > 1 for c in per_star.values()):
        lab.notes.append('a star hidden more than once: a satellite or a second body, or clouds?')
    if lab.n_stars >= 2:
        pair = lab.shares[0] + lab.shares[1]
        f = max(lab.shares[0], lab.shares[1]) / pair
        if f < 0.5 + max(3 * math.hypot(*lab.share_errors[:2]) / pair, 0.05) and lab.source != 'user':
            lab.notes.append(f'the stars are nearly equally bright ({100 * f:.0f} / {100 - 100 * f:.0f} % '
                             'of the pair): '
                             'which R belongs to which D cannot be told from the light curve alone')
        if lab.shares[0] + lab.shares[1] > 1.05 * lab.baseline:
            lab.notes.append('the stars hide more light than there is: not two stars of one pair?')
    if lab.n_stars >= 2 and (hints is None or not hints.double) and lab.source != 'user':
        hidden = _hidden([x[0] for x in lab.labels], [x - 1 for x in lab.star], lab.n_stars)
        if not np.any(hidden.sum(axis=1) >= 2):
            lab.notes.append('separate dips of different depth: two stars of a double, or a dip of '
                             'clouds / a partial event? Catalogue hints or the order by hand decide')
    if not lab.consistent:
        lab.notes.append(f'no assignment of the steps to stars fits the levels (chi2 {lab.chi2:.0f}): '
                         'clouds, or a step too many / too few')
    if lab.ambiguous and lab.alternatives:
        lab.notes.append(f"ambiguous: {lab.order} {100 * lab.probability:.0f} %, "
                         f"{lab.alternatives[0]['order']} {100 * lab.alternatives[0]['probability']:.0f} %; "
                         'give the order by hand (<movie>.double.json "order") or catalogue hints')


def load_hints(path) -> Optional[Hints]:
    """Hints from a <movie>.double.json next to the movie (None when there is none)."""
    import json
    from pathlib import Path
    p = Path(path)
    if not p.exists():
        return None
    return Hints.from_dict(json.loads(p.read_text()))
