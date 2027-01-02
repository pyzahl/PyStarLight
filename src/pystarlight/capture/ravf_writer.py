"""RAVF (Raw Astro Video Format, as written by ASTRID) writer, frame scan and repair.

Spec: https://github.com/ChasinSpin/ravf/blob/main/docs/RawAstroVideoFormat.md; this writes
the same bytes as the `ravf` package's RavfWriter (which PyMovie and PyStarLight read with), but
without needing that package on the Pi.

Layout: header (magic 'RAVF', version, metadata entries: name, type, value), then frames,
each a 101-byte frame header (magic, lengths, start timestamp and exposure in ns since
2010-01-01 UTC, GPS satellites / almanac / fix status, sequence number) followed by the image
data, and at the end an index (frame count, then offset and timestamp of every frame), whose
position the header's OFFSET-INDEX holds.

Crash safety: every frame carries its own magic and timestamp, so the index can always be
rebuilt from the frames (scan_frames). While recording, the header's FRAMES-COUNT is updated
and the file flushed to disk every second; OFFSET-INDEX stays 0 until close(), which marks an
unfinished file. repair() appends the index to such a file (dropping a partial last frame);
PyStarLight's reader also scans unfinished files on its own, without changing them.

Pixels are stored as 16-bit little-endian (IMAGE-FORMAT 16BIT) with their raw values (not
scaled up to 16 bits; the user entry IMAGE-BIT-DEPTH gives the depth), also for 8-bit data:
the ravf reader decodes 16BIT as is, but debayers its UNPACKED_12BIT unconditionally and
rejects 8BIT.
"""
import os
import struct
import time

import numpy as np

from .station_header import digest, protect

HEADER_MAGIC = 0x46564152           # 'RAVF'
VERSION = 1
FRAME_MAGIC = 0xAF8ABD3C2A98CA3F
FRAME_HEAD = struct.Struct("<QIIBQQBBbBI")  # magic, header length, data length, type,
                                            # start, exposure, satellites, almanac status,
                                            # almanac offset, fix status, sequence
FRAME_HEADER_LEN = FRAME_HEAD.size + 60     # padded, as the ravf package writes it
EPOCH_2010_NS = 1262304000 * 10**9          # 2010-01-01T00:00:00Z in Unix ns
SYNC_INTERVAL_S = 1.0

# metadata entry types (RavfMetadataType)
INT8, UINT8, INT16, UINT16, INT32, UINT32, INT64, UINT64, TIMESTAMP, FLOAT32, FLOAT64, UTF8 = \
    range(12)
_PACK = {INT8: "<b", UINT8: "<B", INT16: "<h", UINT16: "<H", INT32: "<i", UINT32: "<I",
         INT64: "<q", UINT64: "<Q", TIMESTAMP: "<Q", FLOAT32: "<f", FLOAT64: "<d"}

COLOR_MONO = 0
COLOR_TYPES = {"BayerRG": 1, "BayerGR": 2, "BayerGB": 3, "BayerBG": 4}  # RGGB GRBG GBRG BGGR
FORMAT_16BIT = 1
LITTLE_ENDIAN = 1
EQUINOX_JNOW = 1
FIX_NONE, FIX_TIME_POSITION = 0, 3          # satellite fix status: 0 none ... 3 time + position


def unix_to_ravf(ns):
    """RAVF time stamp of a Unix time.

    Args:
        ns (int): UTC in ns since 1970.

    Returns:
        int: ns since 2010-01-01 UTC.
    """
    return int(ns) - EPOCH_2010_NS


def ravf_to_unix(ns):
    """Unix time of a RAVF time stamp.

    Args:
        ns (int): ns since 2010-01-01 UTC.

    Returns:
        int: UTC in ns since 1970.
    """
    return int(ns) + EPOCH_2010_NS


# ---------------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------------
def _utf8(text):
    b = str(text).encode("utf-8")
    return struct.pack("<H", len(b)) + b


def _serialize(entries):
    out = [struct.pack("<IHI", HEADER_MAGIC, VERSION, len(entries))]
    for name, typ, value in entries:
        out.append(_utf8(name) + struct.pack("<B", typ))
        out.append(_utf8(value) if typ == UTF8 else struct.pack(_PACK[typ], value))
    return b"".join(out)


def read_header(f):
    """(entries [[name, type, value]], header length) of the file at its start.

    Args:
        f (BinaryIO): the open file.

    Returns:
        tuple[list[list], int]: the entries, and the header's length in bytes.

    Raises:
        ValueError: not a RAVF file.
    """
    f.seek(0)
    magic, _version, n = struct.unpack("<IHI", f.read(10))
    if magic != HEADER_MAGIC:
        raise ValueError("not a RAVF file")

    def utf8():
        size = struct.unpack("<H", f.read(2))[0]
        return f.read(size).decode("utf-8")

    entries = []
    for _ in range(n):
        name = utf8()
        typ = f.read(1)[0]
        if typ == UTF8:
            value = utf8()
        else:
            fmt = _PACK[typ]
            value = struct.unpack(fmt, f.read(struct.calcsize(fmt)))[0]
        entries.append([name, typ, value])
    return entries, f.tell()


def _set(entries, name, value):
    for e in entries:
        if e[0] == name:
            e[2] = value
            return
    raise KeyError(name)


def _get(entries, name, default=None):
    return next((e[2] for e in entries if e[0] == name), default)


def drop_cache(fd):
    """Tell the kernel the file's pages (written and synced) won't be read back: without this
    a recording fills the page cache at the stream's rate, and once free memory is gone (~15 s
    at 200 MB/s on a 32 GB PC) the reclaim stalls the camera's USB transfers: frames lost
    upstream of the recorder (measured with a ZWO ASI178 at full frame). Linux; else a no-op.

    Args:
        fd (int): file descriptor of the open file.
    """
    try:
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    except (AttributeError, OSError):
        pass


def _f32(v):
    return float(v or 0.0)


def _pos(v):
    """Position entry: NaN when there is none (no GPS fix and no site in the config), not 0."""
    return float("nan") if v is None else float(v)


# station, equipment and site (capture/station_header.py), written only when there:
# metadata key -> RAVF entry, type
STATION_ENTRIES = (
    ("observer2", "OBSERVER-2", UTF8),
    ("observers_more", "OBSERVERS-MORE", UTF8),
    ("station", "STATION", UTF8),
    ("telescope_type", "TELESCOPE-TYPE", UTF8),
    ("aperture_mm", "APERTURE-MM", FLOAT64),
    ("focal_length_mm", "FOCAL-LENGTH-MM", FLOAT64),
    ("focal_reducer", "FOCAL-REDUCER", UTF8),
    ("mount", "MOUNT", UTF8),
    ("observing_method", "OBSERVING-METHOD", UTF8),
    ("camera_delay_s", "CAMERA-DELAY-S", FLOAT64),
    ("camera_delay_applied", "CAMERA-DELAY-APPLIED", UTF8),
    ("site_source", "SITE-SOURCE", UTF8),
    ("latitude_text", "LATITUDE-TEXT", UTF8),
    ("longitude_text", "LONGITUDE-TEXT", UTF8),
    ("altitude_text", "ALTITUDE-TEXT", UTF8),
    ("altitude_ref", "ALTITUDE-REF", UTF8),
    ("geoid_separation_m", "GEOID-SEPARATION-M", FLOAT64),
    ("datum", "DATUM", UTF8),
    ("gps_fix", "GPS-FIX", UTF8),
    ("gps_satellites", "GPS-SATELLITES", UINT8),
    ("gps_hdop", "GPS-HDOP", FLOAT64),
    ("gps_position_utc", "GPS-POSITION-UTC", UTF8),
    ("gps_fix_age_s", "GPS-FIX-AGE-S", FLOAT64),
)


def station_entries(meta):
    """The STATION_ENTRIES present in meta, as [name, type, value].

    Args:
        meta (dict): the recording's metadata (keys: first column of STATION_ENTRIES).

    Returns:
        list[list]: the entries.
    """
    out = []
    for key, name, kind in STATION_ENTRIES:
        v = meta.get(key)
        if v is None:
            continue
        if isinstance(v, bool):
            v = "true" if v else "false"
        out.append([name, kind, float(v) if kind == FLOAT64 else int(v) if kind == UINT8 else str(v)])
    return out


def header_entries(width, height, depth, meta):
    """The entries the ravf package requires, in its order, then PyStarLight's own.

    Args:
        width (int): image width in pixels.
        height (int): image height in pixels.
        depth (int): significant bits per pixel.
        meta (dict): the recording's metadata; what is missing is written empty, 0 or NaN (site).

    Returns:
        list[list]: [name, type, value] of each entry, STATION-DIGEST last.
    """
    m = meta.get
    color = COLOR_TYPES.get(str(m("pixel_format", ""))[:7], COLOR_MONO)
    entries = [
        ["OFFSET-FRAMES", UINT64, 0],
        ["OFFSET-INDEX", UINT64, 0],
        ["FRAMES-COUNT", UINT32, 0],
        ["COLOR-TYPE", UINT8, color],
        ["IMAGE-ENDIANESS", UINT8, LITTLE_ENDIAN],
        ["IMAGE-WIDTH", UINT32, width],
        ["IMAGE-HEIGHT", UINT32, height],
        ["IMAGE-ROW-STRIDE", UINT32, width * 2],         # bytes
        ["IMAGE-FORMAT", UINT8, FORMAT_16BIT],
        ["IMAGE-BINNING-X", UINT8, 1],
        ["IMAGE-BINNING-Y", UINT8, 1],
        ["RECORDER-SOFTWARE", UTF8, m("software", "PyStarLight capture")],
        ["RECORDER-SOFTWARE-VERSION", UTF8, m("software_version", "")],
        ["RECORDER-HARDWARE", UTF8, m("hardware", "")],
        ["RECORDER-HARDWARE-VERSION", UTF8, ""],
        ["INSTRUMENT", UTF8, m("instrument", "")],
        ["INSTRUMENT-VENDOR", UTF8, m("vendor", "")],
        ["INSTRUMENT-VERSION", UTF8, ""],
        ["INSTRUMENT-SERIAL", UTF8, m("serial", "")],
        ["INSTRUMENT-FIRMWARE-VERSION", UTF8, ""],
        ["INSTRUMENT-SENSOR", UTF8, m("sensor", "")],
        ["INSTRUMENT-GAIN", FLOAT32, _f32(m("gain_db"))],
        ["INSTRUMENT-GAMMA", FLOAT32, 1.0],
        ["INSTRUMENT-SHUTTER", UINT64, int(m("exposure_ns") or 0)],
        ["INSTRUMENT-OFFSET", UINT32, 0],
        ["TELESCOPE", UTF8, m("telescope", "")],
        ["OBSERVER", UTF8, m("observer", "")],
        ["OBSERVER-ID", UTF8, m("observer_id", "")],
        ["LATITUDE", FLOAT32, _pos(m("latitude"))],
        ["LONGITUDE", FLOAT32, _pos(m("longitude"))],
        ["ALTITUDE", FLOAT32, _pos(m("altitude"))],
        ["OBJNAME", UTF8, m("objname", "")],
        ["RA", FLOAT32, _f32(m("ra"))],
        ["DEC", FLOAT32, _f32(m("dec"))],
        ["EQUINOX", UINT8, EQUINOX_JNOW],
        ["RECORDING-START-UTC", TIMESTAMP, unix_to_ravf(m("start_ns") or time.time_ns())],
        ["COMMENT", UTF8, m("comment", "")],
        ["FRAME-TIMING-ACCURACY", UINT64, int(m("timing_accuracy_ns") or 0)],
        # user entries
        ["IMAGE-BIT-DEPTH", UINT8, depth],
        ["TIMESTAMP-SOURCE", UTF8, m("timestamp_source", "")],
        ["TIMESTAMP-ROW", UTF8, m("timestamp_row") or "exposure start of image row 0"],
        # which instant of the exposure the frame time stamps mark: start / middle / end / unknown
        ["TIMESTAMP-REFERENCE", UTF8, m("timestamp_reference") or "start"],
        ["ROW-TIME-NS", UINT32, int(m("row_time_ns") or 0)],     # rolling shutter, 0: unknown
        ["ROI-X", UINT32, int(m("roi_x") or 0)],
        ["ROI-Y", UINT32, int(m("roi_y") or 0)],
        ["TRIGGER", UTF8, m("trigger", "")],
        ["TRIGGER-DELAY-NS", UINT64, int(m("trigger_delay_ns") or 0)],
        *station_entries(meta),
    ]
    if m("target_star"):                # the occultation star as looked up in the camera (catalogue
        entries.append(["TARGET-STAR", UTF8, str(m("target_star"))])          # name, else as typed)
        if m("target_ra") is not None and m("target_dec") is not None:     # deg, ICRS at the date
            entries += [["TARGET-RA", FLOAT64, float(m("target_ra"))],
                        ["TARGET-DEC", FLOAT64, float(m("target_dec"))]]
    if m("pixel_um"):                   # ASTRID's names for the pixel pitch (um), as stored (32 bit),
        um = struct.unpack("<f", struct.pack("<f", float(m("pixel_um"))))[0]   # so the digest matches
        entries += [["INSTRUMENT-SENSOR-PIXEL-SIZE-X", FLOAT32, um],
                    ["INSTRUMENT-SENSOR-PIXEL-SIZE-Y", FLOAT32, um]]
    # light protection: a digest of the station, timing and identity entries (station_header)
    entries.append(["STATION-DIGEST", UTF8, digest({n: v for n, _, v in entries})])
    return entries


# ---------------------------------------------------------------------------
# Writer
# ---------------------------------------------------------------------------
class RavfWriter:
    extension = ".ravf"

    def __init__(self, path, width, height, depth, meta=None):
        """Create the file and write its header.

        Args:
            path (str): the file; an existing one is overwritten.
            width (int): image width in pixels.
            height (int): image height in pixels.
            depth (int): significant bits per pixel.
            meta (dict | None): metadata for the header (header_entries()).

        Raises:
            OSError: the file can't be written.
        """
        self.path = path
        self.width, self.height, self.depth = width, height, depth
        self.entries = header_entries(width, height, depth, meta or {})
        _set(self.entries, "OFFSET-FRAMES", len(_serialize(self.entries)))
        self.index = []                     # (offset, start timestamp) per frame
        self.first_seq = None
        self.f = open(path, "wb")
        self.f.write(_serialize(self.entries))
        self.last_sync = time.monotonic()

    def _write_header(self):
        _set(self.entries, "FRAMES-COUNT", len(self.index))
        pos = self.f.tell()
        self.f.seek(0)
        self.f.write(_serialize(self.entries))
        self.f.seek(pos)

    def write(self, image, exposure_ns, info=None):
        """image: 2-D array; exposure_ns: UTC exposure start (Unix ns); info: frame_id,
        exposure_ns (duration), satellites, fix (0 none .. 3 time + position), almanac
        (0 leap seconds certain, 1 uncertain), almanac_offset (s).

        Args:
            image (np.ndarray): the frame, (height, width), written as 16 bit.
            exposure_ns (int): exposure start, UTC in ns since 1970.
            info (dict | None): per-frame values, see above (durations in ns).

        Raises:
            OSError: the disk is full or gone.
        """
        info = info or {}
        data = np.ascontiguousarray(image, dtype="<u2").tobytes()
        start = unix_to_ravf(exposure_ns)
        fid = info.get("frame_id")
        if self.first_seq is None:
            self.first_seq = fid or 0
        # missing numbers mark dropped frames (by the camera link or the recorder queue)
        seq = (fid - self.first_seq) if fid is not None else len(self.index)
        offset = self.f.tell()
        self.f.write(FRAME_HEAD.pack(
            FRAME_MAGIC, FRAME_HEADER_LEN, len(data), 0, start,
            int(info.get("exposure_ns", 0)), min(255, int(info.get("satellites", 0))),
            int(info.get("almanac", 1)), int(info.get("almanac_offset", 0)),
            int(info.get("fix", FIX_NONE)), seq & 0xFFFFFFFF)
            + bytes(FRAME_HEADER_LEN - FRAME_HEAD.size))
        self.f.write(data)
        self.index.append((offset, start))
        if time.monotonic() - self.last_sync > SYNC_INTERVAL_S:
            self.sync()

    def sync(self):
        """Frame count into the header, everything onto the disk."""
        self._write_header()
        self.f.flush()
        os.fsync(self.f.fileno())
        drop_cache(self.f.fileno())
        self.last_sync = time.monotonic()

    def close(self):
        """Write the index, close the file and make it read-only; no effect when closed."""
        if self.f is None:
            return
        _finish(self.f, self.entries, self.index)
        self.f.close()
        self.f = None
        protect(self.path)                  # finished: read-only from here on


def _finish(f, entries, index):
    """Append the index at the current position and point the header at it."""
    f.seek(0, 2)
    _set(entries, "OFFSET-INDEX", f.tell())
    _set(entries, "FRAMES-COUNT", len(index))
    f.write(struct.pack("<I", len(index))
            + b"".join(struct.pack("<QQ", o, t) for o, t in index))
    f.seek(0)
    f.write(_serialize(entries))


# ---------------------------------------------------------------------------
# Unfinished files
# ---------------------------------------------------------------------------
def scan_frames(f, offset_frames=None):
    """[(offset, start timestamp)] of the complete frames in an open RAVF file, read from the
    frames themselves (stops at the first partial or damaged frame).

    Args:
        f (BinaryIO): the open file.
        offset_frames (int | None): byte offset of the first frame; None: from the header.

    Returns:
        list[tuple[int, int]]: byte offset and start time stamp (ns since 2010-01-01 UTC) of each frame.
    """
    if offset_frames is None:
        offset_frames = _get(read_header(f)[0], "OFFSET-FRAMES")
    size = os.fstat(f.fileno()).st_size
    frames, off = [], offset_frames
    while off + FRAME_HEAD.size <= size:
        f.seek(off)
        magic, hlen, dlen, _t, start, *_ = FRAME_HEAD.unpack(f.read(FRAME_HEAD.size))
        end = off + hlen + dlen
        if magic != FRAME_MAGIC or hlen < FRAME_HEAD.size or end > size:
            break
        frames.append((off, start))
        off = end
    return frames


def is_finished(f):
    """True if the header points at an index that ends the file and matches its count.

    Args:
        f (BinaryIO): the open file.

    Returns:
        bool: True for a complete recording.

    Raises:
        ValueError: not a RAVF file.
    """
    entries, _ = read_header(f)
    off = _get(entries, "OFFSET-INDEX") or 0
    size = os.fstat(f.fileno()).st_size
    if not off or off + 4 > size:
        return False
    f.seek(off)
    n = struct.unpack("<I", f.read(4))[0]
    return off + 4 + 16 * n == size


def repair(path):
    """Finish an interrupted RAVF recording in place: drop a partial last frame, append the
    index rebuilt from the frames, update the header. Returns a message.

    Args:
        path (str): the file.

    Returns:
        str: what was done, with the number of frames.

    Raises:
        ValueError: not a RAVF file.
        OSError: the file can't be read or written.
    """
    with open(path, "rb") as f:             # a complete (read-only) file is left alone
        if is_finished(f):
            n = _get(read_header(f)[0], "FRAMES-COUNT")
            return f"{path}: complete, {n} frames"
    with open(path, "r+b") as f:
        entries, _ = read_header(f)
        frames = scan_frames(f, _get(entries, "OFFSET-FRAMES"))
        if frames:
            f.seek(frames[-1][0])
            _magic, hlen, dlen, *_ = FRAME_HEAD.unpack(f.read(FRAME_HEAD.size))
            end = frames[-1][0] + hlen + dlen
        else:
            end = _get(entries, "OFFSET-FRAMES")
        f.truncate(end)
        _finish(f, entries, frames)
    protect(path)
    return f"{path}: repaired, {len(frames)} frames"
