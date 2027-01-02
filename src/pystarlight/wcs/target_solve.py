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
recording's date; without it Gaia DR3 online (online_cone: GAVO, else ESA; stdlib only, so a
fresh Windows install works with network). The target's position: TARGET-RA / -DEC, else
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
    """The target star the recording names.

    TARGET-STAR, else the star in OBJNAME '(476) Hedwig occ. UCAC4 442-124351'.

    Args:
        metadata (dict): the recording's metadata.

    Returns:
        str: the star's name; '' if none.
    """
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


N_ANCHORS = 8           # target unknown: the brightest catalogue stars in the field tried as the anchor
SCAN_STEP = 1.35        # no plate scale known: scales 0.5 .. 10 "/px in steps of this factor (+- the step)
SCAN_SCALES = tuple(0.5 * SCAN_STEP ** i for i in range(int(math.log(20) / math.log(SCAN_STEP)) + 1))


def header_center(metadata: dict) -> Optional[tuple[float, float]]:
    """The recording's own field centre (RA / DEC; ADV: RA in hours).

    Args:
        metadata (dict): the recording's metadata.

    Returns:
        tuple[float, float] | None: (ra, dec) in degrees; None if not given.
    """
    m = {str(k).upper(): v for k, v in (metadata or {}).items()}
    ra, dec = _num(m, 'RA'), _num(m, 'DEC')
    if ra is None or dec is None or not -90 <= dec <= 90 or (ra, dec) == (0, 0):
        return None
    return (ra * 15.0 if 0 <= ra < 24 else ra), dec


def target_position(name: str, metadata: dict, cat, epoch: float,
                    log: Callable[[str], None] = print) -> Optional[tuple[float, float]]:
    """Position of the named target at `epoch`.

    TARGET-RA / -DEC, else the local catalogue within 2 degrees of the recording's RA / DEC, else
    catnames.resolve_target (network).

    Args:
        name (str): the target's name.
        metadata (dict): the recording's metadata.
        cat (localcat.LocalGaia | None): local catalogue.
        epoch (float): decimal year.
        log (Callable[[str], None]): messages.

    Returns:
        tuple[float, float] | None: (ra, dec), deg; None if not found.
    """
    from .localcat import parse_star_id
    m = {str(k).upper(): v for k, v in (metadata or {}).items()}
    ra, dec = _num(m, 'TARGET-RA'), _num(m, 'TARGET-DEC')
    if ra is not None and dec is not None:
        return ra, dec
    sid = parse_star_id(name)
    ra, dec = _num(m, 'RA'), _num(m, 'DEC')
    if cat is not None and sid is not None and ra is not None and dec is not None:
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


def online_cone(ra: float, dec: float, radius_arcsec: float, epoch: float, mag_limit: float = 14.0,
                rows: int = 600) -> list[dict]:
    """Gaia DR3 stars within a radius from the TAP services of catnames (GAVO, else ESA).

    Args:
        ra (float): centre RA, deg.
        dec (float): centre Dec, deg.
        radius_arcsec (float): radius, arcsec.
        epoch (float): decimal year the positions are moved to.
        mag_limit (float): faintest G.
        rows (int): most stars.

    Returns:
        list[dict]: brightest first, in the local catalogue's layout ({'source_id', 'ra', 'dec', 'g',
        'tyc': 0, 'ucac4': 0}).

    Raises:
        RuntimeError: no service answered (offline).
    """
    from .catnames import GAIA_EPOCH, GAIA_TABLES, TAP_SERVICES, _f, _move, tap_query
    r = radius_arcsec / 3600.0
    errors = []
    for service in TAP_SERVICES:
        try:
            got = tap_query(f'SELECT TOP {int(rows)} source_id, ra, dec, pmra, pmdec, phot_g_mean_mag '
                            f'FROM {GAIA_TABLES[service]} WHERE 1=CONTAINS(POINT(ra, dec), '
                            f'CIRCLE({ra:.7f}, {dec:.7f}, {r:.7f})) AND phot_g_mean_mag <= {mag_limit:.2f} '
                            'ORDER BY phot_g_mean_mag', service)
        except Exception as e:                          # offline, busy: the next service
            errors.append(f'{service.split("/")[2]}: {str(e)[:120]}')
            continue
        out = []
        for x in got:
            sra, sdec = _move(_f(x['ra']), _f(x['dec']), _f(x['pmra']), _f(x['pmdec']), epoch - GAIA_EPOCH)
            if np.isfinite(sra) and np.isfinite(sdec):
                out.append({'source_id': int(x['source_id']), 'ra': sra, 'dec': sdec,
                            'g': _f(x['phot_g_mean_mag']), 'tyc': 0, 'ucac4': 0})
        return out
    raise RuntimeError('; '.join(errors) or 'no Gaia service')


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
    """Find the target among the brightest detections and the similarity that fits the catalogue.

    Every (detection, catalogue star) pair around a candidate target votes for a scale, rotation and
    mirror; the solution that puts most detections on catalogue stars wins.

    Args:
        det (numpy.ndarray): (n, 2) detections, px, brightest first.
        sky (numpy.ndarray): (m, 2) catalogue stars as arcsec offsets from the target (the target at
            row 0).
        target_rows (Sequence[int]): detections that may be the target.
        scale (float | None): plate scale hint, arcsec/px.
        scale_err (float): allowed relative scale error with a hint.
        tol (float): match tolerance, px.
        scales (tuple[float, float]): scale range searched without a hint, arcsec/px.

    Returns:
        tuple | None: (matched, (k, scale, angle, mirror), hit mask, catalogue index per detection,
        matched by the best different solution); None without votes.
    """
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
    """TAN WCS fitted to the matched detections.

    Args:
        det (numpy.ndarray): (n, 2) detections, px.
        ra (numpy.ndarray): catalogue RA, deg.
        dec (numpy.ndarray): catalogue Dec, deg.
        hit (numpy.ndarray): boolean mask of the matched detections.
        idx (numpy.ndarray): catalogue index per detection.
        center (tuple[float, float]): projection point (ra, dec), deg.

    Returns:
        astropy.wcs.WCS: the fitted solution.
    """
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
    """Plate solution of `image` from the named target star (see the module text).

    Args:
        image (numpy.ndarray): the stack.
        name (str): the target's name.
        metadata (dict): the recording's metadata (target position, field centre).
        cfg (dict | None): configuration (local catalogue).
        scale_arcsec (float | None): plate scale hint; None: scan SCAN_SCALES.
        scale_err (float): allowed relative scale error with a hint.
        epoch (float | None): decimal year; None: now.
        n_detect (int): brightest detections used.
        n_target (int): brightest detections that may be the target.
        mag_limit (float): faintest catalogue G.
        log (Callable[[str], None]): messages.
        position (tuple[float, float] | None): the target's (ra, dec) if already known (e.g. looked up
            by the viewer's star field), else target_position.

    Returns:
        tuple[astropy.wcs.WCS, dict] | None: (solution, info); info {'matched', 'detections',
        'target_px', 'scale_arcsec', 'rotation_deg', 'mirrored', 'rms_px', 'stars': [(x, y, name, G)]};
        None when no solution leads by enough matched stars.
    """
    from ..autopick import candidates
    from .catnames import decimal_year
    from .localcat import local_catalog, tyc_name, ucac4_name
    from .solve import stamp_rows
    cat = local_catalog(cfg)
    epoch = decimal_year() if epoch is None else epoch
    pos = position or target_position(name, metadata, cat, epoch, log)
    anchored = pos is not None
    if pos is None:                                      # the name unknown here (offline catalogues):
        pos = header_center(metadata)                    # the brightest stars around the field centre
        if pos is None:
            return None
        log(f'solve from the target: {name} not found; trying the {N_ANCHORS} brightest stars around '
            "the recording's RA / Dec as the anchor")
    img = np.asarray(image, dtype=np.float64)
    top, bottom = stamp_rows(img)
    det_c = candidates(img, n=n_detect, nsigma=8.0, stamp=(top, bottom))
    if len(det_c) < MIN_MATCH:
        log(f'solve from the target: only {len(det_c)} star(s) detected')
        return None
    det = np.array([(c.x, c.y) for c in det_c])
    h, w = img.shape
    cosd = math.cos(math.radians(pos[1]))
    if cat is None:
        log('solve from the target: no local Gaia catalogue, asking Gaia DR3 online')
    problems = []

    def attempt(scale, err):
        """Every anchor at this scale (+- err): [(matched, (k, scale, angle, mirror), hit, idx,
        runner-up, ra, dec, stars, centre pixel)]."""
        radius = math.hypot(h, w) * scale * (1 + err)
        if cat is not None:
            stars = [st for st in cat.cone(pos[0], pos[1], min(radius, 3 * 3600.0), epoch=epoch)
                     if st['g'] <= mag_limit]
        else:
            try:
                stars = online_cone(pos[0], pos[1], min(radius, 1.5 * 3600.0), epoch, mag_limit)
            except Exception as e:
                problems.append(f'Gaia DR3 online not reached ({e})')
                return []
        stars = sorted((st for st in stars if st.get('g') is not None and np.isfinite(st['g'])),
                       key=lambda st: st['g'])[:500]
        if not stars:
            problems.append('no catalogue stars around it')
            return []
        if anchored:
            anchors = [min(range(len(stars)), key=lambda i: math.hypot((stars[i]['ra'] - pos[0]) * cosd,
                                                                        stars[i]['dec'] - pos[1]))]
        else:                                            # within the field around its centre
            half = 0.5 * math.hypot(h, w) * scale * (1 + err)
            anchors = [i for i, st in enumerate(stars) if math.hypot((st['ra'] - pos[0]) * cosd,
                                                                     st['dec'] - pos[1]) * 3600 <= half]
            anchors = anchors[:N_ANCHORS]
        out = []
        for i0 in anchors:
            order = [i0] + [i for i in range(len(stars)) if i != i0]      # the anchor at row 0
            ra = np.array([stars[i]['ra'] for i in order])
            dec = np.array([stars[i]['dec'] for i in order])
            xi, eta = _tangent(ra, dec, ra[0], dec[0])
            res = match(det, np.column_stack([xi, eta]), range(min(n_target, len(det))), scale, err)
            if res is None:
                continue
            n_, (k_, sc_, an_, mi_), hit_, idx_, oth_ = res
            cx, cy = _tangent(np.array([pos[0]]), np.array([pos[1]]), ra[0], dec[0])
            centre = _place(np.array([[cx[0], cy[0]]]), det[k_], sc_, an_, mi_)[0]    # field centre's pixel
            out.append((n_, (k_, sc_, an_, mi_), hit_, idx_, oth_, ra, dec, [stars[i] for i in order],
                        centre))
        return out

    if scale_arcsec:
        tried = attempt(scale_arcsec, scale_err)
    else:                                                # no scale known: scan 0.5 .. 10 "/px
        log('solve from the target: no plate scale known, trying 0.5 .. 10 "/px')
        tried = []
        for sc in SCAN_SCALES:
            tried += attempt(sc, SCAN_STEP - 1)
    if not tried:
        log('solve from the target: ' + (problems[-1] if problems else 'no consistent scale / rotation'))
        return None
    tried.sort(key=lambda r: -r[0])
    n, (k, s_, a_, mirror), hit, idx, other, ra, dec, stars, centre = tried[0]
    for r in tried[1:]:                                  # other anchors / scales: the same or a rival
        if np.hypot(*(r[8] - centre)) > 3 * TOL_PX or abs(r[1][1] / s_ - 1) > 0.05 or r[1][3] != mirror:
            other = max(other, r[0])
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
    how = f'the target {name}' if anchored else "the brightest stars around the recording's RA / Dec"
    info['anchored_on_target'] = anchored
    log(f"solved from {how}: {info['matched']} of {len(det)} stars matched, "
        f'{scale:.3f}"/px, rms {rms:.2f} px')
    return wcs, info
