"""`pystarlight tesscut`: TESS pixel series from MAST around a star, as a FITS frame folder.

    pystarlight tesscut "TYC 1873-01234-1" --event 2023-11-30T03:12 --hours 3
    pystarlight tesscut "89.8 23.4" --asteroid "(488) Kreusa" --event 2023-11-30T03:12 --size 25
    pystarlight tesscut WASP-18 --list                  # sectors, FFI cadence, 2 min / 20 s target files
    pystarlight tesscut WASP-18 --source tpf20 --sector 69 --event 2023-09-01T00:00 --hours 6
    pystarlight tesscut --gui                            # the same in a window (tesscut_gui)

Sources (MAST, public, no key):
  * ffi: TESScut cut-out of the full-frame images (astrocut, any position TESS observed; 30 min in
    sectors 1-26, 10 min in 27-55, 200 s from 56); product SPOC, or TICA (quick-look, earlier);
  * tpf120 / tpf20: the SPOC target pixel file (2 min / 20 s; only stars on the target lists,
    ~11 x 11 px). A single 200 s cadence cannot time an event inside it; 120 s / 20 s can.

TESS pixels are 21"; the PSF holds ~50 % of a star's light in one pixel, ~90 % in 2 x 2. Each 200 s
FFI is the sum of 100 x 2 s exposures with cosmic-ray mitigation (CRMITEN: in each block of CRBLKSZ
= 10 frames, the highest and lowest value per pixel are dropped; DEADC 0.792 = the integrating
share): a dip of a few seconds inside one block is mostly removed with the lowest value. The cube's
header values are kept in each frame (CRMITEN, CRBLKSZ, DEADC, INT_TIME, NUM_FRM, FRAMETIM).

Frames: <out>/<name>_s<sector>_<source>/frame_NNNNN.fits, as tests/mast_lc_cubes.py writes them
(calibrated flux + background x cadence, in e-, one scale and offset for the series as uint16,
PSLSCALE / PSLOFFS; each TESS pixel repeated --zoom x --zoom; DATE-OBS = exposure start, UTC at the
spacecraft from TIME - TIMECORR; flagged cadences left out unless --keep-flagged). Next to the folder:
<folder>.apertures.json (the target, so `pystarlight analyze <folder>` opens with it),
<folder>.tesscut.json (what was fetched, sector, camera / CCD, timing, the asteroid's track) and the
cube itself (kept in <out>/cubes/).

An asteroid (--asteroid) is placed with JPL Horizons as seen FROM TESS (location 500@-95): TESS is up
to ~375,000 km from the Earth, which moves a main-belt asteroid by up to ~15 TESS pixels against the
geocentric position. The track (pixel x / y per frame, V) and its closest approach to the target go
into <folder>.tesscut.json. Without a star, the asteroid's position at --event is the centre and the
Gaia DR3 star nearest its track (online) the target.

Network: MAST (tesscut, CAOM, download), JPL Horizons and Gaia TAP (astroquery for Horizons, extra
"catalog"); only sky positions and object names are sent.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import urllib.parse
import urllib.request
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import numpy as np

PIXEL_ARCSEC = 21.0                     # TESS plate scale
TESSCUT = "https://mast.stsci.edu/tesscut/api/v0.1"
MAST_INVOKE = "https://mast.stsci.edu/api/v0/invoke"
MAST_FILE = "https://mast.stsci.edu/api/v0.1/Download/file?uri=mast:TESS/product/"
HORIZONS_TESS = "500@-95"               # JPL Horizons: TESS (spacecraft -95) as the observer
USER_AGENT = "PyStarLight-tesscut"
TIMEOUT_S = 120
BOX = 51                                # PyStarLight's aperture box (output px)
SOURCES = ("ffi", "tica", "tpf120", "tpf20")
SOURCE_TEXT = {"ffi": "FFI cut-out (SPOC)", "tica": "FFI cut-out (TICA quick-look)",
               "tpf120": "target pixel file 2 min", "tpf20": "target pixel file 20 s"}
CUBE_KEYS = ("CRMITEN", "CRBLKSZ", "DEADC", "INT_TIME", "NUM_FRM", "FRAMETIM", "TIMEDEL", "CAMERA",
             "CCD", "SECTOR")

Log = Callable[[str], None]
Progress = Optional[Callable[[int, int], None]]


# ---------------------------------------------------------------- MAST queries

def _open(url: str, data: Optional[bytes] = None, timeout: float = TIMEOUT_S):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT})
    return urllib.request.urlopen(req, timeout=timeout)


def _invoke(request: dict, timeout: float = TIMEOUT_S) -> list[dict]:
    """A MAST API call (`/api/v0/invoke`): its data rows."""
    body = urllib.parse.urlencode({"request": json.dumps({"format": "json", **request})}).encode()
    with _open(MAST_INVOKE, body, timeout) as r:
        got = json.load(r)
    if got.get("status") not in (None, "COMPLETE"):
        raise RuntimeError(f"MAST: {got.get('status')} {got.get('msg', '')}".strip())
    return got.get("data", [])


def mjd_to_unix(mjd: float) -> float:
    """Modified Julian date to unix time.

    Args:
        mjd (float): MJD in days.

    Returns:
        float: unix seconds, the same time scale.
    """
    return (float(mjd) - 40587.0) * 86400.0


@dataclass
class Observation:
    """One TESS data set at the position: an FFI sector (camera / CCD) or a target pixel file."""
    source: str                         # 'ffi' or 'tpf120' / 'tpf20'
    sector: int
    cadence_s: float                    # FFI: by sector; TPF: 120 / 20
    start_unix: float = math.nan
    stop_unix: float = math.nan
    camera: int = 0
    ccd: int = 0
    tic: str = ""
    obs_id: str = ""

    @property
    def filename(self) -> str:
        """The TPF's file name on MAST (empty for an FFI)."""
        if not self.source.startswith("tpf"):
            return ""
        return self.obs_id + ("-tp.fits" if self.obs_id.endswith("_fast") else "_tp.fits")

    def covers(self, unix: float) -> bool:
        """Whether a time lies in the data set's span.

        Args:
            unix (float): unix seconds (UTC).

        Returns:
            bool: False also when the dates are not known.
        """
        return self.start_unix <= unix <= self.stop_unix

    def label(self) -> str:
        """One line for lists: sector, source, cadence, dates, camera / CCD or TIC number.

        Returns:
            str: the line.
        """
        span = (f"{format_utc(self.start_unix)[:10]} .. {format_utc(self.stop_unix)[:10]}"
                if math.isfinite(self.start_unix) else "dates unknown")
        where = f"cam {self.camera} ccd {self.ccd}" if self.source == "ffi" else f"TIC {self.tic}"
        return f"S{self.sector:04d}  {self.source:6s} {self.cadence_s:6.0f} s  {span}  {where}"


def ffi_cadence_s(sector: int) -> float:
    """The full-frame image cadence of a sector (TESS's mission phases).

    Args:
        sector (int): TESS sector, from 1.

    Returns:
        float: the cadence in s: 1800, 600 or 200.
    """
    return 1800.0 if sector <= 26 else 600.0 if sector <= 55 else 200.0


def sectors(ra: float, dec: float) -> list[Observation]:
    """The FFI sectors that observed (ra, dec) (TESScut's sector service), without dates.

    Args:
        ra (float): right ascension in degrees.
        dec (float): declination in degrees.

    Returns:
        list[Observation]: 'ffi' entries, in TESScut's order.

    Raises:
        OSError: MAST cannot be reached.
    """
    url = f"{TESSCUT}/sector?ra={ra:.6f}&dec={dec:.6f}&radius=0m"
    with _open(url) as r:
        rows = json.load(r).get("results", [])
    return [Observation("ffi", int(s["sector"]), ffi_cadence_s(int(s["sector"])), camera=int(s["camera"]),
                        ccd=int(s["ccd"])) for s in rows]


def observations(ra: float, dec: float, radius_arcsec: float = 10.0, log: Log = print) -> list[Observation]:
    """Every TESS data set at (ra, dec): FFI sectors with their dates (MAST CAOM; TESScut's sector list
    when CAOM has none) and the target pixel files of stars within the radius, by sector.

    Args:
        ra (float): right ascension in degrees.
        dec (float): declination in degrees.
        radius_arcsec (float): search radius in arcsec.
        log (Callable[[str], None]): takes messages (a service that fails is only logged).

    Returns:
        list[Observation]: the data sets, sorted by sector, then source; empty if there is none.
    """
    out: list[Observation] = []
    try:
        rows = _invoke({"service": "Mast.Caom.Filtered.Position", "params": {
            "columns": "dataproduct_type,target_name,t_exptime,sequence_number,obs_id,t_min,t_max",
            "filters": [{"paramName": "obs_collection", "values": ["TESS"]}],
            "position": f"{ra:.6f}, {dec:.6f}, {radius_arcsec / 3600:.6f}"}})
    except Exception as e:                      # CAOM down: the sector list still works
        log(f"MAST CAOM: {e}")
        rows = []
    for d in rows:
        oid, seq = str(d.get("obs_id") or ""), int(d.get("sequence_number") or 0)
        t0, t1 = mjd_to_unix(d["t_min"]), mjd_to_unix(d["t_max"])
        if d.get("dataproduct_type") == "image" and d.get("target_name") == "TESS FFI":
            m = re.fullmatch(r"tess-s(\d{4})-(\d)-(\d)", oid)
            if m:
                out.append(Observation("ffi", seq, ffi_cadence_s(seq), t0, t1, int(m.group(2)),
                                       int(m.group(3)), obs_id=oid))
        elif d.get("dataproduct_type") == "timeseries":
            if re.search(r"-s\d{4}-s\d{4}-", oid):          # multi-sector products: no pixels
                continue
            if oid.endswith("-s") or oid.endswith("_fast"):          # SPOC 2 min / 20 s
                src = "tpf20" if oid.endswith("_fast") else "tpf120"
                out.append(Observation(src, seq, 20.0 if src == "tpf20" else 120.0, t0, t1,
                                       tic=str(d.get("target_name")), obs_id=oid))
    if not any(o.source == "ffi" for o in out):
        try:
            out += sectors(ra, dec)
        except Exception as e:
            log(f"TESScut sectors: {e}")
    out.sort(key=lambda o: (o.sector, SOURCES.index(o.source) if o.source in SOURCES else 9))
    return out


def download(url: str, dest: Path, progress: Progress = None, log: Log = print) -> Path:
    """Fetch url into dest (a .part file first); progress(bytes, total or 0).

    Args:
        url (str): the address.
        dest (Path): the file to write (its folder is made).
        progress (Callable[[int, int], None] | None): called with the bytes so far and the total (0 if
            unknown).
        log (Callable[[str], None]): not used.

    Returns:
        Path: dest.

    Raises:
        OSError: the download failed (the .part file stays).
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    with _open(url, timeout=600) as r, open(part, "wb") as f:
        total, got = int(r.headers.get("Content-Length") or 0), 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if progress:
                progress(got, total)
    part.replace(dest)
    return dest


def fetch_cutout(ra: float, dec: float, sector: int, size: int, folder: Path, product: str = "SPOC",
                 progress: Progress = None, log: Log = print) -> Path:
    """A TESScut cut-out (size x size TESS px) of one sector: the FITS cube, extracted into folder.

    Args:
        ra (float): right ascension of the centre in degrees.
        dec (float): declination of the centre in degrees.
        sector (int): TESS sector.
        size (int): edge length in TESS pixels.
        folder (Path): where the cube goes; one already there is not fetched again.
        product (str): 'SPOC' or 'TICA'.
        progress (Callable[[int, int], None] | None): as in `download`.
        log (Callable[[str], None]): takes messages.

    Returns:
        Path: the FITS cube.

    Raises:
        RuntimeError: TESScut's answer holds no FITS file.
        OSError: the download failed.
    """
    q = urllib.parse.urlencode({"ra": f"{ra:.6f}", "dec": f"{dec:.6f}", "y": size, "x": size, "units": "px",
                                "sector": sector, "product": product.upper()})
    stem = f"tesscut_{ra:.5f}_{dec:+.5f}_s{sector:04d}_{size}px_{product.lower()}"
    out = folder / f"{stem}.fits"
    if out.exists():
        log(f"{out.name}: already here")
        return out
    zpath = folder / f"{stem}.zip"
    log(f"TESScut: sector {sector}, {size} x {size} px, {product} (MAST cuts it first: up to a minute)")
    download(f"{TESSCUT}/astrocut?{q}", zpath, progress, log)
    with zipfile.ZipFile(zpath) as z:
        names = [n for n in z.namelist() if n.endswith(".fits")]
        if not names:
            raise RuntimeError(f"TESScut sent no FITS file (sector {sector} at this position?)")
        out.write_bytes(z.read(names[0]))             # MAST's name: tess-s0072-1-3_<ra>_<dec>_25x25_astrocut
    zpath.unlink()
    return out


def fetch_tpf(obs: Observation, folder: Path, progress: Progress = None, log: Log = print) -> Path:
    """The SPOC target pixel file of obs (cached: not fetched again when it is there).

    Args:
        obs (Observation): a 'tpf120' or 'tpf20' data set.
        folder (Path): where the file goes.
        progress (Callable[[int, int], None] | None): as in `download`.
        log (Callable[[str], None]): takes messages.

    Returns:
        Path: the FITS file.

    Raises:
        OSError: the download failed.
    """
    dest = folder / obs.filename
    if dest.exists():
        log(f"{dest.name}: already here")
        return dest
    log(f"MAST: {obs.filename}")
    return download(MAST_FILE + obs.filename, dest, progress, log)


# ---------------------------------------------------------------- the target

def parse_utc(text: str) -> float:
    """'2023-11-30T03:12:05.2', '2023-11-30 03:12', with or without Z -> unix seconds (UTC).

    Args:
        text (str): the time, to the minute, second or fraction (up to 6 digits), or a date alone (0 h).

    Returns:
        float: unix seconds.

    Raises:
        ValueError: another layout.
    """
    t = text.strip().rstrip("Z").replace(" ", "T")
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(t, fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            pass
    raise ValueError(f"'{text}': give UTC as YYYY-MM-DDTHH:MM[:SS[.f]]")


def format_utc(unix: float, digits: int = 1) -> str:
    """A time as 'YYYY-MM-DDTHH:MM:SS.f' (further digits cut off, not rounded).

    Args:
        unix (float): unix seconds (UTC).
        digits (int): decimals of the seconds, 0-6.

    Returns:
        str: the time, without a Z.
    """
    s = datetime.fromtimestamp(unix, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")
    return s[: 20 + digits] if digits else s[:19]


def _tic(number: str) -> tuple[float, float, str]:
    rows = _invoke({"service": "Mast.Catalogs.Filtered.Tic", "params": {
        "columns": "ID,ra,dec,Tmag", "filters": [{"paramName": "ID", "values": [number]}]}})
    if not rows:
        raise LookupError(f"TIC {number}: not in the TIC")
    return float(rows[0]["ra"]), float(rows[0]["dec"]), f"TIC {number}"


def resolve(text: str, epoch_unix: Optional[float] = None, log: Log = print) -> tuple[float, float, str]:
    """A star given as RA Dec, 'TIC n', a Gaia / UCAC4 / TYC designation or a name -> (ra, dec, name),
    moved to the epoch where the catalogue has proper motions.

    Args:
        text (str): the star; coordinates in degrees or h:m:s d:m:s.
        epoch_unix (float | None): the epoch in unix seconds (None: now).
        log (Callable[[str], None]): takes messages.

    Returns:
        tuple[float, float, str]: RA and Dec in degrees, and the name (the coordinates if given so).

    Raises:
        LookupError: the catalogue does not have the star.
    """
    t = text.strip()
    m = re.fullmatch(r"tic\s*(\d+)", t, re.I)
    if m:
        return _tic(m.group(1))
    from .wcs import catnames
    try:
        kind, *v = catnames.parse_target(t)
    except ValueError:
        kind = None
    if kind == "radec":
        return float(v[0]), float(v[1]), f"{v[0]:.5f} {v[1]:+.5f}"
    epoch = None
    if epoch_unix is not None:
        epoch = 1970.0 + epoch_unix / (365.25 * 86400.0)
    if kind is not None:
        star = catnames.resolve_target(t, epoch, log=log)
        return float(star["ra"]), float(star["dec"]), star.get("name") or t
    from astropy.coordinates import SkyCoord  # SIMBAD / NED / VizieR names (Sesame)
    c = SkyCoord.from_name(t)
    return float(c.ra.deg), float(c.dec.deg), t


# ---------------------------------------------------------------- the cube

@dataclass
class Cube:
    """A TESS pixel series (TESScut cut-out or target pixel file), as read from its FITS file."""
    path: Path
    source: str
    flux: np.ndarray                    # (n, h, w) e- per s, background added back
    btjd: np.ndarray                    # mid-exposure, BJD_TDB - 2457000
    mid_unix: np.ndarray                # mid-exposure, UTC at the spacecraft
    quality: np.ndarray
    cadence_s: float
    wcs: object
    header: dict = field(default_factory=dict)
    cadenceno: Optional[np.ndarray] = None
    physical: dict = field(default_factory=dict)       # CCD 'column' / 'row' of pixel (0, 0) (FFI frame)

    @property
    def start_unix(self) -> np.ndarray:
        """Start of each cadence, UTC at the spacecraft, in unix seconds (mid-exposure - cadence / 2)."""
        return self.mid_unix - self.cadence_s / 2

    def pixel(self, ra: float, dec: float) -> tuple[float, float]:
        """(x, y) in the cube's pixels (0-based) of a sky position.

        Args:
            ra (float): right ascension in degrees.
            dec (float): declination in degrees.

        Returns:
            tuple[float, float]: x (column) and y (row), integers at pixel centres.
        """
        x, y = self.wcs.world_to_pixel_values(ra, dec)
        return float(x), float(y)


def read_cube(path: str | Path, source: str = "") -> Cube:
    """Read a TESScut / SPOC pixel file: flux + background, times in UTC at the spacecraft.

    Args:
        path (str | Path): the FITS file.
        source (str): 'ffi', 'tica', 'tpf120' or 'tpf20' ('': from the file name and the cadence).

    Returns:
        Cube: the series; cadences without a time have NaN in `btjd` and `mid_unix`.

    Raises:
        OSError: the file cannot be read.
        KeyError: it has no TIME or FLUX column.
    """
    from astropy.io import fits
    from astropy.time import Time
    from astropy.wcs import WCS
    path = Path(path)
    with fits.open(path) as hl:
        h0, h1, d = hl[0].header, hl[1].header, hl[1].data
        names = d.columns.names
        btjd = np.asarray(d["TIME"], float)
        timecorr = np.asarray(d["TIMECORR"], float) if "TIMECORR" in names else np.zeros_like(btjd)
        flux = np.asarray(d["FLUX"], float)
        if "FLUX_BKG" in names:
            flux = flux + np.nan_to_num(np.asarray(d["FLUX_BKG"], float))
        quality = np.asarray(d["QUALITY"]) if "QUALITY" in names else np.zeros(btjd.size, int)
        cadno = np.asarray(d["CADENCENO"]) if "CADENCENO" in names else None
        wcs = WCS(hl[2].header) if len(hl) > 2 and hl[2].header.get("CTYPE1") else WCS(h1, keysel=["pixel"])
        cadence = float(h1.get("TIMEDEL") or np.nanmedian(np.diff(btjd))) * 86400.0
        header = {k: (h1.get(k) if k in h1 else h0.get(k)) for k in CUBE_KEYS}
        fcol = names.index("FLUX") + 1                         # physical WCS of the FLUX column
        physical = ({"column": int(h1[f"1CRV{fcol}P"]), "row": int(h1[f"2CRV{fcol}P"])}
                    if f"1CRV{fcol}P" in h1 else {})
        header.update({"OBJECT": h0.get("OBJECT", ""), "TICID": h0.get("TICID"), "RA_OBJ": h0.get("RA_OBJ"),
                       "DEC_OBJ": h0.get("DEC_OBJ"), "PROCVER": h0.get("PROCVER") or h0.get("CREATOR")})
    ok = np.isfinite(btjd)
    mid = np.full(btjd.size, np.nan)
    if ok.any():
        utc = Time(btjd[ok] - timecorr[ok] + 2457000.0, format="jd", scale="tdb").utc
        mid[ok] = (utc.jd - 2440587.5) * 86400.0
    if not source:
        tpf = "_tp.fits" in path.name or "-tp.fits" in path.name
        source = ("tpf20" if cadence < 60 else "tpf120") if tpf else "ffi"
    header = {k: (v.item() if hasattr(v, "item") else v) for k, v in header.items() if v is not None}
    return Cube(path, source, flux, btjd, mid, quality, cadence, wcs, header, cadno, physical)


def select(cube: Cube, t_from: Optional[float] = None, t_to: Optional[float] = None,
           keep_flagged: bool = False) -> np.ndarray:
    """Indices of the cadences with data in [t_from, t_to] (unix, mid-exposure), unflagged.

    Args:
        cube (Cube): the series.
        t_from (float | None): first mid-exposure time, unix seconds (None: no limit).
        t_to (float | None): last mid-exposure time, unix seconds (None: no limit).
        keep_flagged (bool): keep cadences with a quality flag.

    Returns:
        numpy.ndarray: the indices, rising.
    """
    good = np.isfinite(cube.mid_unix) & np.array([np.isfinite(f).any() for f in cube.flux])
    if not keep_flagged:
        good &= cube.quality == 0
    if t_from is not None:
        good &= cube.mid_unix >= t_from
    if t_to is not None:
        good &= cube.mid_unix <= t_to
    return np.flatnonzero(good)


# ---------------------------------------------------------------- the asteroid

def asteroid_track(name: str, t_from: float, t_to: float, points: int = 41,
                   log: Log = print) -> tuple[str, list[tuple]]:
    """(Horizons' name, [(unix, ra, dec, V, distance au)]): astrometric positions seen from TESS.

    Args:
        name (str): the asteroid, e.g. '(488) Kreusa'.
        t_from (float): first time, unix seconds (UTC).
        t_to (float): last time, unix seconds (UTC).
        points (int): number of positions, evenly spaced (at least 2).
        log (Callable[[str], None]): not used.

    Returns:
        tuple[str, list[tuple]]: the name, and per point unix seconds, RA and Dec in degrees, V
            magnitude (NaN if not given) and the distance from TESS in au.
    """
    from astroquery.jplhorizons import Horizons

    from .wcs.asteroid import body_by_name, label_of, parse_asteroid
    body = parse_asteroid(name) or body_by_name(name)
    n = max(2, points)
    jds = [2440587.5 + (t_from + (t_to - t_from) * k / (n - 1)) / 86400.0 for k in range(n)]
    eph = Horizons(id=body.horizons_id, id_type=body.id_type, location=HORIZONS_TESS,
                   epochs=jds).ephemerides(quantities="1,9,20")
    vcol = "V" if "V" in eph.colnames else ("Tmag" if "Tmag" in eph.colnames else None)
    pts = [((float(j) - 2440587.5) * 86400.0, float(r), float(d),
            float(v) if vcol and np.isfinite(float(v)) else math.nan, float(au))
           for j, r, d, v, au in zip(eph["datetime_jd"], eph["RA"], eph["DEC"],
                                     eph[vcol] if vcol else [math.nan] * len(eph), eph["delta"])]
    return label_of(str(eph["targetname"][0]), body.label), pts


def track_at(track: list[tuple[float, float, float, float]],
             unix: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The track's (ra, dec) at the given times (linear between Horizons' points).

    Args:
        track (list[tuple]): points as from `asteroid_track` (time, RA, Dec first), in time order.
        unix (numpy.ndarray): times in unix seconds; outside the track its end point is taken.

    Returns:
        tuple[numpy.ndarray, numpy.ndarray]: RA (0-360) and Dec in degrees.
    """
    t = np.array([p[0] for p in track])
    ra = np.unwrap(np.radians([p[1] for p in track]))
    return (np.degrees(np.interp(unix, t, ra)) % 360.0, np.interp(unix, t, [p[2] for p in track]))


def closest_approach(track, ra: float, dec: float) -> tuple[float, float]:
    """(unix, separation in arcsec) of the track's closest approach to (ra, dec), on a 1 s grid.

    Args:
        track (list[tuple]): points as from `asteroid_track`.
        ra (float): right ascension in degrees.
        dec (float): declination in degrees.

    Returns:
        tuple[float, float]: the time in unix seconds and the separation in arcsec.
    """
    t = np.arange(track[0][0], track[-1][0] + 1.0, 1.0)
    a, d = track_at(track, t)
    dra = ((a - ra + 180.0) % 360.0 - 180.0) * np.cos(np.radians(dec))
    sep = np.hypot(dra, d - dec) * 3600.0
    k = int(np.argmin(sep))
    return float(t[k]), float(sep[k])


def tic_cone(ra: float, dec: float, radius_arcsec: float, epoch: float,
             tmag_limit: float = 15.0) -> list[dict]:
    """TIC stars to Tmag tmag_limit within the radius (MAST), moved to `epoch` (TIC: J2000 + proper
    motion): {'name', 'ra', 'dec', 'tmag', 'g', 'gaia'}, brightest first.

    Args:
        ra (float): right ascension of the centre in degrees.
        dec (float): declination of the centre in degrees.
        radius_arcsec (float): radius in arcsec.
        epoch (float): the epoch as a year, e.g. 2023.9.
        tmag_limit (float): faintest Tmag.

    Returns:
        list[dict]: the stars; ra / dec in degrees, 'g' None and 'gaia' '' (Gaia DR2 name) if the TIC has
            none.

    Raises:
        RuntimeError: MAST reports an error.
        OSError: MAST cannot be reached.
    """
    rows = _invoke({"service": "Mast.Catalogs.Tic.Cone",
                    "params": {"ra": ra, "dec": dec, "radius": radius_arcsec / 3600.0}})
    out = []
    for d in rows:
        tm = d.get("Tmag")
        if tm is None or tm > tmag_limit or d.get("ra") is None:
            continue
        yrs = epoch - 2000.0
        pmra, pmdec = d.get("pmRA") or 0.0, d.get("pmDEC") or 0.0          # mas / yr, RA incl. cos Dec
        dec_e = d["dec"] + pmdec * yrs / 3.6e6
        ra_e = d["ra"] + pmra * yrs / 3.6e6 / max(math.cos(math.radians(d["dec"])), 1e-6)
        out.append({"name": f"TIC {d['ID']}", "ra": ra_e, "dec": dec_e, "tmag": float(tm),
                    "g": d.get("GAIAmag"), "gaia": f"Gaia DR2 {d['GAIA']}" if d.get("GAIA") else ""})
    out.sort(key=lambda s: s["tmag"])
    return out


def star_on_track(track, mag_limit: float = 15.0, log: Log = print) -> Optional[dict]:
    """The star nearest the asteroid's track, within a TESS pixel (TIC at MAST, else Gaia DR3 online);
    None if none. Its 'sep_arcsec' and 'closest_unix' say where the track passes it.

    Args:
        track (list[tuple]): points as from `asteroid_track`.
        mag_limit (float): faintest Tmag (Gaia: G).
        log (Callable[[str], None]): takes messages.

    Returns:
        dict | None: the star as from `tic_cone` ('tmag' None for a Gaia DR3 one) with 'sep_arcsec' and
            'closest_unix' (unix seconds).
    """
    mid = track[len(track) // 2]
    half = max(math.hypot((p[1] - mid[1]) * math.cos(math.radians(mid[2])), p[2] - mid[2]) for p in track)
    radius = half * 3600.0 + PIXEL_ARCSEC
    epoch = 1970.0 + mid[0] / (365.25 * 86400.0)
    try:
        stars = tic_cone(mid[1], mid[2], radius, epoch, mag_limit)
    except Exception as e:
        log(f"MAST TIC: {e}; Gaia DR3 instead")
        from .wcs.target_solve import online_cone
        stars = [{**s, "name": f"Gaia DR3 {s['source_id']}", "tmag": None}
                 for s in online_cone(mid[1], mid[2], radius, epoch, mag_limit)]
    best = None
    for s in stars:
        t, sep = closest_approach(track, s["ra"], s["dec"])
        if sep <= PIXEL_ARCSEC and (best is None or sep < best["sep_arcsec"]):
            best = {**s, "sep_arcsec": sep, "closest_unix": t}
    return best


# ---------------------------------------------------------------- frames

def folder_name(name: str, sector: int, source: str) -> str:
    """The frame folder's name, characters other than letters, digits and . + - replaced by '_'.

    Args:
        name (str): the target's or asteroid's name.
        sector (int): TESS sector.
        source (str): one of `SOURCES`.

    Returns:
        str: '<name>_s<sector>_<source>'.
    """
    safe = re.sub(r"[^A-Za-z0-9.+-]+", "_", name).strip("_") or "tess"
    return f"{safe}_s{sector:04d}_{source}"


def write_frames(cube: Cube, idx: np.ndarray, folder: Path, zoom: int = 3, name: str = "TESS",
                 target: Optional[tuple[float, float, str]] = None, log: Log = print) -> Path:
    """FITS frames frame_NNNNN.fits of the cadences idx (see the module text) and, for a target on
    the frames, <folder>.apertures.json.

    Args:
        cube (Cube): the series.
        idx (numpy.ndarray): indices of the cadences, from `select`.
        folder (Path): the frame folder; frame_*.fits already in it are deleted.
        zoom (int): output pixels per TESS pixel on each axis.
        name (str): OBJECT in the frames' headers.
        target (tuple[float, float, str] | None): RA and Dec in degrees and the name.
        log (Callable[[str], None]): takes messages.

    Returns:
        Path: the folder.

    Raises:
        ValueError: idx is empty.
    """
    from astropy.io import fits
    if not len(idx):
        raise ValueError("no cadences with data in that time span")
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("frame_*.fits"):
        old.unlink()
    cube_e = cube.flux[idx] * cube.cadence_s                                # e- per cadence
    lo, hi = np.nanpercentile(cube_e, 0.01), np.nanmax(np.nanmedian(cube_e, axis=0))
    scale = 40000.0 / (hi - lo) if hi > lo else 1.0
    offset = 100.0 - lo * scale
    hdr_cube = cube.header
    out = None
    for k, i in enumerate(idx):
        img = cube_e[k]
        img = np.nan_to_num(img, nan=float(np.nanmedian(img)))
        img = np.clip(np.round(img * scale + offset), 0, 65535)
        out = np.kron(img, np.ones((zoom, zoom))).astype(np.uint16)
        h = fits.Header()
        h["DATE-OBS"] = (format_utc(cube.start_unix[i], 6), "UTC, start of the cadence (spacecraft)")
        h["EXPTIME"] = (cube.cadence_s, "s, cadence (TESS integrates DEADC of it)")
        h["OBJECT"] = name
        h["TELESCOP"] = "TESS"
        for key in CUBE_KEYS:
            if key in hdr_cube:
                h[key] = hdr_cube[key]
        h["BTJD"] = (float(cube.btjd[i]), "mid-exposure, BJD_TDB - 2457000 (barycentric)")
        if cube.cadenceno is not None:
            h["CADENCEN"] = int(cube.cadenceno[i])
        h["QUALITY"] = int(cube.quality[i])
        h["PSLSCALE"] = (scale, "value = e- per TESS pixel x this + PSLOFFS")
        h["PSLOFFS"] = (offset, "pedestal added")
        h["PSLZOOM"] = (zoom, "output pixels per TESS pixel (each axis)")
        h["ORIGIN"] = f"pystarlight tesscut ({SOURCE_TEXT.get(cube.source, cube.source)}, MAST)"
        fits.PrimaryHDU(out, h).writeto(folder / f"frame_{k + 1:05d}.fits", overwrite=True)
    log(f"wrote {len(idx)} frames to {folder} ({out.shape[1]} x {out.shape[0]} px, {cube.cadence_s:.0f} s "
        f"cadence, {format_utc(cube.start_unix[idx[0]], 0)} .. {format_utc(cube.mid_unix[idx[-1]], 0)} UTC)")
    if target is not None:
        ap = _aperture(cube, target, zoom, out.shape)
        if ap is None:
            log(f"{target[2]} is off the frames: no aperture file")
        else:
            p = folder.with_suffix(".apertures.json")
            p.write_text(json.dumps([ap], indent=1))
            log(f"wrote {p.name}: target {target[2]}")
    return folder


def _aperture(cube: Cube, target, zoom: int, shape) -> Optional[dict]:
    """The target's aperture entry (PyStarLight's apertures.json layout), or None off the frames."""
    ra, dec, name = target
    x, y = cube.pixel(ra, dec)
    xo, yo = (x + 0.5) * zoom - 0.5, (y + 0.5) * zoom - 0.5
    h, w = shape
    if not (0 <= xo < w and 0 <= yo < h):
        return None
    box = min(BOX, min(w, h) if min(w, h) % 2 else min(w, h) - 1)
    x0 = int(min(max(round(xo) - box // 2, 0), w - box))
    y0 = int(min(max(round(yo) - box // 2, 0), h - box))
    return {"name": "target", "x0": x0, "y0": y0, "size": box, "color": "red", "thresh": 99999,
            "default_mask_radius": 3.2, "role": "target", "ra": round(ra, 6), "dec": round(dec, 6),
            "star": {"x": xo, "y": yo, "flux": 0.0, "fwhm": 0.0, "saturated": False, "ra": ra, "dec": dec,
                     "name": name, "ids": {}, "vmag": None, "source": "pystarlight tesscut",
                     "sep_arcsec": 0.0, "gmag": None}}


def aperture_curve(cube: Cube, idx: np.ndarray, x: float, y: float, half: int = 1) -> np.ndarray:
    """Sum of the (2 half + 1)^2 TESS pixels around (x, y), e- per s, per cadence (a quick look).

    Args:
        cube (Cube): the series.
        idx (numpy.ndarray): indices of the cadences.
        x (float): column in the cube's pixels (0-based), rounded to a pixel.
        y (float): row in the cube's pixels (0-based), rounded to a pixel.
        half (int): pixels on each side of the centre; cut off at the cube's edge.

    Returns:
        numpy.ndarray: one sum per cadence, background included.
    """
    h, w = cube.flux.shape[1:]
    cx, cy = int(round(x)), int(round(y))
    ys, xs = slice(max(cy - half, 0), min(cy + half + 1, h)), slice(max(cx - half, 0), min(cx + half + 1, w))
    return np.nansum(cube.flux[idx][:, ys, xs], axis=(1, 2))


# ---------------------------------------------------------------- the whole job

@dataclass
class Request:
    """What to fetch: the star (or the asteroid's position at the event), the source and the time span."""
    star: str = ""
    asteroid: str = ""
    event: str = ""                     # UTC
    hours: float = 3.0                  # +- around the event
    source: str = "ffi"
    sector: int = 0                     # 0: the one covering the event, else the last
    size: int = 25
    zoom: int = 3
    out: str = "mast_data"
    keep_flagged: bool = False


@dataclass
class Result:
    folder: Path
    cube: Cube
    idx: np.ndarray
    target: tuple[float, float, str]
    track: list = field(default_factory=list)
    asteroid: str = ""
    closest: Optional[tuple[float, float]] = None
    info: dict = field(default_factory=dict)


def locate(req: Request, log: Log = print) -> tuple[tuple[float, float, str], list, str]:
    """(target (ra, dec, name), asteroid track or [], asteroid name) of a request.

    Args:
        req (Request): the request.
        log (Callable[[str], None]): takes messages.

    Returns:
        tuple[tuple[float, float, str], list, str]: target (degrees), track as from `asteroid_track`, and
            Horizons' name of the asteroid ('' without one).

    Raises:
        ValueError: neither star nor asteroid, an asteroid without an event time, or a time that
            `parse_utc` cannot read.
        LookupError: the star is not in its catalogue.
    """
    t_event = parse_utc(req.event) if req.event else None
    track, aname = [], ""
    if req.asteroid:
        if t_event is None:
            raise ValueError("an asteroid needs the event time (UTC)")
        aname, track = asteroid_track(req.asteroid, t_event - req.hours * 3600, t_event + req.hours * 3600,
                                      log=log)
        log(f"{aname} from TESS (Horizons 500@-95): RA {track[len(track) // 2][1]:.5f} "
            f"Dec {track[len(track) // 2][2]:+.5f} at the event")
    if req.star:
        target = resolve(req.star, t_event, log)
    elif track:
        star = star_on_track(track, log=log)
        if star is None:
            ra, dec = track_at(track, np.array([t_event]))
            target = (float(ra[0]), float(dec[0]), aname)
            log("no Gaia star within a TESS pixel of the track: centred on the asteroid at the event")
        else:
            target = (star["ra"], star["dec"], star["name"])
            mag = f"Tmag {star['tmag']:.2f}" if star.get("tmag") is not None else f"G {star['g']:.2f}"
            log(f"{star['name']} ({mag}{', ' + star['gaia'] if star.get('gaia') else ''}) is "
                f"{star['sep_arcsec']:.1f}\" from the track at "
                f"{format_utc(star['closest_unix'])} UTC (as TESS sees it)")
    else:
        raise ValueError("give a star or an asteroid with the event time")
    log(f"target {target[2]}: RA {target[0]:.6f} Dec {target[1]:+.6f}")
    return target, track, aname


def pick(obs: list[Observation], req: Request, t_event: Optional[float]) -> Observation:
    """The data set of the request: its source and sector, else the one covering the event, else
    the last sector.

    Args:
        obs (list[Observation]): the data sets at the position, by sector.
        req (Request): the request ('tica' takes the 'ffi' sectors).
        t_event (float | None): the event in unix seconds (UTC).

    Returns:
        Observation: the data set.

    Raises:
        LookupError: there is none of that source and sector, or none covers the event.
    """
    src = "ffi" if req.source == "tica" else req.source
    cand = [o for o in obs if o.source == src]
    if req.sector:
        cand = [o for o in cand if o.sector == req.sector]
    if not cand:
        raise LookupError(f"no {SOURCE_TEXT[req.source]}" + (f" in sector {req.sector}" if req.sector else "")
                          + " at this position")
    if t_event is not None and not req.sector and any(math.isfinite(o.start_unix) for o in cand):
        cover = [o for o in cand if o.covers(t_event)]
        if not cover:
            raise LookupError(f"no {SOURCE_TEXT[req.source]} covers {format_utc(t_event, 0)} UTC "
                              f"(sectors: {', '.join(str(o.sector) for o in cand)})")
        return cover[0]
    return cand[-1]


def run(req: Request, progress: Progress = None, log: Log = print,
        obs: Optional[list[Observation]] = None, located=None) -> Result:
    """Fetch, read and write the frame folder of a request (see the module text).

    Args:
        req (Request): what to fetch.
        progress (Callable[[int, int], None] | None): as in `download`.
        log (Callable[[str], None]): takes messages.
        obs (list[Observation] | None): the data sets at the target, when already listed.
        located (tuple | None): the result of `locate`, when already known.

    Returns:
        Result: the folder, the cube, the cadences written and what the .tesscut.json holds.

    Raises:
        ValueError: an incomplete request.
        LookupError: no such star, data set or cadences.
        RuntimeError: MAST reports an error.
        OSError: a download or writing a file failed.
    """
    t_event = parse_utc(req.event) if req.event else None
    target, track, aname = located or locate(req, log)
    if obs is None:
        obs = observations(target[0], target[1], log=log)
    o = pick(obs, req, t_event)
    log(f"using {o.label()}")
    out = Path(req.out).expanduser()
    cubes = out / "cubes"
    if o.source == "ffi":
        path = fetch_cutout(target[0], target[1], o.sector, req.size, cubes,
                            "TICA" if req.source == "tica" else "SPOC", progress, log)
    else:
        path = fetch_tpf(o, cubes, progress, log)
    cube = read_cube(path, req.source)
    t_from = t_to = None
    if t_event is not None and req.hours > 0:
        t_from, t_to = t_event - req.hours * 3600, t_event + req.hours * 3600
    idx = select(cube, t_from, t_to, req.keep_flagged)
    if not len(idx):
        raise LookupError("no good cadences in that time span (--keep-flagged? a data gap?)")
    folder = out / folder_name(target[2] if req.star or not aname else aname, o.sector, req.source)
    write_frames(cube, idx, folder, req.zoom, target[2], target, log)
    res = Result(folder, cube, idx, target, track, aname)
    info = {"target": {"name": target[2], "ra": target[0], "dec": target[1]},
            "source": req.source, "source_text": SOURCE_TEXT[req.source], "sector": o.sector,
            "camera": o.camera or cube.header.get("CAMERA"), "ccd": o.ccd or cube.header.get("CCD"),
            "tic": o.tic, "cube": str(path), "cadence_s": cube.cadence_s, "frames": int(len(idx)),
            "first_start_utc": format_utc(cube.start_unix[idx[0]], 3),
            "last_start_utc": format_utc(cube.start_unix[idx[-1]], 3),
            "pixel_arcsec": PIXEL_ARCSEC, "zoom": req.zoom, "timing": {k: cube.header[k] for k in CUBE_KEYS
                                                                     if k in cube.header},
            "times": "DATE-OBS = start of the cadence, UTC at the spacecraft (TIME - TIMECORR)",
            "request": asdict(req)}
    if track:
        mid = cube.mid_unix[idx]
        ra, dec = track_at(track, mid)
        xy = [cube.pixel(a, d) for a, d in zip(ra, dec)]
        tx, ty = cube.pixel(target[0], target[1])
        res.closest = closest_approach(track, target[0], target[1])
        info["asteroid"] = {
            "name": aname, "observer": "TESS (JPL Horizons 500@-95), astrometric",
            "closest_utc": format_utc(res.closest[0]), "closest_arcsec": round(res.closest[1], 2),
            "closest_px": round(res.closest[1] / PIXEL_ARCSEC, 3),
            "track": [{"frame": k + 1, "utc_mid": format_utc(t), "x": round((x + 0.5) * req.zoom - 0.5, 3),
                       "y": round((y + 0.5) * req.zoom - 0.5, 3), "dx_px": round(x - tx, 4),
                       "dy_px": round(y - ty, 4)} for k, (t, (x, y)) in enumerate(zip(mid, xy))],
            "horizons": [{"utc": format_utc(p[0]), "unix": p[0], "ra": p[1], "dec": p[2], "V": p[3],
                          "delta_au": p[4] if len(p) > 4 else None} for p in track]}
        log(f"{aname}: closest to the target at {format_utc(res.closest[0])} UTC, {res.closest[1]:.1f}\" "
            f"= {res.closest[1] / PIXEL_ARCSEC:.2f} TESS px")
        rate = math.hypot(*np.subtract(xy[-1], xy[0])) / max(mid[-1] - mid[0], 1) * 3600
        log(f"{aname} moves {rate:.2f} TESS px per hour on the frames")
    res.info = info
    p = folder.with_suffix(".tesscut.json")
    p.write_text(json.dumps(info, indent=1, default=str))
    log(f"wrote {p.name}")
    return res


def main(argv=None) -> int:
    """Command line of `pystarlight tesscut` (module doc); the window with --gui or without star and
    asteroid.

    Args:
        argv (list[str] | None): arguments without the program name (None: sys.argv).

    Returns:
        int: exit code, 1 after an error (printed to stderr).

    Raises:
        SystemExit: wrong arguments, or --help.
    """
    ap = argparse.ArgumentParser(prog="pystarlight tesscut", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("star", nargs="?", default="", help="RA Dec (deg or h:m:s d:m:s), TIC n, Gaia DR3 n, "
                    "UCAC4 / TYC, or a name")
    ap.add_argument("--asteroid", default="", help="e.g. '(488) Kreusa': its track seen from TESS")
    ap.add_argument("--event", default="", help="UTC, e.g. 2023-11-30T03:12")
    ap.add_argument("--hours", type=float, default=3.0, help="frames within +- this of the event (0: all)")
    ap.add_argument("--source", choices=SOURCES, default="ffi")
    ap.add_argument("--sector", type=int, default=0, help="default: the one with the event, else the last")
    ap.add_argument("--size", type=int, default=25, help="FFI cut-out size, TESS px")
    ap.add_argument("--zoom", type=int, default=3, help="output pixels per TESS pixel (each axis)")
    ap.add_argument("-o", "--out", default="mast_data", help="output folder")
    ap.add_argument("--keep-flagged", action="store_true", help="keep cadences with a quality flag")
    ap.add_argument("--list", action="store_true", help="only list what TESS has at the position")
    ap.add_argument("--gui", action="store_true", help="the window (pystarlight.tesscut_gui), filled in "
                    "with these values")
    ap.add_argument("--fetch", action="store_true", help="with --gui: fetch at once")
    ap.add_argument("--quit-after", type=float, default=0.0, help=argparse.SUPPRESS)     # tests
    a = ap.parse_args(argv)
    req = Request(a.star, a.asteroid, a.event, a.hours, a.source, a.sector, a.size, a.zoom, a.out,
                  a.keep_flagged)
    if a.gui or not (a.star or a.asteroid):
        from . import tesscut_gui
        return tesscut_gui.main([], req, a.fetch, a.quit_after)
    try:
        if a.list:
            target, _, _ = locate(req)
            obs = observations(target[0], target[1])
            for o in obs:
                print(o.label())
            if not obs:
                print("TESS has nothing at this position")
            return 0
        res = run(req)
    except (LookupError, ValueError, RuntimeError, OSError) as e:
        print(f"pystarlight tesscut: {e}", file=sys.stderr)
        return 1
    print(f"open it: pystarlight analyze {res.folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
