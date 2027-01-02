"""Camera backends behind one interface, and the camera session built on them.

Backends:
  - AravisCamera: GenICam USB3 / GigE cameras (FLIR/Teledyne Grasshopper, Basler etc.) through
    Aravis; needs the system `gi` with Aravis 0.8, imported only when an Aravis camera is used.
  - veye_mvcam.Camera: VEYE MV-MIPI cameras on the Raspberry Pi 5 CSI ports.
  - v4l2_cam.Camera: any Linux video device (/dev/videoN): USB grabbers for analog video
    cameras, UVC webcams. No trigger; frames stamped by the driver and the Pi clock.
  - asi_cam.Camera: ZWO ASI cameras through ZWO's libASICamera2 (when installed). Free run;
    frames stamped with the Pi clock on arrival.
  - sim_cam.Camera: simulated star fields from the local Gaia catalogue (sim:mount follows the
    Mount panel's mount, sim:<field> fixed); only opened by name, never the default camera.

All offer the subset of Aravis.Camera that the capture app uses, plus:
  kind               "aravis" / "veye" / "v4l2" / "asi" / "sim"
  can_trigger        False: no trigger input (v4l2, asi); missing: True
  success            buffer status of a complete frame
  create_stream(n)   a stream with n buffers queued
  close_stream(s)    release a stream before a new one is made
  set_manual()       auto exposure and auto gain off
  frame_period_ns()  the current frame period (VEYE; None: unknown)

CameraSession holds the open camera with its stream, region, pixel format and trigger
settings; the app attaches its threads and the GPS to it, and the GUI works from it.
"""
import sys
import threading

from . import asi_cam, sim_cam, v4l2_cam, veye_mvcam
from .decode import FORMATS_BY_BITS, Decoder
from .timing import IMX178, exposure_start, sensor_timing, trigger_delay_ns

# Smallest region the Pi's CSI-2 pipeline streams from a VEYE IMX178 (Y12): lower ones fail at
# STREAMON with EPIPE (measured; height 316 fails, 320 works). The sensor always reads full-width
# rows (veye_mvcam crops x in software), so any width works (8 measured; 368 failed before that).
# Other VEYE models: not measured, the same limit assumed
VEYE_MIN_ROI = (8, 320)
# pixel pitch (um) by sensor, for the plate-scale hint of a stack (--pixel-um overrides)
PIXEL_UM = {"IMX178": 2.4, "IMX296": 3.45, "IMX264": 3.45, "IMX265": 3.45, "IMX287": 6.9,
            "IMX462": 2.9, "AR0234": 3.0}


def pixel_um(model):
    """Pixel pitch of a camera from the sensor name in its model string (None: unknown).

    Args:
        model (str): the camera's model string, e.g. 'MV-MIPI-IMX178M'.

    Returns:
        float | None: pixel pitch in um.
    """
    return next((um for sensor, um in PIXEL_UM.items() if sensor in model.upper()), None)


def try_call(fn):
    """Call an optional camera feature, ignoring it if the camera doesn't have it.

    Args:
        fn (callable): the call to try, without arguments.

    Returns:
        bool: True when it went through, False when it raised (the error is printed).
    """
    try:
        fn()
        return True
    except Exception as e:
        print(f"  (skipped: {e})")
        return False


def _aravis():
    import gi
    gi.require_version('Aravis', '0.8')
    from gi.repository import Aravis
    return Aravis


# ---------------------------------------------------------------------------
# Finding and opening cameras
# ---------------------------------------------------------------------------
def find_cameras():
    """All cameras: dicts with id, vendor, model, serial (VEYE: also backend 'veye' etc.).

    Returns:
        list[dict]: one dict per camera with id, vendor, model, serial and backend ('aravis', 'veye',
            'v4l2', 'asi', 'sim'), plus what the backend needs to open it; the simulated ones last.
    """
    cams = []
    try:
        Aravis = _aravis()
    except (ImportError, ValueError) as e:
        print(f"Aravis not available ({e}): GigE / USB3 Vision cameras not listed "
              "(extra 'aravis'; the other camera kinds are)")
    else:
        Aravis.update_device_list()
        for i in range(Aravis.get_n_devices()):
            cams.append({
                "id": Aravis.get_device_id(i),
                "vendor": Aravis.get_device_vendor(i) or "",
                "model": Aravis.get_device_model(i) or "",
                "serial": Aravis.get_device_serial_nbr(i) or "",
                "backend": "aravis",
            })
    cams += veye_mvcam.find_cameras()
    try:
        cams += v4l2_cam.find_cameras()
    except Exception as e:                  # not Linux, no /dev/video*
        print(f"V4L2 devices not listed ({e})")
    try:
        asi = asi_cam.find_cameras()
    except Exception as e:
        print(f"ZWO ASI cameras not listed ({e})")
    else:
        cams += asi
        lib = asi_cam.library()
        if lib is None:
            if sys.platform == "win32":
                print("ZWO ASI: ASICamera2.dll not found, no ASI camera listed (install ZWO's camera "
                      "driver / SDK and put ASICamera2.dll on PATH, or set ZWO_ASI_LIB to its full path)")
            else:
                print("ZWO ASI: libASICamera2 not found, no ASI camera listed (CAPTURE.md, "
                      "\"ZWO ASI cameras\"; or set ZWO_ASI_LIB)")
        elif not asi:
            version = lib.ASIGetSDKVersion().decode(errors="replace").replace(", ", ".")
            print(f"ZWO ASI: SDK {version} loaded, no camera connected (lsusb lists ZWO as "
                  "03c3:...; else cable / port / power; once plugged in, ZWO's udev rule)")
    cams += sim_cam.find_cameras()          # last; opened only by name (select_camera)
    return cams


def select_camera(cams, key=None):
    """The camera whose id, vendor, model or serial contains `key` (None: the first real one;
    a simulated camera only by name, e.g. --camera sim:mount).

    Args:
        cams (list[dict]): the cameras, from find_cameras().
        key (str | None): part of the id, vendor, model or serial, case ignored.

    Returns:
        dict: the camera's entry of cams.

    Raises:
        SystemExit: no camera found, none matches the key, or several do.
    """
    if not key:
        cams = [c for c in cams if c.get("backend") != "sim"]
    if not cams:
        raise SystemExit("No camera found (a simulated one: --camera sim:mount, sim:M13, ...).")
    if not key:
        if len(cams) > 1:
            print("Several cameras found; opening the first. Use --camera to choose.")
        return cams[0]
    key = key.lower()
    matches = [c for c in cams
               if any(key in c[f].lower() for f in ("id", "vendor", "model", "serial"))]
    if not matches:
        raise SystemExit(f"No camera matches '{key}'.")
    if len(matches) > 1:
        raise SystemExit(f"'{key}' matches {len(matches)} cameras; be more specific "
                         f"(e.g. use the serial number).")
    return matches[0]


def open_camera(info):
    """Open a camera with the backend that listed it.

    Args:
        info (dict): the camera's entry from find_cameras().

    Returns:
        AravisCamera | Camera: the open camera (the Camera class of its backend module).
    """
    backend = info.get("backend")
    if backend == "veye":
        return veye_mvcam.Camera(info)
    if backend == "v4l2":
        return v4l2_cam.Camera(info)
    if backend == "asi":
        return asi_cam.Camera(info)
    if backend == "sim":
        return sim_cam.Camera(info)
    return AravisCamera(info)


class AravisCamera:
    """An Aravis.Camera (all its methods pass through) with the backend extras."""

    kind = "aravis"

    def __init__(self, info):
        """Open the camera through Aravis.

        Args:
            info (dict): the camera's entry from find_cameras(); its id is used.

        Raises:
            ImportError: PyGObject (gi) is not installed.
            ValueError: Aravis 0.8 is not installed.
        """
        self._Aravis = _aravis()
        self._cam = self._Aravis.Camera.new(info["id"])
        self.success = self._Aravis.BufferStatus.SUCCESS

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._cam, name)

    def set_manual(self):
        """Turn auto exposure and auto gain off, where the camera has them."""
        if self._cam.is_exposure_auto_available():
            self._cam.set_exposure_time_auto(self._Aravis.Auto.OFF)
        if self._cam.is_gain_auto_available():
            self._cam.set_gain_auto(self._Aravis.Auto.OFF)

    def set_usb(self, mode=None, bandwidth_mbs=None):
        """USB3 transfer mode ('sync' / 'async') and throughput limit; before create_stream.

        Args:
            mode (str | None): 'sync' or 'async'; None: Aravis' own default.
            bandwidth_mbs (float | None): throughput limit in MB/s; None: no change.
        """
        if not self._cam.is_uv_device():
            return
        if mode:
            print(f"USB mode: {mode}")
            m = self._Aravis.UvUsbMode.SYNC if mode == "sync" else self._Aravis.UvUsbMode.ASYNC
            try_call(lambda: self._cam.uv_set_usb_mode(m))
        if bandwidth_mbs:
            print(f"USB bandwidth limit: {bandwidth_mbs} MB/s")
            try_call(lambda: self._cam.uv_set_bandwidth(int(bandwidth_mbs * 1e6)))

    def create_stream(self, n_buffers):
        """Create a stream with its buffers allocated and queued.

        Args:
            n_buffers (int): number of buffers.

        Returns:
            Aravis.Stream: the stream, not yet acquiring.
        """
        stream = self._cam.create_stream(None, None)
        payload = self._cam.get_payload()
        for _ in range(n_buffers):
            stream.push_buffer(self._Aravis.Buffer.new_allocate(payload))
        return stream

    def close_stream(self, stream):
        """Release a stream before a new one is made (nothing to do for Aravis).

        Args:
            stream (Aravis.Stream): the stream.
        """
        pass                                # Aravis frees it with the last reference

    def frame_period_ns(self):
        """The current frame period: not known for Aravis cameras.

        Returns:
            None: always.
        """
        return None


# ---------------------------------------------------------------------------
# Session: one open camera with its stream and settings
# ---------------------------------------------------------------------------
class CameraSession:
    """The open camera: stream, region, pixel format, decoder, trigger settings.

    The app sets controller, grabber, recorder, stacker, gps and compass on it; the GUI reads all of
    them from here. width / height / region / pixel_format / decode follow reconfigure().
    """

    def __init__(self, camera, n_buffers=16, trigger_edge="rising", trigger_delay_us=None):
        """Take over an open camera and read its current region and pixel format.

        Args:
            camera (AravisCamera | Camera): the open camera, from open_camera().
            n_buffers (int): stream buffers.
            trigger_edge (str): active edge of the hardware trigger, 'rising' or 'falling'.
            trigger_delay_us (float | None): delay from the trigger edge to the exposure, camera units
                (us); None: 0.
        """
        self.camera = camera
        self.is_veye = camera.kind == "veye"
        self.is_v4l2 = camera.kind == "v4l2"        # a video device: no trigger, driver time stamps
        self.is_asi = camera.kind == "asi"          # ZWO ASI: free run, Pi clock on arrival
        self.can_trigger = getattr(camera, "can_trigger", True)
        # how the camera times its exposures (VEYE: by sensor; others: not modelled)
        self.timing = sensor_timing(camera.get_model_name()) if self.is_veye else IMX178
        self.n_buffers = n_buffers
        self.trigger_edge = trigger_edge
        self.trigger_delay_us = trigger_delay_us    # camera units (µs); the GUI changes it
        self.sensor = tuple(camera.get_sensor_size())
        self.available = list(camera.dup_available_pixel_formats_as_strings())
        self.stream = None
        self.stream_lock = threading.Lock()         # held while the stream is replaced
        self.acquiring = False
        self.controller = self.grabber = self.recorder = self.stacker = None
        self.locker = self.focus = self.polar = None
        self.gps = self.compass = None
        self.layout = None               # datadirs.DataLayout: the night's folders (app sets it)
        self.sysclock = None             # sysclock.SystemClock (Pi clock from GPS UTC)
        self.pixel_um = (getattr(camera, "pixel_um", None)  # um, for the plate-scale hint
                         or pixel_um(camera.get_model_name()))
        self.focal_mm = 0.0                                  # lens / telescope (0: unknown)
        self._refresh()

    def _refresh(self):
        self.region = tuple(self.camera.get_region())
        self.width, self.height = self.region[2:]
        self.pixel_format = self.camera.get_pixel_format_as_string()
        self.decode = Decoder(self.pixel_format)

    def describe(self):
        """The camera's vendor and model.

        Returns:
            str: e.g. 'VEYE MV-MIPI-IMX178M'.
        """
        c = self.camera
        return f"{c.get_vendor_name()} {c.get_model_name()}"

    # ---- setup (before streaming) ----
    def configure(self, pixel_format=None, bits=12, roi=None, fps=None, exposure_ms=None,
                  gain_db=None, max_exposure_ms=60000.0):
        """Pixel format (explicit, or the preferred one of a bit depth), region (full sensor
        unless roi), no binning, manual exposure and gain, frame rate (fixed or free).

        Args:
            pixel_format (str | None): explicit pixel format name; None: chosen by bits.
            bits (int | str): bit depth, 12, 10 or 8, when no pixel_format is given.
            roi (tuple[int, int, int, int] | None): region (x, y, w, h) in sensor pixels; None: the full
                sensor.
            fps (float | None): fixed frame rate in frames/s; None: as fast as the exposure allows.
            exposure_ms (float | None): exposure time in ms, clipped to the camera's range; None:
                unchanged.
            gain_db (float | None): gain in dB, clipped to the camera's range; None: unchanged.
            max_exposure_ms (float): longest exposure to offer, in ms (the camera's own limit if
                shorter).
        """
        camera = self.camera
        current = camera.get_pixel_format_as_string()
        print(f"Camera pixel formats: {', '.join(self.available)}")
        if pixel_format:
            wanted = [pixel_format]
        else:
            # GREY / Y10 / Y12 (P: packed) are the names a VEYE camera offers
            base = "Bayer" + current[5:7] if current.startswith("Bayer") else "Mono"
            wanted = [f.format(b=base) for f in FORMATS_BY_BITS[int(bits)]]
        chosen = next((f for f in wanted if f in self.available), None)
        if chosen is None:
            print(f"None of {wanted} supported; keeping {current}")
        elif chosen != current:
            camera.set_pixel_format_from_string(chosen)

        sensor_w, sensor_h = self.sensor
        print(f"Sensor: {sensor_w}x{sensor_h}, region before reset: {camera.get_region()}")
        if camera.is_binning_available():
            try_call(lambda: camera.set_binning(1, 1))
        region = roi or (0, 0, sensor_w, sensor_h)
        try_call(lambda: camera.set_region(*region))

        camera.set_manual()
        # FLIR cameras cap exposure by the frame-rate setting; release it so long
        # exposures work (frame rate then follows the exposure).
        if fps:
            # Fixed frame rate (Aravis handles the vendor-specific feature names)
            print(f"Setting frame rate to {fps} fps:")
            try_call(lambda: camera.set_frame_rate(fps))
        else:
            print("Disabling frame-rate limit:")
            try_call(lambda: camera.set_boolean("AcquisitionFrameRateEnable", False)) or \
                try_call(lambda: camera.set_frame_rate_enable(False))

        self.exp_min, exp_max = camera.get_exposure_time_bounds()        # microseconds
        self.exp_max = min(exp_max, max_exposure_ms * 1000.0)
        self.gain_min, self.gain_max = camera.get_gain_bounds()          # dB
        print(f"Exposure range: {self.exp_min / 1000:.3f} .. {self.exp_max / 1000:.1f} ms, "
              f"gain range: {self.gain_min:.1f} .. {self.gain_max:.1f} dB")
        if exposure_ms is not None:
            camera.set_exposure_time(min(max(exposure_ms * 1000.0, self.exp_min), self.exp_max))
        if gain_db is not None:
            camera.set_gain(min(max(gain_db, self.gain_min), self.gain_max))
        self._refresh()
        print(f"Resolution: {self.width}x{self.height}, pixel format: {self.pixel_format}")

    def apply_trigger(self, mode):
        """free / gps / hw / sw; call while not acquiring.

        Args:
            mode (str): 'free' (free run), 'gps' or 'hw' (trigger input Line0), 'sw' (software trigger).
        """
        camera = self.camera
        if mode == "free":
            try_call(lambda: camera.clear_triggers())
            return
        source = "Software" if mode == "sw" else "Line0"
        print(f"Trigger: {source}" + ("" if mode == "sw" else f", {self.trigger_edge} edge"))
        camera.set_trigger(source)
        if mode != "sw":
            try_call(lambda: camera.set_string("TriggerActivation",
                                               self.trigger_edge.capitalize() + "Edge"))
        # always: the camera keeps a delay from an earlier session, which the time
        # stamps would not know about
        try_call(lambda: camera.set_float("TriggerDelay", self.trigger_delay_us or 0))

    # ---- streaming ----
    def create_stream(self):
        """Create the camera's stream with n_buffers buffers and keep it as self.stream.

        Returns:
            Stream: the backend's stream, not yet acquiring.
        """
        # VEYE: configures the CSI-2 media pipeline and maps the driver's own buffers
        self.stream = self.camera.create_stream(self.n_buffers)
        return self.stream

    def start_acquisition(self):
        """Start the camera; frames come into the stream from here on."""
        self.camera.start_acquisition()
        self.acquiring = True

    def reconfigure(self, region=None, pixel_format=None):
        """New sensor region (x, y, w, h) and/or pixel format: stop, rebuild the stream,
        restart. The GUI locks this while recording, so the recorder is idle and its
        queue empty. Falls back to the old settings if the camera rejects the new ones.

        Args:
            region (tuple[int, int, int, int] | None): (x, y, w, h) in sensor pixels; None: unchanged.
            pixel_format (str | None): pixel format name; None: unchanged.
        """
        camera, grabber = self.camera, self.grabber

        def rebuild(reg, fmt):
            if self.stream is not None:
                camera.stop_acquisition()
                camera.close_stream(self.stream)
            self.stream = grabber.stream = None
            camera.set_pixel_format_from_string(fmt)
            camera.set_region(*reg)
            self.stream = camera.create_stream(self.n_buffers)
            camera.start_acquisition()

        old = self.region, self.pixel_format
        new = region or self.region, pixel_format or self.pixel_format
        with self.stream_lock:
            grabber.pause()
            grabber.take()              # a buffer of the old stream goes with it
            try:
                rebuild(*new)
            except Exception as e:
                print(f"{new[1]} {new[0]} failed ({e}); back to {old[1]} {old[0]}")
                rebuild(*old)
            self._refresh()
            grabber.resume(self.stream)
        print(f"Region: {self.width}x{self.height} at ({self.region[0]}, {self.region[1]}), "
              f"{self.pixel_format}")

    def recover(self):
        """A VEYE camera that sends nothing in free run (a firmware hang that only a camera
        restart clears): reboot it, then set it up again as it was (format, region, trigger,
        exposure, gain) on a new stream.

        Returns:
            bool: True once the camera answered after its reboot; False when it did not, or has no
                reboot command.
        """
        camera, grabber = self.camera, self.grabber
        if not hasattr(camera, "reboot"):
            return False
        with self.stream_lock:
            grabber.pause()
            grabber.take()
            if self.stream is not None:
                camera.stop_acquisition()
                camera.close_stream(self.stream)
            self.stream = grabber.stream = None
            ok = camera.reboot()
            print("Camera rebooted (firmware hang)" if ok else "Camera reboot: no answer")
            camera.set_pixel_format_from_string(self.pixel_format)
            camera.set_region(*self.region)
            # as configure(): it comes back with its power-up settings, which may be auto
            # exposure / gain: then it ignores the manual values (seen: 5 ms, 0 dB, no change
            # at any setting until the app was restarted)
            try_call(lambda: camera.set_manual())
            if getattr(camera, "fixed_fps", None):
                try_call(lambda: camera.set_frame_rate(camera.fixed_fps))
            self.stream = camera.create_stream(self.n_buffers)
            self.apply_trigger("free")
            if self.controller is not None:
                try_call(lambda: camera.set_exposure_time(self.controller.exposure_us))
                try_call(lambda: camera.set_gain(self.controller.gain_db))
            camera.start_acquisition()
            self._refresh()
            grabber.resume(self.stream)
        return ok

    def decode_raw(self, raw):
        """Raw frame bytes (as the grabber copied them) -> image, current region and format.

        Args:
            raw (bytes | np.ndarray): one frame as the camera delivered it.

        Returns:
            np.ndarray: the image, 2-D (height, width), uint8 or uint16.
        """
        return self.decode.raw(raw, self.width, self.height)

    # ---- timing ----
    def trigger_delay_ns(self):
        """The real delay from the trigger pulse to the exposure at the current setting.

        Returns:
            float: delay in ns.
        """
        return trigger_delay_ns(self.trigger_delay_us, self.is_veye, self.timing)

    def exposure_fixed(self):
        """A video device without an exposure control: the exposure is not known.

        Returns:
            bool: True when the exposure is not known.
        """
        return self.is_v4l2 and self.camera.exposure_fixed

    def exposure_start(self, frame_ns, pulse_ns):
        """Row-0 exposure start (UTC ns) of a frame, see timing.exposure_start. A video device
        without an exposure control: the driver's time as it is (nothing known to shift by).

        Args:
            frame_ns (int): the frame's time stamp from the backend, UTC in ns (Pi clock).
            pulse_ns (int | None): its trigger pulse, UTC in ns; None: not GPS-triggered.

        Returns:
            int: exposure start, UTC in ns since 1970.
        """
        if self.exposure_fixed():
            return int(frame_ns)
        return exposure_start(frame_ns, pulse_ns, self.controller.exposure_us,
                              self.trigger_delay_us, self.is_veye,
                              self.camera.frame_period_ns() if self.is_veye else None,
                              self.timing)

    def stop(self):
        """Stop the acquisition and leave the camera free-running."""
        if self.acquiring:
            self.camera.stop_acquisition()
            self.acquiring = False
        try_call(lambda: self.camera.clear_triggers())  # leave the camera free-running
