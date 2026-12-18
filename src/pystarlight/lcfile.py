"""Light curves from files, for fits without a movie (EXPERIMENTAL, used by pystarlight transit):
TESS / Kepler light-curve FITS from MAST (`*_lc.fits`) and plain text / CSV tables."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np

# the time column's zero for the missions' FITS files: BJD_TDB = TIME + offset
TIME_OFFSETS = {'BTJD': 2457000.0, 'BKJD': 2454833.0}


@dataclass
class LightCurveFile:
    """A light curve read from a file.

    Attributes:
        time (numpy.ndarray): times in days on the scale `time_system` names.
        flux (numpy.ndarray): flux (any scale).
        err (numpy.ndarray | None): 1-sigma per point, if the file has it.
        time_system (str): 'BJD_TDB', 'JD_UTC' or '' (unknown: days on the file's own zero).
        time_offset (float): add to `time` for the full Julian date (BTJD: 2457000).
        exposure (float): exposure per point in days (0 when not known).
        name (str): the star's name, if the file names it.
        ra (float), dec (float): its position in degrees (NaN when not known).
        meta (dict): further header values (mission, sector, column used ...).
    """
    time: np.ndarray
    flux: np.ndarray
    err: Optional[np.ndarray]
    time_system: str = ''
    time_offset: float = 0.0
    exposure: float = 0.0
    name: str = ''
    ra: float = float('nan')
    dec: float = float('nan')
    meta: dict = field(default_factory=dict)


def is_light_curve_fits(path) -> bool:
    """Whether a FITS file holds a light-curve table (a binary table with a TIME column) rather
    than an image.

    Args:
        path (str | Path): the file.

    Returns:
        bool: True for a light-curve table.
    """
    from astropy.io import fits
    try:
        with fits.open(path, memmap=True) as hd:
            return any(getattr(h, 'columns', None) is not None and 'TIME' in h.columns.names for h in hd[1:])
    except (OSError, ValueError):
        return False


def read_mission_fits(path, column: str = 'PDCSAP_FLUX', quality: bool = True) -> LightCurveFile:
    """A TESS or Kepler light curve from MAST.

    Args:
        path (str | Path): the `*_lc.fits` file.
        column (str): flux column: 'PDCSAP_FLUX' (systematics removed, crowding corrected) or
            'SAP_FLUX' (simple aperture photometry); its error column '<column>_ERR'.
        quality (bool): drop points with a non-zero QUALITY flag.

    Returns:
        LightCurveFile: times in BTJD / BKJD days (time_offset to BJD_TDB), flux, errors.

    Raises:
        ValueError: no light-curve table or no such column.
    """
    from astropy.io import fits
    with fits.open(path) as hd:
        tab = next((h for h in hd[1:] if getattr(h, 'columns', None) is not None
                    and 'TIME' in h.columns.names), None)
        if tab is None:
            raise ValueError(f'{Path(path).name}: no light-curve table (TIME column)')
        names = tab.columns.names
        if column not in names:
            raise ValueError(f'{Path(path).name}: no column {column} ({", ".join(names)})')
        d = tab.data
        t = np.asarray(d['TIME'], float)
        f = np.asarray(d[column], float)
        e = np.asarray(d[column + '_ERR'], float) if column + '_ERR' in names else None
        ok = np.isfinite(t) & np.isfinite(f)
        if quality and 'QUALITY' in names:
            ok &= np.asarray(d['QUALITY']) == 0
        h0, h1 = hd[0].header, tab.header
        unit = str(h1.get('TUNIT1', '') or h1.get('TIMEUNIT', ''))
        system = 'BTJD' if 'BTJD' in unit or h0.get('TELESCOP') == 'TESS' else \
            ('BKJD' if 'BKJD' in unit or h0.get('TELESCOP') == 'Kepler' else '')
        offset = float(h1.get('BJDREFI', 0)) + float(h1.get('BJDREFF', 0)) or TIME_OFFSETS.get(system, 0.0)
        exposure = 0.0
        for key in ('TIMEDEL', 'INT_TIME'):        # TIMEDEL: days between points
            if h1.get(key):
                exposure = float(h1[key]) if key == 'TIMEDEL' else float(h1[key]) / 86400.0
                break
        name = str(h0.get('OBJECT', '') or (f"TIC {h0['TICID']}" if h0.get('TICID') else ''))
        ra, dec = float(h0.get('RA_OBJ', np.nan) or np.nan), float(h0.get('DEC_OBJ', np.nan) or np.nan)
        meta = {'mission': str(h0.get('TELESCOP', '')), 'sector': h0.get('SECTOR'),
                'quarter': h0.get('QUARTER'), 'column': column, 'file': Path(path).name}
    return LightCurveFile(time=t[ok], flux=f[ok], err=None if e is None else e[ok],
                          time_system='BJD_TDB' if offset else '', time_offset=offset, exposure=exposure,
                          name=name, ra=ra, dec=dec, meta={k: v for k, v in meta.items() if v is not None})


def read_table(path, time_col: Optional[str] = None, flux_col: Optional[str] = None,
               err_col: Optional[str] = None, time_system: str = '') -> LightCurveFile:
    """A light curve from a text table (CSV, whitespace or semicolon separated, '#' comments).

    Args:
        path (str | Path): the file; a first line with names is used as the header.
        time_col (str | None): name of the time column (days); None: the first one named like
            time / jd / bjd / hjd, else the first column.
        flux_col (str | None): flux column; None: the first named like flux / rel / norm, else the second.
        err_col (str | None): error column; None: the first named like err / sigma, else none.
        time_system (str): 'BJD_TDB', 'JD_UTC' or '' for the time column; '': from its name (a name
            with 'bjd' -> BJD_TDB; 'jd' / 'jd_utc' -> JD_UTC; else unknown).

    Returns:
        LightCurveFile: the columns as read (rows with a missing value dropped).

    Raises:
        ValueError: fewer than two columns or no numeric rows.
    """
    text = Path(path).read_text().splitlines()
    rows = [ln for ln in text if ln.strip() and not ln.lstrip().startswith('#')]
    if not rows:
        raise ValueError(f'{Path(path).name}: empty')
    sep = ',' if ',' in rows[0] else (';' if ';' in rows[0] else None)

    def split(ln):
        """The fields of one line."""
        return [x.strip() for x in (ln.split(sep) if sep else ln.split())]
    head = split(rows[0])
    try:
        [float(x) for x in head]
        names, body = [f'c{k}' for k in range(len(head))], rows
    except ValueError:
        names, body = [h.lower() for h in head], rows[1:]
    if len(names) < 2:
        raise ValueError(f'{Path(path).name}: needs a time and a flux column')

    def pick(want, keys, default):
        """Index of the wanted column (by name or the first matching key)."""
        if want:
            return names.index(want.lower())
        for k, n in enumerate(names):
            if any(key in n for key in keys):
                return k
        return default
    it = pick(time_col, ('time', 'bjd', 'hjd', 'jd', 'date'), 0)
    iflux = pick(flux_col, ('flux', 'rel', 'norm', 'mag'), 1 if it != 1 else 0)
    ierr = pick(err_col, ('err', 'sigma', 'unc'), None)
    vals = []
    for ln in body:
        f = split(ln)
        try:
            vals.append([float(f[it]), float(f[iflux]), float(f[ierr]) if ierr is not None else np.nan])
        except (ValueError, IndexError):
            continue
    if not vals:
        raise ValueError(f'{Path(path).name}: no numeric rows')
    a = np.array(vals)
    ok = np.isfinite(a[:, 0]) & np.isfinite(a[:, 1])
    a = a[ok]
    err = a[:, 2] if ierr is not None and np.all(np.isfinite(a[:, 2])) else None
    if not time_system:                 # from the column's name: BJD_TDB, JD_UTC
        tn = names[it]
        time_system = 'BJD_TDB' if 'bjd' in tn else ('JD_UTC' if tn in ('jd', 'jd_utc', 'jdutc') else '')
    return LightCurveFile(time=a[:, 0], flux=a[:, 1], err=err, time_system=time_system,
                          meta={'file': Path(path).name, 'columns': [names[it], names[iflux]]
                                + ([names[ierr]] if ierr is not None else [])})


def read_light_curve(path, **kw) -> LightCurveFile:
    """A light curve from a mission FITS file or a text table, chosen by the file.

    Args:
        path (str | Path): `*.fits` / `*.fit` light-curve table, else a text table.
        **kw: passed on to read_mission_fits (column, quality) or read_table (columns, time_system).

    Returns:
        LightCurveFile: the light curve.
    """
    if Path(path).suffix.lower() in ('.fits', '.fit', '.fts'):
        return read_mission_fits(path, **{k: v for k, v in kw.items() if k in ('column', 'quality')})
    return read_table(path, **{k: v for k, v in kw.items()
                               if k in ('time_col', 'flux_col', 'err_col', 'time_system')})
