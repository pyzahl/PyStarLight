"""`pystarlight retime`: frame times from a GPS 1PPS LED flash, written into a RAVF copy (as ASTRID's).

Any recording PyStarLight reads (AVI / MOV from a video grabber or webcam, SER, ADV, RAVF, a FITS
folder) whose field a GPS-driven LED lights once a second: the flashes give every frame's UTC exposure
start (timestamps.ppsflash). The result is a RAVF file with those times, the exposure and the station
entries of the original, which every tool (PyStarLight, PyMovie, Tangra's RAVF reader) reads like a
GPS-timed recording, plus `<out>.ppsflash.json` (every flash, the offset model, irregular seconds) and
a figure `<out>.ppsflash.png`.

Times: the recording's own stamps when they are right to well within half a second (they are then
corrected to the flashes), else `--start` (frame 0's exposure start, UTC) and the frame rate.
"""

from __future__ import annotations

import json
import math
import os
import stat
import sys
from pathlib import Path

import numpy as np

from .timestamps import ppsflash as pf

# RAVF entry -> RavfWriter meta key, for carrying the original's station data over
_RAVF_KEYS = {
    'OBSERVER': 'observer', 'OBSERVER-ID': 'observer_id', 'TELESCOPE': 'telescope',
    'INSTRUMENT': 'instrument',
    'INSTRUMENT-VENDOR': 'vendor', 'INSTRUMENT-SERIAL': 'serial', 'INSTRUMENT-SENSOR': 'sensor',
    'INSTRUMENT-GAIN': 'gain_db', 'LATITUDE': 'latitude', 'LONGITUDE': 'longitude', 'ALTITUDE': 'altitude',
    'RA': 'ra', 'DEC': 'dec', 'ROW-TIME-NS': 'row_time_ns', 'ROI-X': 'roi_x', 'ROI-Y': 'roi_y',
    'TARGET-STAR': 'target_star', 'TARGET-RA': 'target_ra', 'TARGET-DEC': 'target_dec',
    'INSTRUMENT-SENSOR-PIXEL-SIZE-X': 'pixel_um', 'RECORDER-HARDWARE': 'hardware',
}


def output_path(movie: str | os.PathLike) -> Path:
    """Default output: `<movie>.retimed.ravf` next to the movie (a FITS folder: next to the folder).

    Args:
        movie (str | PathLike): the recording.

    Returns:
        Path: the RAVF path.
    """
    p = Path(movie)
    return p.parent / f'{p.stem if p.is_file() else p.name}.retimed.ravf'


def report_paths(out: Path) -> tuple[Path, Path]:
    """(`<out>.ppsflash.json`, `<out>.ppsflash.png`) for the RAVF file `<out>.ravf`.

    Args:
        out (Path): the RAVF path.

    Returns:
        tuple[Path, Path]: the JSON report and the figure.
    """
    stem = out.name[:-len(out.suffix)] if out.suffix else out.name
    return out.parent / f'{stem}.ppsflash.json', out.parent / f'{stem}.ppsflash.png'


def _bit_depth(metadata: dict, image: np.ndarray) -> int:
    m = {str(k).upper(): v for k, v in metadata.items()}
    for key in ('IMAGE-BIT-DEPTH', 'BITPIX', 'PIXELDEPTH', 'BITSPIXEL'):
        try:
            v = int(m[key])
        except (KeyError, TypeError, ValueError):
            continue
        if 8 <= v <= 16:
            return v
    return 8 if image.dtype == np.uint8 else 16


def writer_meta(metadata: dict, timing: pf.FlashTiming, source: str, roi=None, shape=None,
                split: bool = False) -> dict:
    """The RavfWriter meta for the retimed copy: the original's station entries + the new timing.

    Args:
        metadata (dict): the original's metadata.
        timing (FlashTiming): the flash result.
        source (str): the original's file name.
        roi (sequence | None): the region the flashes were measured in.
        shape (tuple | None): (height, width) of the frames.
        split (bool): interlaced fields written as frames of their own.

    Returns:
        dict: meta for capture.ravf_writer.RavfWriter.
    """
    from .capture.ravf_writer import STATION_ENTRIES
    from .movie import object_name
    keys = dict(_RAVF_KEYS)
    keys.update({name: key for key, name, _ in STATION_ENTRIES})
    meta: dict = {}
    for k, v in (metadata or {}).items():
        key = keys.get(str(k).upper())
        if key and v not in (None, ''):
            if isinstance(v, float) and not math.isfinite(v):
                continue
            meta[key] = v
    s = timing.summary()
    if roi is not None:
        y_mid = (int(roi[1]) + int(roi[3])) // 2
    else:
        y_mid = (shape[0] // 2) if shape else 0
    meta.update({
        'software': 'PyStarLight retime', 'objname': object_name(metadata, source),
        'exposure_ns': int(round(timing.exposure * 1e9)),
        'timestamp_source': f'GPS 1PPS LED flash ({s["flashes_used"]} flashes, model {s["model"]}; '
                            f'provisional: {timing.mode})',
        'timestamp_reference': 'start',
        'timestamp_row': f'exposure start of {"field " if split else "image "}row '
                         f'{y_mid // 2 if split else y_mid} (flash measured over '
                         + (f'rows {roi[1]}..{int(roi[3]) - 1})' if roi is not None else 'the whole frame)'),
        'timing_accuracy_ns': int(round(1e9 * max(s['residual_rms_s'] or 0, s['edge_error_median_s'] or 0))),
        'comment': f'retimed copy of {source}' + (
            f'; fields as frames (half height, {"top" if timing.fields == "tff" else "bottom"} field first)'
            if split else '; interlaced, woven: times of the first field' if timing.fields else ''),
        'start_ns': int(round(timing.corrected()[np.isfinite(timing.corrected())][0] * 1e9)),
    })
    meta.setdefault('vendor', '')
    return meta


def _fill_times(utc: np.ndarray) -> np.ndarray:
    """Frames without a time (unreadable stamp): interpolated from their neighbours by frame number."""
    ok = np.isfinite(utc)
    if ok.all():
        return utc
    i = np.arange(len(utc))
    return np.interp(i, i[ok], utc[ok])


def write_ravf(reader, timing: pf.FlashTiming, out: Path, roi=None,
               progress=None, woven: bool = False) -> dict:
    """Copy every frame into a RAVF file with the flash-corrected UTC exposure starts.

    Interlaced (timing.fields): each field becomes a frame of its own (half height: rows 0, 2, 4 ... or
    1, 3, 5 ..., first field first) with its own time, unless `woven`: full frames with the first
    field's time.

    Args:
        reader (MovieReader): the open original.
        timing (FlashTiming): from timestamps.ppsflash.analyse_movie on the same reader.
        out (Path): the RAVF file (must not exist).
        roi (sequence | None): the region of the flash measurement (for the header).
        progress (callable | None): (done, total).
        woven (bool): interlaced: keep the frames woven.

    Returns:
        dict: path, frames written, bit depth.
    """
    from .capture.ravf_writer import FIX_NONE, RavfWriter
    utc = _fill_times(timing.corrected())
    first = reader.read(0).image
    depth = _bit_depth(reader.metadata, first)
    h, w = first.shape
    split = bool(timing.fields) and not woven
    meta = writer_meta(reader.metadata, timing, Path(reader.path).name, roi, (h, w), split)
    exp_ns = meta['exposure_ns']
    wr = RavfWriter(str(out), w, (h + 1) // 2 if split else h, depth, meta)
    order = (0, 1) if timing.fields != 'bff' else (1, 0)
    n = 0
    try:
        for i, fr in enumerate(reader.frames()):
            if split:
                for k, row0 in enumerate(order):
                    img = fr.image[row0::2]
                    if img.shape[0] < (h + 1) // 2:          # odd height: the short field padded
                        img = np.vstack([img, img[-1:]])
                    wr.write(img, int(round(utc[2 * i + k] * 1e9)),
                             {'frame_id': n, 'exposure_ns': exp_ns, 'fix': FIX_NONE})
                    n += 1
            else:
                j = 2 * i if timing.fields else i
                wr.write(fr.image, int(round(utc[j] * 1e9)),
                         {'frame_id': n, 'exposure_ns': exp_ns, 'fix': FIX_NONE})
                n += 1
            if progress and i % 500 == 0:
                progress(i, len(reader))
    finally:
        wr.close()
    return {'path': str(out), 'frames': n, 'depth': depth}


def save_json(timing: pf.FlashTiming, path: Path, source: str) -> None:
    """`<out>.ppsflash.json`: the summary and every flash.

    Args:
        timing (FlashTiming): the result.
        path (Path): the JSON file.
        source (str): the original recording.
    """
    def num(v):
        return None if v is None or (isinstance(v, float) and not math.isfinite(v)) else v
    flashes = []
    for f in timing.flashes:
        d, t = pf.format_utc(f.second) if f.second else ('', '')
        flashes.append({'frames': [f.first, f.last], 'utc_second': f'{d} {t[:8]}' if d else '',
                        'offset_s': num(f.offset), 'edge_error_s': num(f.edge_err),
                        'on_time_s': num(f.fall - f.rise), 'level_counts': num(f.amplitude),
                        'used': f.used, 'note': f.note})
    s = {k: num(v) if not isinstance(v, (list, dict, str)) else v for k, v in timing.summary().items()}
    doc = {'source': source, 'summary': s, 'flashes': flashes}
    path.write_text(json.dumps(doc, indent=1))


def plot(timing: pf.FlashTiming, path: Path, title: str = '') -> None:
    """`<out>.ppsflash.png`: frame levels, the flashes folded on the UTC second, the offsets.

    Args:
        timing (FlashTiming): the result.
        path (Path): the image file.
        title (str): figure title.
    """
    import matplotlib
    matplotlib.use('Agg', force=False)
    import matplotlib.pyplot as plt
    utc = timing.corrected()
    t0 = np.nanmin(utc)
    fig, ax = plt.subplots(3, 1, figsize=(10, 9), constrained_layout=True)
    ax[0].plot(utc - t0, timing.levels, '.', ms=2, color='0.3', label='frame level')
    ax[0].plot(utc - t0, timing.baseline, '-', lw=1, color='tab:blue', label='baseline')
    for f in timing.flashes:
        ax[0].axvspan(utc[f.first] - t0, utc[f.last] - t0 + timing.exposure,
                      color='tab:orange' if f.used else 'tab:red', alpha=0.3, lw=0)
    ax[0].set_xlabel(f'UTC - {" ".join(pf.format_utc(t0))[:-3]} (s)')
    ax[0].set_ylabel('counts')
    ax[0].legend(loc='upper right', fontsize=8)
    amp = np.median([f.amplitude for f in timing.used])
    mid = utc + timing.exposure / 2
    ph = mid - np.round(mid - 0.25)                 # -0.25 .. 0.75 s about each second
    sel = (ph > -0.25) & (ph < 0.25 + max(timing.pulse_s, 0.1))
    ax[1].plot(ph[sel] * 1e3, timing.excess[sel] / amp, '.', ms=3, color='tab:blue')
    if timing.pulse_s > 0:                          # expected: the pulse box smeared by the exposure
        T, W = timing.exposure, timing.pulse_s
        x = np.linspace(-0.25, 0.25 + W, 600)
        y = np.clip(np.minimum(x + T / 2, W) - np.maximum(x - T / 2, 0), 0, None) / T
        ax[1].plot(x * 1e3, y, '-', color='tab:orange', lw=1,
                   label=f'{W * 1e3:.0f} ms pulse x {T * 1e3:.1f} ms exposure')
        ax[1].legend(loc='upper right', fontsize=8)
    ax[1].set_xlabel('mid-exposure, ms after the UTC second (corrected times)')
    ax[1].set_ylabel('flash share')
    t = np.array([f.edge for f in timing.flashes])
    o = np.array([f.offset for f in timing.flashes])
    e = np.array([f.edge_err for f in timing.flashes])
    u = np.array([f.used for f in timing.flashes])
    tt = np.linspace(np.nanmin(timing.t_prov), np.nanmax(timing.t_prov), 400)
    tp0 = np.nanmin(timing.t_prov)
    ax[2].plot(tt - tp0, timing.offset_at(tt) * 1e3, '-', color='tab:orange', lw=1,
               label=f'model: {timing.model}')
    if u.any():
        ax[2].errorbar(t[u] - tp0, o[u] * 1e3, e[u] * 1e3, fmt='.', color='tab:blue', ms=4, label='flashes')
    if (~u).any():
        ok = np.isfinite(o) & ~u
        ax[2].plot(t[ok] - tp0, o[ok] * 1e3, 'x', color='tab:red', label='not used')
    for s, _n, _e in timing.gaps:
        ax[2].axvline(s + np.median(o[u]) - tp0, color='0.6', lw=0.8, ls=':')
    ax[2].set_xlabel(f'provisional time ({timing.mode}) - start (s)')
    ax[2].set_ylabel('provisional - UTC (ms)')
    ax[2].legend(loc='best', fontsize=8)
    if title:
        fig.suptitle(title, fontsize=10)
    fig.savefig(path, dpi=110)
    plt.close(fig)


def main(argv=None) -> int:
    """pystarlight retime FILE: 1PPS LED flash timing -> a RAVF copy with UTC frame times.

    Writes <movie>.retimed.ravf, <movie>.ppsflash.json and <movie>.ppsflash.png.

    Args:
        argv (list[str] | None): arguments; None: sys.argv.

    Returns:
        int: exit status.
    """
    import argparse

    from . import config
    from .movie import open_movie
    from .station import movie_format
    cfg = config.load().get('retime', {})
    p = argparse.ArgumentParser(
        prog='pystarlight retime',
        description='Frame times from a GPS 1PPS LED flash in the field (any recording): writes a RAVF '
                    'copy with the UTC exposure start of every frame, a JSON report and a figure.')
    p.add_argument('file', help='recording (AVI / MOV, SER, ADV, RAVF, FITS folder)')
    p.add_argument('-o', '--output', help='RAVF file (default <movie>.retimed.ravf next to it)')
    p.add_argument('--start', help="frame 0's exposure start, UTC: YYYY-MM-DDTHH:MM:SS[.f] (or HH:MM:SS "
                                   "with --date); right to < 0.5 s. Default: the recording's time stamps")
    p.add_argument('--date', help='YYYY-MM-DD for a --start without a date')
    p.add_argument('--fps', type=float, help="frame rate with --start (default: the recording's)")
    p.add_argument('--exposure-ms', type=float, help="exposure (default: the recording's, else measured from "
                                                      "the flashes, else the frame interval)")
    p.add_argument('--pulse-ms', type=float, default=float(cfg.get('pulse_ms', 100.0)),
                   help='LED on time per second (GPS timepulse length; 0: unknown) [%(default)s]')
    p.add_argument('--roi', type=int, nargs=4, metavar=('X0', 'Y0', 'X1', 'Y1'),
                   help='region the LED lights (end exclusive); the times belong to its middle row')
    p.add_argument('--fit', choices=('auto', 'line', 'interp'), default=str(cfg.get('fit', 'auto')),
                   help='offset model: a line (steady clock), linear between flashes, or auto [%(default)s]')
    p.add_argument('--fields', choices=('off', 'auto', 'tff', 'bff'), default='off',
                   help='interlaced TV video: each field its own exposure and time (auto: field order from '
                        'the flashes); the copy gets the fields as frames of half height [%(default)s]')
    p.add_argument('--woven', action='store_true',
                   help='with --fields: keep the full frames (first field time)')
    p.add_argument('--check', action='store_true', help='report and figure only, no RAVF copy')
    p.add_argument('--force', action='store_true', help='replace an existing output file')
    a = p.parse_args(argv)
    src = Path(a.file)
    out = Path(a.output) if a.output else output_path(src)
    if out.suffix.lower() != '.ravf':
        p.error('the output must be a .ravf file')
    if out.exists() and out.resolve() == src.resolve():
        p.error('the output would overwrite the recording')
    if out.exists() and not a.check:
        if not a.force:
            p.error(f'{out} exists (--force replaces it)')
        os.chmod(out, os.stat(out).st_mode | stat.S_IWUSR)
        out.unlink()
    start = None
    if a.start:
        try:
            start = pf.parse_utc(a.start, a.date)
        except ValueError as e:
            p.error(str(e))

    def progress(i, n):
        print(f'\rframe {i} / {n}', end='', flush=True)

    with open_movie(str(src)) as reader:
        try:
            timing = pf.analyse_movie(reader, start, a.fps, (a.exposure_ms or 0) / 1e3 or None,
                                      a.pulse_ms / 1e3, a.roi, a.fit, movie_format(src), progress,
                                      fields=a.fields)
        except ValueError as e:
            print(f'\npystarlight retime: {e}', file=sys.stderr)
            return 1
        print('\r' + ' ' * 40 + '\r' + '\n'.join(timing.lines()))
        js, png = report_paths(out)
        save_json(timing, js, src.name)
        plot(timing, png, f'{src.name}: GPS 1PPS LED flash timing')
        print(f'wrote {js} and {png}')
        if a.check:
            return 0
        res = write_ravf(reader, timing, out, a.roi, progress, woven=a.woven)
    print(f'\r{" " * 40}\rwrote {res["path"]}: {res["frames"]} frames, {res["depth"]}-bit, '
          'UTC exposure starts')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
