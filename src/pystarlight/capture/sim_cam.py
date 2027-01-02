"""Simulated camera: star fields rendered from the local Gaia catalogue, for testing the Mount
panel's plate-solve loop (Solve & sync, Center, goto) indoors, without sky. Same Aravis-like API
as the other backends (see cameras.py); free run, frames stamped with the computer's clock.

Listed as several cameras ("sim:<field>"), opened only when asked for (--camera sim:M13 etc.;
never picked as the default camera, so a recording can not be simulated by accident).

The field shown is where the Mount panel's mount reports it points (J2000) plus a pointing error,
the difference between the mount's coordinates and the sky:
  sim:<name>    shows that object (FIELDS below) and stays there, whatever the mount reports,
                until the first sync: before it the mount's coordinates mean nothing (and jump
                when the app sets the time and site on connect)
  sim:mount     follows the mount from the start, with the error of [sim_camera]
                error_ra_arcmin / error_dec_arcmin
A sync (Mount.sync, through mount.SYNC_HOOKS) changes the mount's coordinates, not where it
points: the sky stays put and the error becomes "where it shows - what was synced to", zero for a
Solve & sync. From then on jogs, gotos and Center move the field as they would on the sky; with
tracking off the reported RA runs and the field drifts. Not connected: the field stays.
The image follows the mount's *reported* position: it tests the commands, the sky model and the
loop, not the mechanics (backlash, slip).

Rendering: Gaia DR3 stars to [sim_camera] mag_limit (proper motion to today), gnomonic
projection, north up and east left turned by rotation_deg, Gaussian stars (fwhm_px), sky
background, shot and read noise, 12 bits left-aligned in Mono16 (or Mono8). Optics: the
sensor and pixel size of [sim_camera], focal length from it or the station's [observer]
optics, as the plate-scale hint of the stack uses. Recordings say SIMULATED in their comment.
"""
import collections
import math
import threading
import time

import numpy as np

SUCCESS = "success"
FULL = 4095                                  # 12-bit ADC, stored left-aligned in 16 bits

# fixed fields: name -> (RA, Dec) J2000 degrees
FIELDS = {
    "Vega": (279.2347, 38.7837),
    "Albireo": (292.6803, 27.9597),
    "M13": (250.4235, 36.4613),
    "M57": (283.3963, 33.0292),
    "Pleiades": (56.8711, 24.1052),
    "Polaris": (37.9529, 89.2641),
}
DEFAULT_FIELD = "Vega"                       # sim:mount without a mount

DEFAULTS = {"sensor": [1456, 1088], "pixel_um": 3.45, "focal_mm": 0.0,
            "error_ra_arcmin": 30.0, "error_dec_arcmin": -20.0, "rotation_deg": 0.0,
            "mag_limit": 14.0, "fwhm_px": 2.5, "zero_point": 19.0, "sky_adu_s": 150.0,
            "read_noise_adu": 3.0, "max_fps": 10.0}

_pointing = None                             # (ra, dec) J2000 deg from the Mount panel, or None
_pointing_lock = threading.Lock()
_camera = None                               # the open simulated camera (for note_sync)
_after_sync = None                           # (pre-sync coordinates, monotonic deadline)
SYNC_LAG_S = 3.0                             # INDI reports the old coordinates for up to ~1 s


def set_pointing(ra, dec):
    """Where the mount reports it points (J2000 deg); None: no mount. The Mount panel calls this.
    Right after a sync INDI still reports the old coordinates for a poll or two: those are
    ignored (else the image would jump by the sync's correction and back).

    Args:
        ra (float | None): right ascension, J2000, degrees.
        dec (float | None): declination, J2000, degrees.
    """
    global _pointing, _after_sync
    with _pointing_lock:
        if ra is None or dec is None:
            _pointing = None
            return
        p = (float(ra), float(dec))
        if _after_sync is not None:
            old, until = _after_sync
            if time.monotonic() > until:
                _after_sync = None
            elif _pointing is not None and _sep_deg(p, old) < _sep_deg(p, _pointing):
                return                       # still the pre-sync coordinates
        _pointing = p


def _synced_pointing(ra, dec):
    """The sync's own update: the coordinates jump to (ra, dec); stale ones are ignored a while."""
    global _pointing, _after_sync
    with _pointing_lock:
        if _pointing is not None:
            _after_sync = (_pointing, time.monotonic() + SYNC_LAG_S)
        _pointing = (float(ra), float(dec))


def pointing():
    """Where the mount reports it points, as last told by set_pointing() or a sync.

    Returns:
        tuple[float, float] | None: (RA, Dec) J2000 in degrees; None: no mount.
    """
    with _pointing_lock:
        return _pointing


def note_sync(ra, dec):
    """mount.SYNC_HOOKS: the mount is about to be told it points at (ra, dec) J2000.

    Args:
        ra (float): right ascension synced to, J2000, degrees.
        dec (float): declination synced to, J2000, degrees.
    """
    if _camera is not None:
        _camera.synced(float(ra), float(dec))


def settings():
    """[sim_camera] of the config over DEFAULTS.

    Returns:
        dict: every key of DEFAULTS, with the config's values where it has them.
    """
    out = dict(DEFAULTS)
    try:
        from . import localconfig
        out.update(localconfig.section("sim_camera") or {})
    except Exception:
        pass
    return out


def find_cameras():
    """The simulated cameras: sim:mount and one per entry of FIELDS.

    Returns:
        list[dict]: id, vendor, model, serial (empty), backend 'sim' and field of each.
    """
    cams = [{"id": "sim:mount", "vendor": "PyStarLight", "model": "Simulator (follows mount)",
             "serial": "", "backend": "sim", "field": "mount"}]
    cams += [{"id": f"sim:{name}", "vendor": "PyStarLight", "model": f"Simulator {name}",
              "serial": "", "backend": "sim", "field": name} for name in FIELDS]
    return cams


# ---------------------------------------------------------------------------
# The sky
# ---------------------------------------------------------------------------
class Sky:
    """Gaia stars around a centre (re-read when the centre moves), projected into pixels."""

    def __init__(self, mag_limit, radius_deg):
        """Open the local Gaia catalogue.

        Args:
            mag_limit (float): faintest G magnitude to show.
            radius_deg (float): radius of the cone read around a centre, degrees.

        Raises:
            RuntimeError: no local Gaia catalogue.
        """
        from ..wcs import localcat
        self.cat = localcat.local_catalog()
        if self.cat is None:
            raise RuntimeError("simulated camera: no local Gaia catalogue: " + localcat.explain_missing())
        self.mag_limit, self.radius = float(mag_limit), float(radius_deg)
        self.centre = None
        self.ra = self.dec = self.g = np.zeros(0)

    def stars(self, ra, dec):
        """The stars around a centre; read again once it is more than a third of the radius off the
        last.

        Args:
            ra (float): right ascension of the centre, J2000, degrees.
            dec (float): declination of the centre, J2000, degrees.

        Returns:
            tuple[np.ndarray, np.ndarray, np.ndarray]: (RA, Dec, G) of the stars, degrees and
                magnitudes.
        """
        if self.centre is None or _sep_deg(self.centre, (ra, dec)) > self.radius / 3:
            rows = [s for s in self.cat.cone(ra, dec, self.radius * 3600.0)
                    if s["g"] is not None and s["g"] <= self.mag_limit]
            self.ra = np.array([s["ra"] for s in rows])
            self.dec = np.array([s["dec"] for s in rows])
            self.g = np.array([s["g"] for s in rows])
            self.centre = (ra, dec)
        return self.ra, self.dec, self.g


def _sep_deg(a, b):
    ra1, d1, ra2, d2 = map(math.radians, (*a, *b))
    c = math.sin(d1) * math.sin(d2) + math.cos(d1) * math.cos(d2) * math.cos(ra1 - ra2)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def project(ra, dec, ra0, dec0):
    """Gnomonic (TAN) standard coordinates xi (east), eta (north) in degrees.

    Args:
        ra (np.ndarray): right ascensions, degrees.
        dec (np.ndarray): declinations, degrees.
        ra0 (float): right ascension of the tangent point, degrees.
        dec0 (float): declination of the tangent point, degrees.

    Returns:
        tuple[np.ndarray, np.ndarray, np.ndarray]: (xi, eta, front); front is False for stars on the far
            side of the sky, whose coordinates are meaningless.
    """
    a, d = np.radians(ra - ra0), np.radians(dec)
    d0 = math.radians(dec0)
    cosc = math.sin(d0) * np.sin(d) + math.cos(d0) * np.cos(d) * np.cos(a)
    xi = np.cos(d) * np.sin(a) / cosc
    eta = (math.cos(d0) * np.sin(d) - math.sin(d0) * np.cos(d) * np.cos(a)) / cosc
    return np.degrees(xi), np.degrees(eta), cosc > 0


def render(xy, flux, w, h, fwhm, sky, read_noise, rng):
    """Image (float ADU) of Gaussian stars at pixel positions xy with total fluxes, plus sky and noise.

    Args:
        xy (np.ndarray): star positions (n, 2) in pixels, (0, 0) the outer corner of the first pixel.
        flux (np.ndarray): total flux of each star, ADU.
        w (int): image width in pixels.
        h (int): image height in pixels.
        fwhm (float): full width at half maximum of the stars, pixels.
        sky (float): sky background, ADU per pixel.
        read_noise (float): read noise, ADU rms.
        rng (np.random.Generator): source of the noise (shot noise as for 1 electron per ADU).

    Returns:
        np.ndarray: float32 image (h, w), not clipped.
    """
    img = np.full((h, w), sky, np.float32)
    if len(flux):
        sigma = fwhm / 2.3548
        r = int(math.ceil(3 * sigma))
        off = np.arange(-r, r + 1)
        x, y = xy[:, 0], xy[:, 1]
        ix = np.floor(x).astype(int)[:, None, None] + off[None, None, :]
        iy = np.floor(y).astype(int)[:, None, None] + off[None, :, None]
        ix, iy = np.broadcast_arrays(ix, iy)
        val = (flux / (2 * math.pi * sigma ** 2))[:, None, None] * np.exp(
            -((ix + 0.5 - x[:, None, None]) ** 2 + (iy + 0.5 - y[:, None, None]) ** 2) / (2 * sigma ** 2))
        inside = (ix >= 0) & (ix < w) & (iy >= 0) & (iy < h)
        np.add.at(img, (iy[inside], ix[inside]), val[inside].astype(np.float32))
    noise = rng.standard_normal((h, w), dtype=np.float32)
    img += noise * np.sqrt(np.maximum(img, 0.0) + read_noise ** 2)
    return img


# ---------------------------------------------------------------------------
# Stream and buffers (as asi_cam: a producer thread fills a ring, the grabber takes from it)
# ---------------------------------------------------------------------------
class Buffer:
    def __init__(self, stream, index, frame_id, timestamp_ns):
        """Describe a filled buffer.

        Args:
            stream (Stream): the stream it belongs to.
            index (int): its index in the stream's ring.
            frame_id (int): frame number.
            timestamp_ns (int): when the frame was rendered, UTC in ns (computer clock).
        """
        self.stream, self.index = stream, index
        self.frame_id, self.timestamp_ns = frame_id, timestamp_ns

    def get_system_timestamp(self):
        """When the frame was rendered (computer clock).

        Returns:
            int: UTC in ns since 1970.
        """
        return self.timestamp_ns

    def get_status(self):
        """Whether the frame is complete.

        Returns:
            str: 'success' for a complete frame (compare with the camera's success).
        """
        return SUCCESS

    def get_frame_id(self):
        """The frame's number in the stream; gaps are lost frames.

        Returns:
            int: frame number.
        """
        return self.frame_id

    def get_image_width(self):
        """Width of the image.

        Returns:
            int: pixels.
        """
        return self.stream.width

    def get_image_height(self):
        """Height of the image.

        Returns:
            int: pixels.
        """
        return self.stream.height

    def get_data(self):
        """Copy of the frame's bytes.

        Returns:
            bytes: the image row by row, without padding.
        """
        return self.stream.buffers[self.index].tobytes()


class Stream:
    ts_soe = False

    def __init__(self, camera, n_buffers):
        """Allocate the ring for the camera's current region and pixel format.

        Args:
            camera (Camera): the simulated camera.
            n_buffers (int): buffers wanted (at least 4 are made).
        """
        self.camera = camera
        self.width, self.height = camera.region[2:]
        self.payload = self.width * self.height * camera.bytes_per_pixel
        n = max(4, n_buffers)
        self.buffers = [np.empty(self.payload, np.uint8) for _ in range(n)]
        self.idle = collections.deque(range(n))
        self.ready = collections.deque()
        self.cond = threading.Condition()
        self.streaming = self.closed = False
        self.stop_event = threading.Event()
        self.completed = self.failed = self.underruns = 0
        self.thread = None

    def start(self):
        """Start the thread that renders the frames; no effect while streaming."""
        if self.streaming:
            return
        self.streaming = True
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, name="sim-camera", daemon=True)
        self.thread.start()

    def _run(self):
        cam = self.camera
        next_t = time.monotonic()
        while self.streaming:
            period = max(cam.exposure_us / 1e6, 1.0 / max(cam.cfg["max_fps"], 0.1))
            next_t += period
            wait = next_t - time.monotonic()
            if wait < 0:                         # rendering took longer: no catching up
                next_t, wait = time.monotonic(), 0
            if self.stop_event.wait(wait):
                break
            with self.cond:
                index = self.idle.popleft() if self.idle else None
            if index is None:
                self.underruns += 1
                continue
            try:
                frame = cam.frame()
            except Exception as e:
                self.failed += 1
                print(f"simulated camera: {e}")
                with self.cond:
                    self.idle.appendleft(index)
                self.stop_event.wait(1.0)
                continue
            self.buffers[index][:] = np.frombuffer(frame.tobytes(), np.uint8)
            utc_ns = time.time_ns()
            self.completed += 1
            with self.cond:
                self.ready.append((index, utc_ns, self.completed - 1))
                self.cond.notify()

    def stop(self):
        """Stop the rendering thread; frames not taken are discarded."""
        if not self.streaming:
            return
        self.streaming = False
        self.stop_event.set()
        if self.thread is not None and self.thread is not threading.current_thread():
            self.thread.join(timeout=5.0)
        self.thread = None
        with self.cond:
            self.idle.extend(i for i, _, _ in self.ready)
            self.ready.clear()

    def push_buffer(self, buf):
        """Give a buffer back for a new frame (ignored once the stream is closed).

        Args:
            buf (Buffer): the buffer, from timeout_pop_buffer().
        """
        with self.cond:
            if not self.closed and buf.index not in self.idle:
                self.idle.append(buf.index)

    def timeout_pop_buffer(self, timeout_us):
        """The oldest frame that is ready, waiting for one if necessary.

        Args:
            timeout_us (int): longest wait in us.

        Returns:
            Buffer | None: the frame; None when none came in time.
        """
        with self.cond:
            if not self.ready:
                self.cond.wait(timeout_us / 1e6)
            if not self.ready:
                return None
            index, utc_ns, frame_id = self.ready.popleft()
        return Buffer(self, index, frame_id, utc_ns)

    def get_statistics(self):
        """Frame counters since the stream was made.

        Returns:
            tuple[int, int, int]: (completed, failed, underruns); underruns count the times no buffer
                was free.
        """
        return self.completed, self.failed, self.underruns

    def close(self):
        """Stop for good; buffers handed back later are ignored."""
        self.stop()
        with self.cond:
            self.closed = True


# ---------------------------------------------------------------------------
# The camera
# ---------------------------------------------------------------------------
class Camera:
    kind = "sim"
    success = SUCCESS
    can_trigger = False
    exposure_fixed = gain_fixed = False

    def __init__(self, info):
        """Set up the optics, the sky and the sync hook of a simulated camera.

        Args:
            info (dict): its entry from find_cameras(); field: 'mount' or a name of FIELDS.

        Raises:
            RuntimeError: no local Gaia catalogue.
        """
        self.info = info
        self.field = info.get("field", "mount")
        self.cfg = settings()
        self.sensor = tuple(int(v) for v in self.cfg["sensor"])
        self.pixel_um = float(self.cfg["pixel_um"])
        focal = float(self.cfg["focal_mm"] or 0.0)
        if not focal:
            try:
                from . import localconfig, station_header
                focal = station_header.optics_mm(localconfig.section("observer"))[1] or 0.0
            except Exception:
                focal = 0.0
        self.focal_mm = focal or 343.0
        self.scale = 206.265 * self.pixel_um / self.focal_mm          # arcsec / px
        diag = math.hypot(*self.sensor) * self.scale / 3600.0
        self.sky = Sky(self.cfg["mag_limit"], 0.6 * diag + 0.1)
        self.rng = np.random.default_rng()
        self.pixel_format = "Mono16"
        self.region = (0, 0, *self.sensor)
        self.exposure_us, self.gain_db = 200_000.0, 0.0
        self.stream = None
        self.last_centre = None          # (ra, dec) J2000 of the last frame's true centre
        self.error = None                # (dra, ddec) deg: sky - mount coordinates; None: not yet
        self.following = self.field == "mount"   # a named field: only after the first sync
        self.lock = threading.Lock()
        global _camera
        _camera = self
        from . import mount
        if note_sync not in mount.SYNC_HOOKS:
            mount.SYNC_HOOKS.append(note_sync)

    @property
    def bytes_per_pixel(self):
        """Bytes per pixel of the current pixel format (1 or 2)."""
        return 2 if self.pixel_format == "Mono16" else 1

    def start_field(self):
        """Where the sky starts: the named field, or (sim:mount) Vega plus the configured error.

        Returns:
            tuple[float, float]: (RA, Dec) J2000 in degrees.
        """
        if self.field != "mount":
            return FIELDS[self.field]
        ra, dec = FIELDS[DEFAULT_FIELD]
        return self._shift(ra, dec, *self._config_error(dec))

    def _config_error(self, dec):
        return (float(self.cfg["error_ra_arcmin"]) / 60.0 / max(math.cos(math.radians(dec)), 0.01),
                float(self.cfg["error_dec_arcmin"]) / 60.0)

    @staticmethod
    def _shift(ra, dec, dra, ddec):
        d = dec + ddec
        if d > 90.0:                         # over the pole
            d, ra = 180.0 - d, ra + 180.0
        elif d < -90.0:
            d, ra = -180.0 - d, ra + 180.0
        return (ra + dra) % 360.0, d

    def centre(self):
        """True field centre (J2000 deg): the mount's coordinates plus the error once following
        (sim:mount always, a named field after its first sync); else / no mount: where it is.

        Returns:
            tuple[float, float]: (RA, Dec) J2000 in degrees.
        """
        p = pointing()
        with self.lock:
            if not self.following:
                return self.start_field()
            if p is None:
                return self.last_centre or self.start_field()
            if self.error is None:           # sim:mount: the mount just appeared
                self.error = self._config_error(p[1])
            return self._shift(p[0], p[1], *self.error)

    def synced(self, ra, dec):
        """A sync to (ra, dec) J2000: the mount's coordinates jump there, the sky stays where it is.

        Args:
            ra (float): right ascension synced to, J2000, degrees.
            dec (float): declination synced to, J2000, degrees.
        """
        sky = self.centre()
        with self.lock:
            self.error = (((sky[0] - ra + 180.0) % 360.0) - 180.0, sky[1] - dec)
            self.following = True            # a named field follows the mount from now on
        _synced_pointing(ra, dec)            # what the mount reports from now on

    def frame(self):
        """One frame of the current region as uint16 (Mono16) or uint8 (Mono8).

        Returns:
            np.ndarray: the image (height, width); Mono16: 12 bits left-aligned in 16.
        """
        ra0, dec0 = self.last_centre = self.centre()
        ra, dec, g = self.sky.stars(ra0, dec0)
        w, h = self.sensor
        xi, eta, front = project(ra, dec, ra0, dec0)
        rot = math.radians(float(self.cfg["rotation_deg"]))
        u = (xi * math.cos(rot) - eta * math.sin(rot)) * 3600.0 / self.scale
        v = (xi * math.sin(rot) + eta * math.cos(rot)) * 3600.0 / self.scale
        x, y = w / 2.0 - u, h / 2.0 - v             # east left, north up
        keep = front & (x > -10) & (x < w + 10) & (y > -10) & (y < h + 10)
        t = self.exposure_us / 1e6
        gain = 10 ** (self.gain_db / 20.0)
        flux = gain * t * 10 ** (-0.4 * (g[keep] - float(self.cfg["zero_point"])))
        img = render(np.column_stack([x[keep], y[keep]]), flux, w, h, float(self.cfg["fwhm_px"]),
                     gain * t * float(self.cfg["sky_adu_s"]), float(self.cfg["read_noise_adu"]), self.rng)
        rx, ry, rw, rh = self.region
        img = np.clip(img[ry:ry + rh, rx:rx + rw], 0, FULL)
        if self.pixel_format == "Mono16":
            return (img.astype(np.uint16) << 4)
        return (img.astype(np.uint16) >> 4).astype(np.uint8)

    def close(self):
        """Close the stream, if any; syncs no longer reach this camera."""
        global _camera
        if self.stream is not None:
            self.stream.close()
        if _camera is self:
            _camera = None

    # ---- identity ----
    def get_model_name(self):
        """The model.

        Returns:
            str: e.g. 'Simulator (follows mount)'.
        """
        return self.info.get("model", "Simulator")

    def get_vendor_name(self):
        """The vendor.

        Returns:
            str: 'PyStarLight'.
        """
        return "PyStarLight"

    def is_uv_device(self):
        """Whether this is an Aravis USB3 Vision device (with its USB settings).

        Returns:
            bool: always False.
        """
        return False

    def describe(self):
        """Description for the recording's comment: SIMULATED, catalogue, pointing and optics.

        Returns:
            str: the description.
        """
        what = ("follows the mount, pointing error "
                f"{float(self.cfg['error_ra_arcmin']):+g}' RA / {float(self.cfg['error_dec_arcmin']):+g}' Dec"
                if self.field == "mount" else f"follows the mount, starting at {self.field}")
        return (f"SIMULATED camera (not a real recording): Gaia DR3 to G {float(self.cfg['mag_limit']):g}, "
                f"{what}, {self.scale:.2f}\"/px ({self.pixel_um:g} um, {self.focal_mm:g} mm)")

    # ---- format and region ----
    def get_pixel_format_as_string(self):
        """The pixel format in use (for the next stream, when just set).

        Returns:
            str: format name.
        """
        return self.pixel_format

    def dup_available_pixel_formats_as_strings(self):
        """The pixel formats offered.

        Returns:
            list[str]: ['Mono16', 'Mono8'].
        """
        return ["Mono16", "Mono8"]

    def set_pixel_format_from_string(self, name):
        """Choose the pixel format, before the stream is made.

        Args:
            name (str): 'Mono16' or 'Mono8'.

        Raises:
            ValueError: another format.
        """
        if name not in ("Mono16", "Mono8"):
            raise ValueError(f"simulated camera: no pixel format {name} (has Mono16, Mono8)")
        self.pixel_format = name

    def get_sensor_size(self):
        """Size of the simulated sensor ([sim_camera] sensor).

        Returns:
            tuple[int, int]: (width, height) in pixels.
        """
        return self.sensor

    def is_binning_available(self):
        """Whether the camera offers binning here.

        Returns:
            bool: always False.
        """
        return False

    def set_region(self, x, y, w, h):
        """Set the region, before the stream is made; clipped and moved to fit on the sensor.

        Args:
            x (int): left column in sensor pixels.
            y (int): top row in sensor pixels.
            w (int): width in pixels (at least 16).
            h (int): height in pixels (at least 16).
        """
        fw, fh = self.sensor
        w, h = max(16, min(int(w), fw)), max(16, min(int(h), fh))
        x, y = min(max(0, int(x)), fw - w), min(max(0, int(y)), fh - h)
        self.region = (x, y, w, h)

    def get_region(self):
        """The region in use.

        Returns:
            tuple[int, int, int, int]: (x, y, w, h) in pixels.
        """
        return self.region

    # ---- exposure, gain, frame rate ----
    def is_exposure_auto_available(self):
        """Whether the app can switch an auto exposure.

        Returns:
            bool: always False.
        """
        return False

    def set_exposure_time_auto(self, mode):
        """Ignored: no auto exposure is offered.

        Args:
            mode (int): auto mode (0: off).
        """
        pass

    def is_gain_auto_available(self):
        """Whether the app can switch an auto gain.

        Returns:
            bool: always False.
        """
        return False

    def set_gain_auto(self, mode):
        """Ignored: no auto gain is offered.

        Args:
            mode (int): auto mode (0: off).
        """
        pass

    def set_manual(self):
        """Nothing to do: exposure and gain are always manual."""
        pass

    def frame_period_ns(self):
        """The current frame period: not known, frames come as fast as the exposure allows.

        Returns:
            None: always.
        """
        return None

    def set_frame_rate(self, fps):
        """Refused: the rate follows the exposure, up to [sim_camera] max_fps.

        Args:
            fps (float): frames/s.

        Raises:
            ValueError: always.
        """
        raise ValueError("the simulated camera runs as fast as its exposure allows (max_fps)")

    def set_frame_rate_enable(self, enable):
        """Ignored: there is no frame-rate limit to switch.

        Args:
            enable (bool): limit on or off.
        """
        pass

    def set_boolean(self, feature, value):
        """Set a boolean feature by its GenICam name; only the frame-rate limit is known, and ignored.

        Args:
            feature (str): 'AcquisitionFrameRateEnable'.
            value (bool): the value.

        Raises:
            ValueError: another feature.
        """
        if feature != "AcquisitionFrameRateEnable":
            raise ValueError(f"unknown feature {feature}")

    def get_exposure_time_bounds(self):
        """Range of the exposure time.

        Returns:
            tuple[float, float]: (shortest, longest) in us.
        """
        return 100.0, 60e6

    def get_exposure_time(self):
        """The exposure time.

        Returns:
            float: us.
        """
        return self.exposure_us

    def set_exposure_time(self, us):
        """Set the exposure time.

        Args:
            us (float): exposure in us, clipped to 100 us .. 60 s.
        """
        self.exposure_us = float(min(max(us, 100.0), 60e6))

    def get_gain_bounds(self):
        """Range of the gain.

        Returns:
            tuple[float, float]: (lowest, highest) in dB.
        """
        return 0.0, 30.0

    def get_gain(self):
        """The gain.

        Returns:
            float: dB.
        """
        return self.gain_db

    def set_gain(self, db):
        """Set the gain.

        Args:
            db (float): gain in dB, clipped to 0 .. 30.
        """
        self.gain_db = float(min(max(db, 0.0), 30.0))

    # ---- no trigger ----
    def set_trigger(self, source):
        """Refused: free run only.

        Args:
            source (str): trigger source, 'Line0' or 'Software'.

        Raises:
            RuntimeError: always.
        """
        raise RuntimeError("simulated camera: free run only")

    def clear_triggers(self):
        """Nothing to clear: the camera always runs free."""
        pass

    def software_trigger(self):
        """Refused: no software trigger.

        Raises:
            RuntimeError: always.
        """
        raise RuntimeError("simulated camera: no software trigger")

    def get_trigger_count(self):
        """Trigger counters, as the VEYE backend has them.

        Returns:
            tuple[int, int]: (received, lost), always (0, 0).
        """
        return 0, 0

    def set_string(self, feature, value):
        """No text feature is offered.

        Args:
            feature (str): GenICam feature name.
            value (str): the value.

        Raises:
            ValueError: always.
        """
        raise ValueError(f"unknown feature {feature}")

    def set_float(self, feature, value):
        """No float feature is offered.

        Args:
            feature (str): GenICam feature name.
            value (float): the value.

        Raises:
            ValueError: always.
        """
        raise ValueError(f"unknown feature {feature}")

    # ---- streaming ----
    def create_stream(self, n_buffers):
        """Make a stream for the current region and pixel format.

        Args:
            n_buffers (int): buffers wanted.

        Returns:
            Stream: the stream, not yet started.
        """
        self.stream = Stream(self, n_buffers)
        return self.stream

    def close_stream(self, stream):
        """Stop and release a stream before a new one is made.

        Args:
            stream (Stream): the stream, from create_stream().
        """
        stream.close()

    def get_payload(self):
        """Size of one frame of the current stream.

        Returns:
            int: bytes.
        """
        return self.stream.payload

    def start_acquisition(self):
        """Start the current stream."""
        self.stream.start()

    def stop_acquisition(self):
        """Stop the current stream; it can be started again."""
        self.stream.stop()
