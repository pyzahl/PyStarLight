"""Clouds that do not cover the field evenly: steps they cause in the target's normalised light
curve, and a correction from the sky apertures.

NEW CODE. Thin clouds drifting over the field dim each star at its own time; dividing by the
references' ensemble then leaves waves in the target's curve, and the step fit may take an edge
of such a wave for a D or R (Menoetius 2026-01-04, CZ-Data: three false steps of 24-34 % in the
first minute, DNR 1-2, under up to 70 % extinction; the occultation: 95 %, DNR 3 and 7).

check_steps ([analysis] step_cloud_check = "auto": only when the references show clouds, `cloudy`; "on",
"off") tests every step of the target's fit:

1. sharpness (steps.ramp): an occultation is sharp to a frame (or the Fresnel scale plus the
   star's size, step_max_ramp_s); a step clearly better fitted as a ramp of seconds is a cloud;
2. the references as a measure of cloud steps: each reference divided by the others is put
   through the same step fit; a target step no larger than the largest reference step within
   step_cloud_window_s of it is not told apart from the clouds;
3. under clouds (the references' ensemble below step_cloudy_below of its clear level) a step needs
   a DNR of at least step_cloudy_min_dnr or a change of at least step_cloudy_min_drop (the noise is
   larger under clouds: Menoetius' 94 % D had DNR 2.3 with other references).

A step failing any test is left out (steps.refit_without), kept in fit.rejected with the reasons:
drawn grey, listed under the figure, in event.json and the analysis log, not in the reports.

sky_correction ([analysis] cloud_correction = "auto"): with sky apertures (role sky, key k) the sky
background traces the cloud where it is (darker under thicker cloud, brighter when the Moon lights
the cloud). The relation between a star's flux and the background beside it is fitted on the
references (each star against the others, so the common part drops out) and applied to every star:
the references and check stars with their own box background, the target with the nearest sky
aperture's (the target's box may hold the asteroid or a neighbour). Applied only when the sky
aperture shows real fluctuations, the fit correlates, and it lowers the references' scatter against
each other (each reference corrected with a fit of the others).
"""

from __future__ import annotations

import math
from typing import Optional

import numpy as np

from . import steps as st


def _smooth(y, rows: int) -> np.ndarray:
    """Running mean over `rows` rows (odd), NaNs bridged by interpolation, edges held."""
    y = np.asarray(y, dtype=float)
    ok = np.isfinite(y)
    if not ok.any():
        return y
    if not ok.all():
        idx = np.arange(y.size)
        y = np.interp(idx, idx[ok], y[ok])
    rows = max(1, int(rows) | 1)
    if rows == 1 or y.size < rows:
        return y
    k = np.ones(rows) / rows
    return np.convolve(np.pad(y, (rows // 2, rows // 2), mode='edge'), k, 'valid')


def _rows(seconds: float, dt: float) -> int:
    return max(3, int(round(seconds / dt)) | 1) if dt > 0 else 3


def transmission(signals: dict, refs, rows: int) -> np.ndarray:
    """The references' summed signal smoothed over `rows`, over its 95th percentile: about 1 in
    the clearest stretch of the recording, lower under clouds."""
    tot = _smooth(np.nansum([np.asarray(signals[r], dtype=float) for r in refs], axis=0), rows)
    top = np.nanpercentile(tot, 95)
    return tot / top if top > 0 else np.full(tot.shape, np.nan)


def cloudy(signals: dict, refs, dt: float, window: int = 101, below: float = 0.8) -> bool:
    """The references show clouds: their sum, or one of them alone (a small cloud), smoothed as
    check_steps does (at least 5 s), is under `below` of its clear level for at least 2 % of the
    recording, by more than 4 sigma of its smoothed noise."""
    rows = max(window, _rows(5.0, dt))
    for group in [list(refs), *([r] for r in refs)] if refs else []:
        raw = np.nansum([np.asarray(signals[r], dtype=float) for r in group], axis=0)
        trans = transmission(signals, group, rows)
        med = float(np.nanmedian(raw))
        if not np.isfinite(trans).any() or med <= 0:
            continue
        noise = st._noise(raw) / med / math.sqrt(rows)
        if np.nanpercentile(trans, 2) < below - 4 * noise:
            return True
    return False


def reference_steps(t, signals: dict, refs, rows: int, min_drop: float = 0.0) -> list[dict]:
    """Steps the clouds make in the references: each reference over the smoothed sum of the others
    (leave one out) through steps.fit_steps (flashes kept: a cloud brightens one star against the
    others as often as it dims it). [{'ref', 'time', 'drop'}]; empty with fewer than 2 references."""
    out = []
    if len(refs) < 2:
        return out
    for r in refs:
        rest = [np.asarray(signals[o], dtype=float) for o in refs if o != r]
        others = _smooth(np.nansum(rest, axis=0), rows)
        with np.errstate(divide='ignore', invalid='ignore'):
            ratio = np.asarray(signals[r], dtype=float) / np.where(others > 0, others, np.nan)
        med = np.nanmedian(ratio)
        if not np.isfinite(med) or med <= 0:
            continue
        fit = st.fit_steps(t, ratio / med, min_drop=min_drop, dips_only=False)
        out += [{'ref': r, 'time': float(tr.time), 'drop': float(tr.drop)} for tr in fit.transitions]
    return out


def check_steps(fit: st.StepFit, t, signals: dict, refs, *, window: int = 101, max_ramp_s: float = 1.0,
                ramp_chi2: float = 9.0, cloud_window_s: float = 60.0, cloud_factor: float = 1.0,
                cloudy_below: float = 0.8, cloudy_min_dnr: float = 2.5, cloudy_min_drop: float = 0.5,
                ref_steps: Optional[list] = None) -> st.StepFit:
    """fit (the target's flux over the ensemble, from steps.fit_steps) without the steps that look
    like clouds (module doc: tests 1-3); the left-out steps in .rejected as dicts (kind, time, sigma,
    change_fraction, dnr, reasons, ramp_s, ramp_delta_chi2, transmission, reference_step). signals:
    {name: signal} of at least the references (as normalised); window: rows of the ensemble's
    smoothing (the transmission is smoothed over at least 5 s)."""
    if not fit.transitions or fit.rows is None:
        return fit
    t = np.asarray(t, dtype=float)
    trans = transmission(signals, refs, max(window, _rows(5.0, fit.dt)))
    if ref_steps is None:
        ref_steps = reference_steps(t, signals, refs, window, fit.params.get('min_drop', 0.0))
    rejected = list(fit.rejected)
    for _ in range(10):
        drop = {}
        for i, tr in enumerate(fit.transitions):
            reasons = []
            width, dchi2 = st.ramp(fit, i, max_ramp_s)
            if width > max(max_ramp_s, fit.dt) and dchi2 >= ramp_chi2:
                reasons.append(f'gradual: a {width:.1f} s ramp fits better (delta chi2 {dchi2:.0f})')
            near = [r for r in ref_steps if abs(r['time'] - tr.time) <= cloud_window_s]
            big = max(near, key=lambda r: r['drop']) if near else None
            if big is not None and tr.drop <= cloud_factor * big['drop']:
                reasons.append(f"no larger than the references' cloud steps ({100 * big['drop']:.0f} % in "
                               f"{big['ref']} within {cloud_window_s:.0f} s)")
            row = int(np.clip(tr.index, 0, trans.size - 1))
            tv = float(trans[row]) if trans.size else float('nan')
            d = st.dnr(fit, i)
            if tv < cloudy_below and not d >= cloudy_min_dnr and not tr.drop >= cloudy_min_drop:
                reasons.append(f'under clouds (transmission {100 * tv:.0f} %): change {100 * tr.drop:.0f} % '
                               f'< {100 * cloudy_min_drop:.0f} % and DNR {d:.1f} < {cloudy_min_dnr:g}')
            if reasons:
                drop[i] = {'kind': tr.kind, 'time': float(tr.time), 'sigma': float(tr.sigma),
                           'change_fraction': float(tr.drop), 'dnr': float(d), 'reasons': reasons,
                           'ramp_s': width, 'ramp_delta_chi2': dchi2, 'transmission': tv,
                           'reference_step': big}
        if not drop:
            break
        rejected += list(drop.values())
        fit = st.refit_without(fit, set(drop))
        if not fit.transitions:
            break
    fit.rejected = sorted(rejected, key=lambda r: r['time'])
    return fit


def sky_correction(lc, stars, refs, sky, target: str, dt: float, smooth_s: float = 5.0,
                   min_r: float = 0.5, min_gain: float = 0.1, min_fluctuation: float = 3.0) -> dict:
    """The sky apertures as a tracer of the clouds (module doc). lc: the run's light curves (columns
    'signal', 'bkavg', 'xc', 'yc'); stars: every star to correct (target, references, checks); sky:
    the sky apertures' names. Returns {'applied': bool, 'why': str, ...}; applied: 'factors'
    {star: per-row transmission estimate (divide the signal by it)}, 'beta' (per ADU of
    background), 'r', 'scatter_before' / 'scatter_after' (the references against each other,
    each corrected with a fit of the others), 'sky_aperture' (the one used for the target)."""
    res = {'applied': False, 'sky_apertures': list(sky)}
    if not sky:
        return {**res, 'why': 'no sky aperture (k)'}
    if len(refs) < 2:
        return {**res, 'why': 'needs at least 2 references'}
    rows = _rows(smooth_s, dt)
    res['smooth_rows'] = rows

    def col(n, c):
        return np.asarray(lc[n][c], dtype=float)
    tc = (np.nanmedian(col(target, 'xc')), np.nanmedian(col(target, 'yc')))
    near = min(sky, key=lambda s: math.hypot(np.nanmedian(col(s, 'xc')) - tc[0],
                                             np.nanmedian(col(s, 'yc')) - tc[1]))
    res['sky_aperture'] = near
    raw = col(near, 'bkavg')
    bsky = _smooth(raw, rows)
    noise = st._noise(raw[np.isfinite(raw)]) / math.sqrt(rows) if np.isfinite(raw).sum() > 3 else float('nan')
    lo, hi = np.nanpercentile(bsky, [2, 98])      # not a robust spread: a cloud may cover a short part
    fluct = float(hi - lo) / 2
    res.update(sky_fluctuation_adu=fluct, sky_noise_adu=noise)
    if not fluct >= min_fluctuation * noise:
        return {**res, 'why': f'sky aperture {near} shows no clear fluctuation ({fluct:.2f} ADU vs noise '
                              f'{noise:.2f} ADU after {smooth_s:g} s smoothing)'}
    bk = {n: _smooth(col(n, 'bkavg'), rows) for n in stars}
    if all(np.allclose(bk[r], bk[refs[0]], equal_nan=True) for r in refs[1:]):
        return {**res, 'why': 'the references have no background of their own (background = "sky")'}
    with np.errstate(divide='ignore', invalid='ignore'):
        sm = {r: _smooth(col(r, 'signal'), rows) for r in refs}
        ls = {r: np.log(np.where(sm[r] > 0, sm[r], np.nan)) for r in refs}
    mean_l = np.nanmean([ls[r] for r in refs], axis=0)
    mean_b = np.nanmean([bk[r] for r in refs], axis=0)
    y = {r: ls[r] - mean_l for r in refs}
    x = {r: bk[r] - mean_b for r in refs}
    for r in refs:
        y[r] = y[r] - np.nanmedian(y[r])
        x[r] = x[r] - np.nanmedian(x[r])

    def slope(names):
        xx = np.concatenate([x[n] for n in names])
        yy = np.concatenate([y[n] for n in names])
        ok = np.isfinite(xx) & np.isfinite(yy)
        if ok.sum() < 10 or not np.sum(xx[ok] ** 2) > 0:
            return float('nan'), float('nan')
        b = float(np.sum(xx[ok] * yy[ok]) / np.sum(xx[ok] ** 2))
        return b, float(np.corrcoef(xx[ok], yy[ok])[0, 1])
    beta, r = slope(refs)
    res.update(beta=beta, r=r)
    if not abs(r) >= min_r:
        return {**res, 'why': f"the references' flux does not follow the background beside them "
                              f'(r = {r:.2f})'}
    before = float(np.nanmean([np.nanstd(y[n]) for n in refs]))
    after = []
    for n in refs:
        b = slope([m for m in refs if m != n])[0] if len(refs) > 2 else beta
        after.append(np.nanstd(y[n] - b * x[n]))
    after = float(np.nanmean(after))
    res.update(scatter_before=before, scatter_after=after)
    if not after <= (1 - min_gain) * before:
        return {**res, 'why': f"it does not lower the references' scatter enough ({100 * before:.1f} % -> "
                              f'{100 * after:.1f} %)'}
    factors = {}
    for n in stars:
        b = bsky if n == target else bk[n]
        factors[n] = np.exp(beta * (b - np.nanmedian(b)))
    return {**res, 'applied': True, 'factors': factors,
            'why': f"references' scatter {100 * before:.1f} % -> {100 * after:.1f} % (r = {r:.2f}); target "
                   f'with sky aperture {near}'}
