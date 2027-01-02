"""TESS pixel response function (PRF) from the SPOC models at MAST, for fitting stars and asteroids.

    prf = TessPrf.for_cube(cube)                # camera, CCD, cut-out position from the cube
    img = prf.stamps(xc, yc, x0, y0, n)         # (m, n, n) unit-flux images, sub-pixel positions

The models (archive.stsci.edu/missions/tess/models/prf_fitsfiles/, README there): per camera / CCD
a 5 x 5 grid of super-sampled PRF images (9 x 9 samples per TESS pixel, 13 x 13 pixels; the PRF
already includes the pixel's own response: its value at an offset is the share of a star's light in
a pixel centred there). Valid from sector 4 (start_s0004; sectors 1-3: start_s0001). The image at a
CCD position is the bilinear mix of the four nearest grid points (1-5 % accurate, MAST's README);
PRF coordinates are offset from the FFI / TPF columns by 44 (collateral columns). Files are cached
in ~/.cache/pystarlight/tess_prf (about 110 kB each).
"""

from __future__ import annotations

import re
import urllib.request
from pathlib import Path

import numpy as np

BASE = "https://archive.stsci.edu/missions/tess/models/prf_fitsfiles"
CACHE = Path.home() / ".cache" / "pystarlight" / "tess_prf"
OVERSAMPLE = 9
HALF = 6.5                 # PRF image half width, TESS px
COLLATERAL_COLS = 44


def _listing(url: str) -> list[str]:
    with urllib.request.urlopen(url, timeout=60) as r:
        return re.findall(r'href="([^"]+\.fits)"', r.read().decode())


def _fetch(folder: str, name: str) -> Path:
    dest = CACHE / folder / name
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(f"{BASE}/{folder}/{name}", timeout=120) as r:
            data = r.read()
        part = dest.with_suffix(".part")
        part.write_bytes(data)
        part.replace(dest)
    return dest


class TessPrf:
    """The PRF at one CCD position (camera, ccd, FFI column / row), as a smooth function."""

    def __init__(self, camera: int, ccd: int, column: float, row: float, sector: int = 72):
        """Load the four nearest grid images (from the cache, else MAST) and mix them for the position.

        Args:
            camera (int): TESS camera, 1-4.
            ccd (int): CCD of the camera, 1-4.
            column (float): FFI column in pixels (the 44 collateral columns counted).
            row (float): FFI row in pixels.
            sector (int): TESS sector: the models for sectors 1-3 or from 4.

        Raises:
            OSError: a model is not cached and MAST cannot be reached.
        """
        from astropy.io import fits
        from scipy.interpolate import RectBivariateSpline
        folder = f"{'start_s0001' if sector < 4 else 'start_s0004'}/cam{camera}_ccd{ccd}"
        cached = sorted((CACHE / folder).glob("*.fits")) if (CACHE / folder).exists() else []
        names = [p.name for p in cached]
        if len(names) < 25:
            names = _listing(f"{BASE}/{folder}/")
        grid = {}
        for nm in names:
            m = re.search(r"row(\d+)-col(\d+)", nm)
            if m:
                grid[(int(m.group(1)), int(m.group(2)))] = nm
        rows = sorted({r for r, _ in grid})
        cols = sorted({c for _, c in grid})
        pc, pr = column - COLLATERAL_COLS, row                     # PRF coordinates
        r0, r1 = _bracket(rows, pr)
        c0, c1 = _bracket(cols, pc)
        wr = 0.0 if r1 == r0 else (min(max(pr, r0), r1) - r0) / (r1 - r0)
        wc = 0.0 if c1 == c0 else (min(max(pc, c0), c1) - c0) / (c1 - c0)
        img = 0.0
        for (rr, cc), wgt in (((r0, c0), (1 - wr) * (1 - wc)), ((r0, c1), (1 - wr) * wc),
                              ((r1, c0), wr * (1 - wc)), ((r1, c1), wr * wc)):
            if wgt > 0:
                img = img + wgt * fits.getdata(_fetch(folder, grid[(rr, cc)])).astype(float)
        n = img.shape[0]
        ax = (np.arange(n) - (n - 1) / 2) / OVERSAMPLE                # TESS px from the centre
        self.spline = RectBivariateSpline(ax, ax, img, kx=3, ky=3)
        k = np.arange(-6, 7)
        yy, xx = np.meshgrid(k, k, indexing="ij")
        self.norm = float(self.spline.ev(yy.ravel(), xx.ravel()).sum())
        self.where = {"camera": camera, "ccd": ccd, "column": column, "row": row, "folder": folder,
                      "grid": [[r0, c0], [r1, c1]], "weights": [wr, wc]}

    @classmethod
    def for_cube(cls, cube, x: float = None, y: float = None) -> "TessPrf":
        """The PRF at pixel (x, y) of a TESScut / TPF cube (default: its centre).

        Args:
            cube (tesscut.Cube): the series; its header gives camera, CCD and sector, `physical` the CCD
                position.
            x (float | None): column in the cube's pixels, 0-based.
            y (float | None): row in the cube's pixels, 0-based.

        Returns:
            TessPrf: the PRF there.

        Raises:
            OSError: a model is not cached and MAST cannot be reached.
        """
        h = cube.header
        ph = getattr(cube, "physical", None) or {}
        col0, row0 = ph.get("column", 0), ph.get("row", 0)
        ny, nx = cube.flux.shape[1:]
        x = (nx - 1) / 2 if x is None else x
        y = (ny - 1) / 2 if y is None else y
        return cls(int(h.get("CAMERA") or 1), int(h.get("CCD") or 1), col0 + x, row0 + y,
                   int(h.get("SECTOR") or 72))

    def stamps(self, xc, yc, x0: int, y0: int, n: int) -> np.ndarray:
        """(m, n, n) unit-flux images of point sources at (xc, yc) (0-based pixel centres) on the
        stamp whose first pixel is (x0, y0).

        Args:
            xc (float | array): the m sources' columns in pixels.
            yc (float | array): the m sources' rows in pixels.
            x0 (int): column of the stamp's first pixel.
            y0 (int): row of the stamp's first pixel.
            n (int): edge length of the stamp in pixels.

        Returns:
            numpy.ndarray: (m, n, n) shares of each source's light; 0 beyond 6.5 px from it.
        """
        xc, yc = np.atleast_1d(xc).astype(float), np.atleast_1d(yc).astype(float)
        dx = (x0 + np.arange(n))[None, None, :] - xc[:, None, None]
        dy = (y0 + np.arange(n))[None, :, None] - yc[:, None, None]
        dx, dy = np.broadcast_arrays(dx, dy)
        v = self.spline.ev(dy.ravel(), dx.ravel()).reshape(dx.shape)
        v[(np.abs(dx) > HALF) | (np.abs(dy) > HALF)] = 0.0
        return np.clip(v, 0, None) / self.norm


def _bracket(values: list[int], x: float) -> tuple[int, int]:
    lo = max([v for v in values if v <= x], default=values[0])
    hi = min([v for v in values if v >= x], default=values[-1])
    return lo, hi
