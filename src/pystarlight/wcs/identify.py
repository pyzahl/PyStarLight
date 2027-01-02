"""Name the brightest stars of a plate-solved field.

astrometry.net's annotations name only stars from its bright-star and HD lists (typically one
to three per field). So the brightest stars are found in the image itself, given the
astrometry.net name when there is one within a few pixels (proper names are kept), and looked up
by position: offline in PySyzygos' local Gaia DR3 catalogue when there is one (localcat: the
Tycho-2 or UCAC4 name, as Occult and OWC show it, and G), else online in SIMBAD (CDS): main
identifier, the usual catalogue IDs (HD, HIP, TYC, Gaia DR3) and V.

SIMBAD lookups need network access and astroquery (pip install "starlight-photometry[catalog]").
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Optional

import numpy as np
from scipy.ndimage import maximum_filter, median_filter

PREFERRED_IDS = ('HD', 'HIP', 'TYC', 'Gaia DR3', 'UCAC4', '2MASS')
SIMBAD_TIMEOUT_S = 20.0     # per lookup (astroquery itself waits as long as the network does)
SIMBAD_RETRY_S = 300.0      # after a failed query SIMBAD is skipped this long (offline in the field)
_simbad_down_until = 0.0


SIMBAD_URL = 'https://simbad.cds.unistra.fr/simbad/'
# SIMBAD at CDS and its mirror at CfA (Harvard): when one fails (CDS answered every request with
# 404 for a while in Nov 2026) the other is asked; the one that answered is asked first from then on
SIMBAD_SERVERS = ['simbad.cds.unistra.fr', 'simbad.harvard.edu']


def _require_simbad():
    """ConnectionError at once when no SIMBAD host can be reached (no waiting per star)."""
    from .catnames import online
    if not any(online(f'https://{h}/simbad/') for h in SIMBAD_SERVERS):
        raise ConnectionError('no network: SIMBAD not reachable')


def _simbad_ask(query):
    """query(client) with an astroquery Simbad client per SIMBAD server in turn, until one answers
    (a None result is an answer); the error of each server otherwise."""
    from astroquery.simbad import Simbad

    from .catnames import online
    errors = []
    for host in list(SIMBAD_SERVERS):
        if not online(f'https://{host}/simbad/'):
            errors.append(f'{host}: not reachable')
            continue
        q = Simbad()
        q.server = host
        try:
            result = query(q)
        except Exception as e:
            errors.append(f'{host}: {str(e).splitlines()[0] if str(e) else type(e).__name__}')
            continue
        if host != SIMBAD_SERVERS[0]:               # ask the one that answered first next time
            SIMBAD_SERVERS.remove(host)
            SIMBAD_SERVERS.insert(0, host)
        return result
    raise ConnectionError('SIMBAD unavailable (' + '; '.join(errors) + ')')


def radec_text(ra: float, dec: float) -> str:
    """Sky position as sexagesimal text.

    Args:
        ra (float): right ascension, deg.
        dec (float): declination, deg.

    Returns:
        str: 'hh:mm:ss.s +dd:mm:ss.s', or '' without a finite position.
    """
    if not (math.isfinite(ra) and math.isfinite(dec)):
        return ''
    from astropy.coordinates import SkyCoord
    # astropy 8 with numpy 2.5 warns "invalid value encountered in do_format" for any angle
    with np.errstate(invalid='ignore'):
        return SkyCoord(ra, dec, unit='deg').to_string('hmsdms', precision=1, sep=':')


@dataclass
class FieldStar:
    x: float
    y: float
    flux: float                      # 2 pi A sigma^2 of the Gaussian fit (instrumental)
    fwhm: float
    saturated: bool
    ra: float = float('nan')         # deg, from the plate solution
    dec: float = float('nan')
    name: str = ''                   # best name: proper name, else TYC / UCAC4 (local), else SIMBAD's
    ids: dict = field(default_factory=dict)   # catalogue -> id, e.g. {'HD': 'HD 197161'}
    vmag: Optional[float] = None
    source: str = ''                 # 'astrometry.net' | 'Gaia DR3 (local)' | 'SIMBAD' | ''
    sep_arcsec: Optional[float] = None
    gmag: Optional[float] = None     # Gaia G (local catalogue)

    @property
    def radec(self) -> str:
        """The star's position as 'hh:mm:ss.s +dd:mm:ss.s' (radec_text)."""
        return radec_text(self.ra, self.dec)

    def label(self) -> str:
        """Name and magnitude, e.g. 'HD 197161 V=8.12'.

        Returns:
            str: the label ('?' without a name).
        """
        return f'{self.name or "?"}{self.mag_text()}'

    def mag_text(self) -> str:
        """The magnitude part of the label.

        Returns:
            str: ' V=..' when known, else ' G=..', else ''.
        """
        if self.vmag is not None:
            return f' V={self.vmag:.2f}'
        return f' G={self.gmag:.2f}' if self.gmag is not None else ''


def brightest_stars(image: np.ndarray, n: int = 3, min_sep: int = 15, border: int = 10,
                    saturation: Optional[float] = None,
                    stamp: Optional[tuple[int, int]] = None) -> list[FieldStar]:
    """The n brightest stars by fitted flux (not by peak, so wide and saturated stars rank right).

    Args:
        image (numpy.ndarray): the image (or stack).
        n (int): stars returned.
        min_sep (int): smallest distance between two peaks, px; peaks in a found star's halo
            (3 FWHM) belong to it.
        border (int): rows / columns at the edge not searched, px.
        saturation (float | None): level counted as saturated; None: 98 % of the brightest pixel.
        stamp (tuple[int, int] | None): (top, bottom) rows of a burnt-in timestamp (VTI, ADV), never
            searched; None: detected (solve.stamp_rows), else its saturated digits would be the
            "brightest stars".

    Returns:
        list[FieldStar]: up to n stars (position, flux, FWHM, saturated), brightest first.
    """
    from ..globaltrack import fit_peak
    from .solve import stamp_rows
    img = np.asarray(image, dtype=np.float64)
    top, bottom = stamp if stamp is not None else stamp_rows(img)
    sm = median_filter(img, 3)
    bg = np.median(sm)
    noise = 1.4826 * np.median(np.abs(sm - bg)) or 1.0
    peaks = (sm == maximum_filter(sm, 2 * min_sep + 1)) & (sm > bg + 8 * noise)
    peaks[:top + border, :] = peaks[img.shape[0] - bottom - border:, :] = False
    peaks[:, :border] = peaks[:, -border:] = False
    ys, xs = np.nonzero(peaks)
    order = np.argsort(sm[ys, xs])[::-1][:max(20 * n, 200)]   # bright stars' halos give many peaks
    sky = img[top:img.shape[0] - bottom]
    sat = saturation if saturation is not None else (sky.max() * 0.98)
    stars = []
    for j in order:
        f = fit_peak(img, xs[j], ys[j], 3, half=10)
        if not f.ok:
            continue
        flux = 2 * math.pi * f.amp * f.sigma ** 2
        # a peak in the halo of a star already found belongs to it
        if any(math.hypot(s.x - f.x, s.y - f.y) < max(min_sep, 3 * s.fwhm) for s in stars):
            continue
        stars.append(FieldStar(f.x, f.y, flux, f.fwhm, bool(img[int(round(f.y)), int(round(f.x))] >= sat)))
    stars.sort(key=lambda s: s.flux, reverse=True)
    return stars[:n]


def astrometry_annotations(job_id: int, api_key: Optional[str] = None) -> list[dict]:
    """Named objects astrometry.net found in a solved job.

    Args:
        job_id (int): the job.
        api_key (str | None): astrometry.net API key; None: from the private config.

    Returns:
        list[dict]: [{'names', 'x', 'y', 'type', 'vmag'}].
    """
    from ..config import load
    from .astrometry_client import Client
    c = Client(tracer=lambda m: None)
    c.login(api_key or load()['astrometry']['api_key'])
    out = []
    for a in c.annotate_data(int(job_id)).get('annotations', []):
        out.append({'names': a.get('names', []), 'x': a.get('pixelx'), 'y': a.get('pixely'),
                    'type': a.get('type', ''), 'vmag': a.get('vmag')})
    return out


def simbad_lookup(ra: float, dec: float, radius_arcsec: float = 10.0,
                  timeout: float = SIMBAD_TIMEOUT_S) -> Optional[dict]:
    """Nearest SIMBAD object with a V magnitude (else nearest at all) within the radius.

    astroquery's network calls have no time limit, so the query runs in a thread that is left
    behind when it does not answer in time.

    Args:
        ra (float): right ascension, deg.
        dec (float): declination, deg.
        radius_arcsec (float): search radius, arcsec.
        timeout (float): seconds to wait.

    Returns:
        dict | None: the object (main_id, ids, vmag, sep_arcsec), None if nothing there.

    Raises:
        TimeoutError: SIMBAD did not answer in time.
        ImportError: astroquery missing.
    """
    _require_simbad()
    box = {}

    def work():
        try:
            box['hit'] = _simbad_query(ra, dec, radius_arcsec)
        except Exception as e:
            box['error'] = e
    t = threading.Thread(target=work, daemon=True)      # left behind if SIMBAD never answers
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise TimeoutError(f'SIMBAD did not answer within {timeout:.0f} s')
    if 'error' in box:
        raise box['error']
    return box['hit']


def _simbad_query(ra: float, dec: float, radius_arcsec: float) -> Optional[dict]:
    import astropy.units as u
    from astropy.coordinates import SkyCoord
    c = SkyCoord(ra, dec, unit='deg')

    def query(s):
        s.add_votable_fields('V', 'ids')
        return s.query_region(c, radius=radius_arcsec * u.arcsec)
    r = _simbad_ask(query)
    if r is None or len(r) == 0:
        return None
    sep = c.separation(SkyCoord(r['ra'], r['dec'], unit='deg')).arcsec
    has_v = np.array([not np.ma.is_masked(v) and np.isfinite(v) for v in r['V']])
    k = int(np.argmin(np.where(has_v, sep, sep + 1e6)))
    ids = {}
    for ident in str(r['ids'][k]).split('|'):
        ident = ident.strip()
        for cat in PREFERRED_IDS:
            if ident.startswith(cat + ' ') and cat not in ids:
                ids[cat] = ident
    v = r['V'][k]
    return {'main_id': ' '.join(str(r['main_id'][k]).split()), 'ids': ids,
            'vmag': None if np.ma.is_masked(v) else float(v), 'sep_arcsec': float(sep[k])}


def _annotations(job_id, annotations, log):
    if annotations is None and job_id is not None:
        try:
            return astrometry_annotations(job_id)
        except Exception as e:      # names are a bonus; never fail the solve for them
            log(f'astrometry.net annotations unavailable: {e}')
    return annotations or []


def _catalog(catalog):
    """'auto': PySyzygos' local catalogue from the config (or None); else as given."""
    if catalog != 'auto':
        return catalog
    try:
        from .localcat import local_catalog
        return local_catalog()
    except Exception as e:          # an unreadable catalogue: names from SIMBAD instead
        print(f'local star catalogue unavailable: {e}')
        return None


def name_star(s: FieldStar, wcs, annotations: list, use_simbad: bool = True,
              match_px: float = 5.0, log=print, radius_arcsec: float = 10.0, catalog=None) -> FieldStar:
    """Fill a star's RA/Dec, and name / IDs / magnitude where available.

    Sources in order: astrometry.net annotations, the local catalogue (a localcat.LocalGaia; 'auto'
    finds it) and, if that has no star there, SIMBAD. A proper name from astrometry.net stays; HD /
    BD names give way to the catalogue's. After a SIMBAD failure SIMBAD is skipped for a while.

    Args:
        s (FieldStar): the star (changed in place).
        wcs (astropy.wcs.WCS): plate solution for its pixel position.
        annotations (list[dict]): astrometry.net annotations (astrometry_annotations).
        use_simbad (bool): ask SIMBAD when the local catalogue has no star there.
        match_px (float): annotation match radius, px.
        log (Callable[[str], None]): messages.
        radius_arcsec (float): catalogue / SIMBAD search radius (wide fields need more: simbad_radius).
        catalog (localcat.LocalGaia | str | None): local catalogue, 'auto' or None.

    Returns:
        FieldStar: the same star, filled in.
    """
    global _simbad_down_until
    catalog = _catalog(catalog)
    s.ra, s.dec = (float(v) for v in wcs.all_pix2world(s.x, s.y, 0))
    near = [a for a in annotations if a['x'] is not None and a['names']
            and math.hypot(a['x'] - s.x, a['y'] - s.y) <= match_px]
    near.sort(key=lambda a: a['type'] != 'bright')          # proper names first
    if near:
        s.name = _nice_name(near[0]['names'])
        s.ids = {'astrometry.net': ' / '.join(n for b in near for n in b['names'])}
        s.vmag = next((b['vmag'] for b in near if b.get('vmag')), None)
        s.source = 'astrometry.net'
    local = catalog.lookup(s.ra, s.dec, radius_arcsec) if catalog is not None else None
    if local:
        s.ids = {**local['ids'], **s.ids}
        s.gmag, s.sep_arcsec = local['gmag'], local['sep_arcsec']
        if not (near and near[0]['type'] == 'bright'):      # a proper name stays, HD / BD give way
            s.name, s.source = local['name'], 'Gaia DR3 (local)'
        return s
    if use_simbad and time.monotonic() < _simbad_down_until:
        log('SIMBAD skipped (unreachable a moment ago)')
    elif use_simbad:
        try:
            hit = simbad_lookup(s.ra, s.dec, radius_arcsec)
        except Exception as e:
            log(f'SIMBAD lookup failed: {e}')
            _simbad_down_until = time.monotonic() + SIMBAD_RETRY_S
            hit = None
        if hit:
            s.ids = {**hit['ids'], **s.ids}
            s.sep_arcsec = hit['sep_arcsec']
            if s.vmag is None:
                s.vmag = hit['vmag']
            if not s.name:
                s.name, s.source = hit['main_id'], 'SIMBAD'
    return s


def simbad_object(name: str, timeout: float = SIMBAD_TIMEOUT_S) -> Optional[dict]:
    """SIMBAD's object of that name.

    Args:
        name (str): object name (e.g. 'HD 197161').
        timeout (float): seconds to wait.

    Returns:
        dict | None: {'name', 'ra', 'dec', 'vmag', 'ids'}, None if SIMBAD does not know it.

    Raises:
        TimeoutError: SIMBAD did not answer in time.
    """
    _require_simbad()
    box = {}

    def work():
        try:
            def query(q):
                q.add_votable_fields('V', 'ids')
                return q.query_object(name)
            r = _simbad_ask(query)
            if r is not None and len(r):
                ids = {}
                for ident in str(r['ids'][0]).split('|'):
                    ident = ident.strip()
                    for cat in PREFERRED_IDS:
                        if ident.startswith(cat + ' ') and cat not in ids:
                            ids[cat] = ident
                v = r['V'][0]
                box['hit'] = {'name': ' '.join(str(r['main_id'][0]).split()), 'ra': float(r['ra'][0]),
                              'dec': float(r['dec'][0]), 'ids': ids,
                              'vmag': None if np.ma.is_masked(v) else float(v)}
        except Exception as e:
            box['error'] = e
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise TimeoutError(f'SIMBAD did not answer within {timeout:.0f} s')
    if 'error' in box:
        raise box['error']
    return box.get('hit')


def parse_radec(text: str) -> Optional[tuple[float, float]]:
    """Sky position from text.

    Args:
        text (str): '20:40:52.0 +45:14:06', '20 40 52.0 +45 14 06' (hours, deg) or
            '310.2168 45.2349' (deg).

    Returns:
        tuple[float, float] | None: (RA, Dec) in degrees; None if the text is not coordinates.
    """
    t = text.strip()
    if not t or any(ch.isalpha() for ch in t.replace('h', '').replace('m', '').replace('s', '')
                    .replace('d', '')):
        return None
    try:
        from astropy import units as u
        from astropy.coordinates import SkyCoord
        parts = t.replace(',', ' ').split()
        if len(parts) == 2 and ':' not in t and 'h' not in t:
            c = SkyCoord(float(parts[0]), float(parts[1]), unit='deg')
        else:
            c = SkyCoord(t, unit=(u.hourangle, u.deg))
    except (ValueError, TypeError):
        return None
    return float(c.ra.deg), float(c.dec.deg)


def find_star(text: str, wcs, shape: tuple, catalog=None, epoch: Optional[float] = None,
              simbad: bool = True, log=print, times: Optional[tuple[float, float]] = None,
              site: Optional[dict] = None) -> Optional[dict]:
    """A star given by name or position, for marking it on the image.

    Gaia DR3 / UCAC4 / TYC / HIP names are looked for in the local catalogue in the solved field
    (offline, also stars too faint to show), without one at the VO services (GAVO / ESA, as the
    camera's target; simbad=True allows the network). RA/Dec text is named after the catalogue star
    within 5". An asteroid ('(476) Hedwig', '2003 SB60') gives the star on its path during the
    recording (wcs.asteroid, JPL Horizons) with 'asteroid' set. Anything else (HD 197161, ...) is
    asked from SIMBAD, and a name SIMBAD does not know from Horizons as an asteroid name.

    Args:
        text (str): star name, catalogue ID, coordinates or asteroid.
        wcs (astropy.wcs.WCS): plate solution (field centre and size).
        shape (tuple): image shape (height, width).
        catalog (localcat.LocalGaia | None): local catalogue.
        epoch (float | None): decimal year (proper motions).
        simbad (bool): allow network services (VO, SIMBAD, Horizons).
        log (Callable[[str], None]): messages.
        times (tuple[float, float] | None): first and last JD of the recording (asteroids).
        site (dict | None): {'lat', 'lon', 'alt_m'} of the observer (asteroids).

    Returns:
        dict | None: {'name', 'ids', 'gmag', 'vmag', 'ra', 'dec', 'source'[, 'asteroid']}; None when
        not found.
    """
    from .localcat import parse_star_id, star_entry
    h, w = shape[:2]
    ra0, dec0 = (float(v) for v in wcs.pixel_to_world_values((w - 1) / 2, (h - 1) / 2))
    from astropy.wcs.utils import proj_plane_pixel_scales
    scale = float(np.mean(proj_plane_pixel_scales(wcs.celestial))) * 3600.0
    radius = 0.6 * math.hypot(w, h) * scale                  # the field and a little more
    out = None
    if catalog is not None and parse_star_id(text) is not None:
        out = catalog.find(text, ra0, dec0, radius, epoch)
        if out is None:                     # the catalogue has the field: SIMBAD would not help
            log(f'not in the local catalogue within {radius / 60:.0f}\' of the field centre')
            return None
    elif simbad and parse_star_id(text) is not None:
        hit = _vo_star(text, epoch, log)    # no local catalogue: GAVO / ESA (SIMBAD lacks most UCAC4)
        if hit is not None:
            return hit
    pos = parse_radec(text) if out is None else None
    if pos is not None:
        hit = catalog.cone(*pos, 5.0, epoch) if catalog is not None else []
        out = star_entry(hit[0]) if hit else {'name': f'{pos[0]:.5f} {pos[1]:+.5f}', 'ids': {},
                                              'gmag': None, 'ra': pos[0], 'dec': pos[1]}
    if out is not None:
        out.setdefault('vmag', None)
        out['source'] = 'Gaia DR3 (local)' if out.get('ids') else 'position'
        return out
    from . import asteroid
    body = asteroid.parse_asteroid(text) if pos is None and parse_star_id(text) is None else None
    if body is not None:
        return asteroid.target(body, catalog, epoch, times, site, log)
    if simbad:
        try:
            hit = simbad_object(text)
        except Exception as e:                  # no network, no astroquery, timeout
            log(f'SIMBAD: {e}')
            hit = None
        if hit is not None:
            return {**hit, 'gmag': None, 'source': 'SIMBAD'}
        if times is not None and parse_star_id(text) is None and re.search(r'[A-Za-z]{3}', text):
            return asteroid.target(asteroid.body_by_name(text), catalog, epoch, times, site, log)
    return None


def _vo_star(text: str, epoch: Optional[float], log) -> Optional[dict]:
    """A catalogue name (UCAC4 / TYC / Gaia DR3) from the VO services (catnames.resolve_target,
    as the camera does) in find_star's layout; None when not found there (SIMBAD is asked next)."""
    from . import catnames
    try:
        st = catnames.resolve_target(text, epoch, catalog=None, log=lambda m: None)
    except Exception as e:                      # not a name it knows (HIP), not found, no network
        log(f'{text}: {e}')
        return None
    mag, band = st.get('mag'), st.get('band', '')
    known = mag is not None and math.isfinite(mag)
    return {'name': st['name'], 'ids': st.get('ids', {}), 'ra': st['ra'], 'dec': st['dec'],
            'gmag': mag if known and band == 'G' else None,
            'vmag': mag if known and band in ('V', 'VT') else None,
            'mag': mag if known else None, 'band': band, 'source': st.get('source', 'VO')}


def simbad_radius(wcs) -> float:
    """SIMBAD search radius for a solution: 10", or 2 pixels on coarse scales.

    On a 24 mm lens (20"/px) peak fit and solution are good to a pixel or so.

    Args:
        wcs (astropy.wcs.WCS): the plate solution.

    Returns:
        float: radius, arcsec.
    """
    from astropy.wcs.utils import proj_plane_pixel_scales
    scale = float(np.mean(proj_plane_pixel_scales(wcs.celestial))) * 3600.0
    return max(10.0, 2.0 * scale)


def identify(image: np.ndarray, wcs, n: int = 3, job_id: Optional[int] = None,
             annotations: Optional[list] = None, use_simbad: bool = True,
             match_px: float = 5.0, log=print, catalog='auto') -> list[FieldStar]:
    """Brightest n stars of the (stacked) image with RA/Dec, and names where available.

    Args:
        image (numpy.ndarray): the plate-solved image.
        wcs (astropy.wcs.WCS): its solution.
        n (int): stars to identify.
        job_id (int | None): astrometry.net job for annotations.
        annotations (list | None): annotations already fetched (skips job_id).
        use_simbad (bool): ask SIMBAD where the local catalogue has nothing.
        match_px (float): annotation match radius, px.
        log (Callable[[str], None]): messages.
        catalog (localcat.LocalGaia | str | None): local catalogue, 'auto' or None.

    Returns:
        list[FieldStar]: the stars, brightest first.
    """
    stars = brightest_stars(image, n)
    ann = _annotations(job_id, annotations, log)
    radius = simbad_radius(wcs)
    catalog = _catalog(catalog)
    return [name_star(s, wcs, ann, use_simbad, match_px, log, radius, catalog) for s in stars]


def identify_positions(image: np.ndarray, wcs, positions: dict, search: float = 8.0,
                       job_id: Optional[int] = None, annotations: Optional[list] = None,
                       use_simbad: bool = True, log=print, catalog='auto') -> dict:
    """Name the stars in given apertures.

    Each position is refined with a peak fit on `image` (use the stack that was plate-solved, so the
    pixel position belongs to the same frames as the WCS). If no star is found the aperture centre is
    looked up as is.

    Args:
        image (numpy.ndarray): the plate-solved image.
        wcs (astropy.wcs.WCS): its solution.
        positions (dict): {name: (x, y)}, px.
        search (float): peak-fit search radius, px.
        job_id (int | None): astrometry.net job for annotations.
        annotations (list | None): annotations already fetched.
        use_simbad (bool): ask SIMBAD where the local catalogue has nothing.
        log (Callable[[str], None]): messages.
        catalog (localcat.LocalGaia | str | None): local catalogue, 'auto' or None.

    Returns:
        dict: {name: FieldStar}.
    """
    from ..globaltrack import fit_peak
    img = np.asarray(image, dtype=np.float64)
    ann = _annotations(job_id, annotations, log)
    catalog = _catalog(catalog)
    sat = img.max() * 0.98
    out = {}
    for name, (x, y) in positions.items():
        f = fit_peak(img, x, y, search, half=10)
        if f.ok:
            st = FieldStar(f.x, f.y, 2 * math.pi * f.amp * f.sigma ** 2, f.fwhm,
                           bool(img[int(round(f.y)), int(round(f.x))] >= sat))
        else:
            st = FieldStar(float(x), float(y), float('nan'), float('nan'), False)
        log(f'looking up {name}')
        out[name] = name_star(st, wcs, ann, use_simbad, log=log, radius_arcsec=simbad_radius(wcs),
                              catalog=catalog)
    return out


def _nice_name(names: list[str]) -> str:
    """['α Cyg / 50 Cyg', 'Deneb / Arided / ...'] -> 'Deneb (α Cyg)'; ['HD 197161'] -> 'HD 197161'."""
    first = [n.split(' / ')[0].strip() for n in names]
    return f'{first[-1]} ({first[0]})' if len(first) > 1 else first[0]


def save_stars(path: str, stars: list[FieldStar]):
    """Save identified stars as JSON.

    Args:
        path (str): the file.
        stars (list[FieldStar]): the stars.
    """
    with open(path, 'w') as f:
        json.dump([asdict(s) for s in stars], f, indent=1)


def load_stars(path: str) -> list[FieldStar]:
    """Load stars saved by save_stars.

    Args:
        path (str): the file.

    Returns:
        list[FieldStar]: the stars.
    """
    with open(path) as f:
        return [FieldStar(**d) for d in json.load(f)]
