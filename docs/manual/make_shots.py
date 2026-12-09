"""The analysis chapter's screenshots and result figures, made headless from a recording (Fringilla).

    uv run python docs/manual/make_shots.py [RECORDING] [--out docs/manual/figures] [--keep]

RECORDING defaults to the Fringilla recording in CZ-Data. Nothing is written next to it: every scene works
in its own scratch folder holding a symlink to the movie and copies of its plate solution and star names
(.wcs.fit / .wcs.json / .stars.json; the apertures are placed here). The windows are saved at the size of
the earlier shots (1400 x 860), the result figures as the run writes them, all as JPEG into --out.
JPL Horizons is asked for the diffraction fit (network). The private config is not read
(PYSTARLIGHT_CONFIG=none): no personal data in the shots.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault('MPLBACKEND', 'Agg')
os.environ['PYSTARLIGHT_CONFIG'] = 'none'

ROOT = Path(__file__).resolve().parents[2]
if not os.environ.get('PYSYZYGOS_CATALOG'):      # PySyzygos' Gaia catalogue: G magnitudes, as in the field
    _cats = sorted(c for d in ('PySyzygos', 'PyOccult') for c in (ROOT.parent / d).glob('gaia*')
                   if (c / 'catalog.json').exists())
    if _cats:
        os.environ['PYSYZYGOS_CATALOG'] = str(_cats[-1])
FRINGILLA = ROOT / 'CZ-Data' / '20250116_(709) Fringilla' / '20250116_175434_816x620_G24dB_0075ms.adv'
SIDECARS = ('.wcs.fit', '.wcs.json', '.stars.json')
WINDOW_DPI = 1400 / 12.0            # the viewer's figure is 12 x 7.5 in: 1400 x 875 px
EVENT_FRAME = 400                   # inside the Fringilla event (both stars hidden)


def scratch(movie: Path, base: Path, name: str) -> Path:
    """A folder with a symlink to the movie and copies of its plate solution: the viewer writes there."""
    d = base / name
    d.mkdir(parents=True, exist_ok=True)
    link = d / movie.name
    if not link.exists():
        link.symlink_to(movie)
    for ext in SIDECARS:
        src = movie.with_name(movie.stem + ext)
        if src.exists():
            shutil.copy2(src, d / src.name)
    return link


def settle(v):
    """Wait for the plate solution, the identification and the other background jobs (Agg: no timers)."""
    for job, poll in (('_solve_job', v._poll_solve), ('_ident_job', v._poll_identify)):
        while getattr(v, job, None) is not None and getattr(v, job).is_alive():
            time.sleep(0.2)
        if getattr(v, job, None) is not None:
            poll()
    v.finish_jobs()


def save_window(v, out: Path, name: str):
    from PIL import Image
    png = out / f'{name}.png'
    v.update_frame_mags()                   # labels after the background identification (names, m=)
    v.draw_apertures()
    v.update_zooms()
    v.fig.savefig(png, dpi=WINDOW_DPI)
    Image.open(png).convert('RGB').save(out / f'{name}.jpg', quality=88)
    png.unlink()
    print('wrote', out / f'{name}.jpg')


def save_result(movie_link: Path, suffix: str, out: Path, name: str, width: int = 1400):
    """A result figure the run wrote, scaled to `width` px (the manual's size)."""
    from PIL import Image
    src = movie_link.with_name(movie_link.stem + suffix + '.png')
    if not src.exists():
        print('missing', src.name)
        return
    im = Image.open(src).convert('RGB')
    if im.width > width:
        im = im.resize((width, round(im.height * width / im.width)), Image.LANCZOS)
    im.save(out / f'{name}.jpg', quality=88)
    print('wrote', out / f'{name}.jpg')


def click(v, x, y, button=1):
    from types import SimpleNamespace
    v.on_click(SimpleNamespace(inaxes=v.ax, xdata=float(x), ydata=float(y), button=button))


def key(v, k, x=None, y=None):
    from types import SimpleNamespace
    v.on_key(SimpleNamespace(key=k, inaxes=v.ax, xdata=x, ydata=y))


def run_and_wait(v):
    v.run()
    while v._job is not None and v._job.is_alive():
        v._live_shown = 0.0
        v.poll()
        time.sleep(0.2)
    if v._job is not None:
        v.poll()
    v.finish_jobs()                         # diffraction fit, prediction, exports


def reference_positions(movie: Path, names=('ref1', 'ref3', 'ref4')) -> list:
    """Centres of the recording's own reference apertures (read only), for the walk-through's clicks."""
    p = movie.with_name(movie.stem + '.apertures.json')
    if not p.exists():
        return []
    data = json.loads(p.read_text())
    aps = {a['name']: a for a in (data if isinstance(data, list) else data.get('apertures', []))}
    out = []
    for n in names:
        a = aps.get(n)
        if a:
            out.append((a['x0'] + a['size'] / 2 - 0.5, a['y0'] + a['size'] / 2 - 0.5))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('recording', nargs='?', default=str(FRINGILLA))
    ap.add_argument('--out', default=str(ROOT / 'docs' / 'manual' / 'figures'))
    ap.add_argument('--keep', action='store_true', help='keep the scratch folders (their path is printed)')
    a = ap.parse_args(argv)
    movie, out = Path(a.recording).resolve(), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    base = Path(tempfile.mkdtemp(prefix='psl_shots_'))
    refs = reference_positions(movie)
    sys.path.insert(0, str(ROOT / 'src'))
    from pystarlight.viewer import Viewer
    from pystarlight.wcs import solve
    solve.local_solver_available = lambda: False      # the copied solution is used, never a new solve

    # 1. opened: plate solution, names, the target marked T
    v = Viewer(str(scratch(movie, base, 'open')))
    settle(v)
    save_window(v, out, 'psl_open')

    # 2. full auto: Auto ap
    v = Viewer(str(scratch(movie, base, 'auto')))
    settle(v)
    v.auto_from_field()
    settle(v)
    key(v, 'i')                                       # identify the aperture stars: names, G, m=
    settle(v)
    save_window(v, out, 'psl_auto')

    # 3. by hand: Stack -> frame -1, target aperture, references, box size and centring, diffr on, Run
    link = scratch(movie, base, 'manual')
    v = Viewer(str(link))
    settle(v)
    v.make_view_stack(wait=True)
    save_window(v, out, 'psl_manual_stack')
    tx, ty = v.marker_xy() or (446.8, 309.0)
    click(v, tx, ty)                                  # the first aperture: the target
    key(v, 'u', tx, ty)
    key(v, '1', tx, ty)
    settle(v)
    save_window(v, out, 'psl_manual_target')
    for x, y in refs:                                 # the next ones: references
        click(v, x, y)
    for _ in range(5):                                # 51 -> 41 px boxes: box - five times
        v.adjust_aperture_size(-2)
    v.center_all_apertures()
    if refs:
        key(v, '2', *refs[0])
    settle(v)
    save_window(v, out, 'psl_manual_refs')
    while v.diffraction_mode() != 'on':
        v.cycle_diffraction()
    v.go(0)
    run_and_wait(v)
    v.go(EVENT_FRAME)
    save_window(v, out, 'psl_result')
    results = (('-summary-mag', 'psl_summary_mag', 1400), ('-summary', 'psl_summary', 1400),
               ('-mag-hist', 'psl_mag_hist', 1400), ('-diffraction', 'psl_diffraction', 1600))
    for suffix, name, width in results:
        save_result(link, suffix, out, name, width)
    if a.keep:
        print('scratch kept:', base)
    else:
        shutil.rmtree(base, ignore_errors=True)


if __name__ == '__main__':
    main()
