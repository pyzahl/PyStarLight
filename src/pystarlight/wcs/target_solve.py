"""Plate solution from the target star: the fallback when astrometry.net and ASTAP fail.

NEW CODE. Short exposures and camera ROI windows can leave only 3-10 stars in the field: too few
for a blind or hinted solver, which must recognise the field from 4-star patterns among the
brightest sources. Here the recording names its target (TARGET-STAR, or OBJNAME as OccuRec writes
it: '(199) Byblis occ. TYC 7378-00213-1'), so its sky position is known; then each pair (target,
another detection) against each pair (target, another catalogue star) gives a plate scale and a
rotation (and the mirror case). The pairs vote; the best few votes are checked by counting all
detections that land on a catalogue star, and the winner is fitted (TAN projection, astropy
fit_wcs_from_points) from all matched stars, then matched again and refitted once.

Catalogue: the local Gaia DR3 extract (wcs.localcat, PySyzygos'), proper motion to the
recording's date. Without it nothing is tried. The target's position: TARGET-RA / -DEC, else
the local catalogue around the recording's RA / DEC, else catnames.resolve_target (online).

    w, info = solve_from_target(image, 'TYC 7378-00213-1', meta, cfg, scale_arcsec=2.4)
"""

from __future__ import annotations

import math
from typing import Callable, Optional

import numpy as np

MIN_MATCH = 3           # matched stars at least (the target included) ...
MIN_SHARE = 0.3         # ... and at least this share of the detections used (some are junk) ...
MIN_LEAD = 2            # ... and this many more than the best different solution
TOL_PX = 2.0            # a detection matches a catalogue star within this distance


def target_name(metadata: dict) -> str:
    """The target star the recording names: TARGET-STAR, else the star in OBJNAME
    '(476) Hedwig occ. UCAC4 442-124351'; '' if none."""
    import re

    from .localcat import parse_star_id
    m = {str(k).upper(): v for k, v in (metadata or {}).items()}
    name = str(m.get('TARGET-STAR') or '').strip()
    if name:
        return name
    occ = re.fullmatch(r'(.*?)\s+occ(?:\.|ults?|ulting)?\s+(.+)', str(m.get('OBJNAME') or '').strip(), re.I)
    if occ and parse_star_id(occ.group(2)) is not None:
        return occ.group(2).strip()
    return ''


def _num(m: dict, key: str) -> Optional[float]:
    try:
        v = float(m[key])
    except (KeyError, TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def target_position(name: str, metadata: dict, cat, epoch: float,
                    log: Callable[[str], None] = print) -> Optional[tuple[float, float]]:
    """(ra, dec) in degrees of the named target at `epoch`: TARGET-RA / -DEC, else the local
    catalogue within 2 degrees of the recording's RA / DEC, else catnames.resolve_target."""
    from .localcat import parse_star_id
    m = {str(k).upper(): v for k, v in (metadata or {}).items()}
    ra, dec = _num(m, 'TARGET-RA'), _num(m, 'TARGET-DEC')
    if ra is not None and dec is not None:
        return ra, dec
    sid = parse_star_id(name)
    ra, dec = _num(m, 'RA'), _num(m, 'DEC')
    if sid is not None and ra is not None and dec is not None:
        ra = ra * 15.0 if 0 <= ra < 24 else ra              # ADV: RA in hours
        for s in cat.cone(ra, dec, 7200.0, epoch=epoch):
            if s.get(sid[0]) == sid[1]:
                return s['ra'], s['dec']
    try:
        from .catnames import resolve_target
        t = resolve_target(name, epoch=epoch, log=log)
        return t['ra'], t['dec']
    except Exception as e:                              # offline, not found
        log(f'target {name}: position not found ({e})')
        return None


def _tangent(ra, dec, ra0, dec0):
    """Gnomonic (TAN) standard coordinates in arcsec: xi east, eta north."""
    ra, dec = np.radians(ra), np.radians(dec)
    ra0, dec0 = math.radians(ra0), math.radians(dec0)
    c = np.sin(dec0) * np.sin(dec) + np.cos(dec0) * np.cos(dec) * np.cos(ra - ra0)
    xi = np.cos(dec) * np.sin(ra - ra0) / c
    eta = (np.cos(dec0) * np.sin(dec) - np.sin(dec0) * np.cos(dec) * np.cos(ra - ra0)) / c
    return np.degrees(xi) * 3600.0, np.degrees(eta) * 3600.0


def _place(sky, target_px, scale, angle, mirror):
    """Pixel positions of sky offsets (arcsec, xi east / eta north) for a target at target_px:
    rotation `angle` (rad), scale arcsec/px, mirrored or not."""
    xi, eta = sky[:, 0] * (-1.0 if mirror else 1.0), sky[:, 1]
    c, s = math.cos(angle), math.sin(angle)
    return np.column_stack([target_px[0] + (c * xi - s * eta) / scale,
                            target_px[1] + (s * xi + c * eta) / scale])


def _count(pred, det, tol):
    d = np.hypot(pred[:, None, 0] - det[None, :, 0], pred[:, None, 1] - det[None, :, 1])
    best = d.argmin(axis=0)
    hit = d[best, np.arange(det.shape[0])] <= tol
    return hit, best


def match(det: np.ndarray, sky: np.ndarray, target_rows=(0,), scale: Optional[float] = None,
          scale_err: float = 0.2, tol: float = TOL_PX, scales=(0.2, 20.0)):
    """Find the target among det[target_rows] and the scale / rotation / mirror that put most
    detections on catalogue stars. det: (n, 2) px, brightest first; sky: (m, 2) arcsec offsets
    from the target (the target itself at row 0). Returns (matched, (k, scale, angle, mirror),
    hit mask, catalogue index per detection, matched by the best different solution) or None."""
    votes = []
    for k in target_rows:
        dv = det - det[k]
        rd = np.hypot(dv[:, 0], dv[:, 1])
        ok_d = rd > 3 * tol
        for mirror in (False, True):
            sv = sky * np.array([-1.0 if mirror else 1.0, 1.0])
            rs = np.hypot(sv[:, 0], sv[:, 1])
            ok_s = rs > 0
            # every (detection, catalogue star) pair: scale and angle
            sc = rs[None, ok_s] / rd[ok_d, None]
            ang = (np.arctan2(dv[ok_d, 1], dv[ok_d, 0])[:, None]
                   - np.arctan2(sv[ok_s, 1], sv[ok_s, 0])[None, :]) % (2 * math.pi)
            sel = (sc >= scales[0]) & (sc <= scales[1])
            if scale:
                sel &= np.abs(sc / scale - 1) <= scale_err
            for s_, a_ in zip(sc[sel], ang[sel]):
                votes.append((k, float(s_), float(a_), mirror))
    if not votes:
        return None
    # cluster the votes coarsely (2 % in scale, 1 degree), check the fullest cells
    cells = {}
    for k, s_, a_, mirror in votes:
        key = (k, mirror, round(math.log(s_) / 0.02), round(math.degrees(a_)) % 360)
        cells.setdefault(key, []).append((s_, a_))
    tried = []
    for key in sorted(cells, key=lambda c: -len(cells[c]))[:60]:
        k, mirror = key[0], key[1]
        s_ = float(np.median([v[0] for v in cells[key]]))
        a_ = float(np.median([v[1] for v in cells[key]]))
        hit, idx = _count(_place(sky, det[k], s_, a_, mirror), det, tol)
        tried.append((int(hit.sum()), (k, s_, a_, mirror), hit, idx))
    tried.sort(key=lambda r: -r[0])
    n, (k, s_, a_, mirror), hit, idx = tried[0]

    def same(p):
        dk, ds, da, dm = p
        dang = abs((da - a_ + math.pi) % (2 * math.pi) - math.pi)
        return dk == k and dm == mirror and abs(ds / s_ - 1) < 0.05 and dang < math.radians(5)
    other = next((r[0] for r in tried[1:] if not same(r[1])), 0)
    return n, (k, s_, a_, mirror), hit, idx, other


def fit(det, ra, dec, hit, idx, center):
    """astropy WCS (TAN) fitted to the matched detections."""
    from astropy import units as u
    from astropy.coordinates import SkyCoord
    from astropy.wcs.utils import fit_wcs_from_points
    xy = det[hit]
    sky = SkyCoord(ra[idx[hit]] * u.deg, dec[idx[hit]] * u.deg)
    return fit_wcs_from_points((xy[:, 0], xy[:, 1]), sky, proj_point=SkyCoord(*center, unit='deg'),
                               projection='TAN')


def solve_from_target(image: np.ndarray, name: str, metadata: dict, cfg: Optional[dict] = None,
                      scale_arcsec: Optional[float] = None, scale_err: float = 0.2,
                      epoch: Optional[float] = None,
                      n_detect: int = 20, n_target: int = 5, mag_limit: float = 14.0,
                      log: Callable[[str], None] = print, position: Optional[tuple[float, float]] = None):
    """(astropy WCS, info) of `image` from the named target star, or None (see the module text).
    info: {'matched', 'detections', 'target_px', 'scale_arcsec', 'rotation_deg', 'mirrored',
    'rms_px', 'stars': [(x, y, name, G)]}. position: the target's (ra, dec) if already known (e.g.
    looked up by the viewer's star field), else target_position."""
    from ..autopick import candidates
    from .catnames import decimal_year
    from .localcat import local_catalog, tyc_name, ucac4_name
    from .solve import stamp_rows
    cat = local_catalog(cfg)
    if cat is None:
        log('solve from the target: no local Gaia catalogue')
        return None
    epoch = decimal_year() if epoch is None else epoch
    pos = position or target_position(name, metadata, cat, epoch, log)
    if pos is None:
        return None
    img = np.asarray(image, dtype=np.float64)
    top, bottom = stamp_rows(img)
    det_c = candidates(img, n=n_detect, nsigma=8.0, stamp=(top, bottom))
    if len(det_c) < MIN_MATCH:
        log(f'solve from the target: only {len(det_c)} star(s) detected')
        return None
    det = np.array([(c.x, c.y) for c in det_c])
    h, w = img.shape
    radius = math.hypot(h, w) * (scale_arcsec * (1 + scale_err) if scale_arcsec else 20.0)
    stars = [s for s in cat.cone(pos[0], pos[1], min(radius, 3 * 3600.0), epoch=epoch) if s['g'] <= mag_limit]
    stars.sort(key=lambda s: s['g'])
    stars = stars[:500]
    t0 = min(range(len(stars)), key=lambda i: math.hypot(stars[i]['ra'] - pos[0], stars[i]['dec'] - pos[1])) \
        if stars else None
    if t0 is None:
        log('solve from the target: no catalogue stars around it')
        return None
    stars.insert(0, stars.pop(t0))                       # the target at row 0
    ra = np.array([s['ra'] for s in stars])
    dec = np.array([s['dec'] for s in stars])
    xi, eta = _tangent(ra, dec, ra[0], dec[0])
    sky = np.column_stack([xi, eta])
    res = match(det, sky, range(min(n_target, len(det))), scale_arcsec, scale_err)
    if res is None:
        log('solve from the target: no consistent scale / rotation')
        return None
    n, (k, s_, a_, mirror), hit, idx, other = res
    need = max(MIN_MATCH, math.ceil(MIN_SHARE * len(det)), other + MIN_LEAD)
    if n < need:
        log(f'solve from the target: {n} of {len(det)} stars match, the next different solution {other} '
            f'(need {need})')
        return None
    wcs = fit(det, ra, dec, hit, idx, (ra[0], dec[0]))
    for _ in range(2):                                   # match again with the fitted solution
        px = np.column_stack(wcs.all_world2pix(ra, dec, 0))
        hit2, idx2 = _count(px, det, TOL_PX)
        if hit2.sum() < hit.sum():
            break
        hit, idx = hit2, idx2
        wcs = fit(det, ra, dec, hit, idx, (ra[0], dec[0]))
    px = np.column_stack(wcs.all_world2pix(ra[idx[hit]], dec[idx[hit]], 0))
    rms = float(np.sqrt(np.mean(np.sum((px - det[hit]) ** 2, axis=1))))

    def label(s):
        return (tyc_name(s['tyc']) if s.get('tyc') else ucac4_name(s['ucac4']) if s.get('ucac4')
                else f"Gaia DR3 {s['source_id']}")
    from astropy.wcs.utils import proj_plane_pixel_scales
    scale = float(np.mean(proj_plane_pixel_scales(wcs)) * 3600.0)
    info = {'matched': int(hit.sum()), 'detections': len(det), 'target': name, 'runner_up': other,
            'target_px': (float(det[k][0]), float(det[k][1])), 'scale_arcsec': scale,
            'rotation_deg': math.degrees(a_) % 360, 'mirrored': bool(mirror), 'rms_px': rms,
            'stars': [(float(det[j][0]), float(det[j][1]), label(stars[idx[j]]), float(stars[idx[j]]['g']))
                      for j in np.flatnonzero(hit)]}
    log(f"solved from the target {name}: {info['matched']} of {len(det)} stars matched, "
        f'{scale:.3f}"/px, rms {rms:.2f} px')
    return wcs, info
