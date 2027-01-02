"""Live viewer and recorder for Aravis (GenICam: FLIR/Teledyne Grasshopper, Basler etc.)
cameras and VEYE MV-MIPI cameras on the Raspberry Pi 5 CSI ports, with GPS-timed triggering
(u-blox timepulse -> camera trigger input). Recordings are RAVF (default) or SER files with a
UTC time stamp per frame.

Modules:
  cameras.py      backends (Aravis, VEYE via veye_mvcam.py) and CameraSession
  decode.py       pixel formats, unpacking
  timing.py       GPS pulse stamping, exposure-start calibration
  acquisition.py  Grabber and Controller threads
  recorder.py     Recorder thread, repair of interrupted files
  ravf_writer.py, ser_writer.py   file formats
  gps_ublox.py    u-blox GPS (status, timepulse rate), compass
  gui.py          Qt GUI
  app.py          this: command line, wiring, shutdown

Threads:
  - Grabber:    pops buffers, stamps them, hands every frame to the recorder while recording
  - Controller: applies camera settings in the background
  - Recorder:   writes the recording; GPS: reads the GPS serial port
  - Main:       Qt GUI only
"""
import argparse
import os
import signal
import socket

from . import datadirs, gps_ublox, localconfig, ravf_writer, slipguard, station_header, sysclock
from .acquisition import Controller, Grabber
from .cameras import CameraSession, find_cameras, open_camera, pixel_um, select_camera
from .decode import format_bits
from .focus import FocusMeter
from .guider import LockThread, Settings, StarLock
from .polar import STAR_BOX as POLAR_BOX
from .recorder import RECORD_FORMATS, Recorder, file_tag
from .recorder import main as repair_main
from .stacker import LiveStacker
from .timing import parse_rate, rate_str, utc_now_ns
from .version import CAMERA_VERSION


def rate_arg(text):
    """argparse type of a GPS trigger rate: checked here, kept as typed.

    Args:
        text (str): the rate or pulse period (timing.parse_rate()).

    Returns:
        str: text, unchanged.

    Raises:
        argparse.ArgumentTypeError: not a rate, or out of range.
    """
    try:
        parse_rate(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None
    return text


parser = argparse.ArgumentParser(
    description="Live view and recorder: VEYE MIPI, Aravis (GenICam), ZWO ASI and /dev/video cameras")
parser.add_argument("--camera", default=None,
                    help="which camera to open: any part of its ID, vendor, model or serial "
                         "(e.g. Basler, a2A1920, Grasshopper, 2316xxxx, VEYE, IMX178, ASI178). "
                         "Default: first found")
parser.add_argument("--version", action="version", version=f"PyStarLight camera {CAMERA_VERSION}")
parser.add_argument("--list", action="store_true", help="list connected cameras and exit")
parser.add_argument("--video-std", default=None, metavar="STD",
                    help="video device (/dev/videoN, e.g. a USB grabber for an analog camera): "
                         "the analog standard, PAL / NTSC / SECAM (default: as the device is set)")
parser.add_argument("--video-input", type=int, default=None, metavar="N",
                    help="video device: the grabber's input (e.g. 0 composite, 1 S-video)")
parser.add_argument("--video-size", default=None, metavar="WxH",
                    help="video device: the frame size (default: the device's current one)")
parser.add_argument("--repair", nargs="+", metavar="FILE",
                    help="finish recordings interrupted by a crash (.ravf / .ser) and exit")
parser.add_argument("--bits", choices=["12", "10", "8"], default="12",
                    help="pixel depth (default 12); 10 and 8 bit read out faster (IMX178 full "
                         "frame: 33.2 / 39.2 / 40.1 fps); also selectable in the GUI")
parser.add_argument("--format", default=None,
                    help="explicit GenICam PixelFormat (e.g. Mono12p, Mono16, Mono8), or for VEYE "
                         "cameras GREY, Y10, Y12 (unpacked by the Pi) or Y10P, Y12P (packed); "
                         "overrides --bits")
parser.add_argument("--exposure", type=float, default=None,
                    help="initial exposure time in ms (manual; auto-exposure is turned off)")
parser.add_argument("--gain", type=float, default=None,
                    help="initial gain in dB (manual; auto-gain is turned off)")
parser.add_argument("--max-exposure", type=float, default=60000.0,
                    help="longest exposure in ms (default 60000, or the camera's limit). The GUI's "
                         "slider spans up to 2 s and switches to 0.5 .. 60 s when a longer one is "
                         "typed in, back below 1 s")
parser.add_argument("--scale", type=float, default=0.5,
                    help="initial window size as a fraction of the image (default 0.5); "
                         "the view follows the window, data is always full resolution")
parser.add_argument("--gamma", type=float, default=1.0,
                    help="initial display gamma (>1 brightens faint detail; display only)")
parser.add_argument("--fps", type=float, default=None,
                    help="fixed camera frame rate (default: free-running, as fast as exposure allows); "
                         "exposure is then limited to 1/fps")
parser.add_argument("--usb-mode", choices=["sync", "async"], default=None,
                    help="Aravis USB3 transfer mode (default: Aravis' own default)")
parser.add_argument("--bandwidth", type=float, default=None,
                    help="limit camera USB throughput in MB/s (e.g. 200)")
parser.add_argument("--asi-bandwidth", type=int, default=None, metavar="PCT",
                    help="ZWO ASI: USB bandwidth in %% (40 .. 100; default: as the camera is set, "
                         "it keeps another program's setting)")
parser.add_argument("--asi-high-speed", choices=["on", "off"], default=None,
                    help="ZWO ASI: high-speed readout (default: as the camera is set)")
parser.add_argument("--slip-guard", choices=("auto", "on", "off"), default="off",   # slipguard
                    help="TEMPORARY: drop frames hit by the VEYE IMX265 word slip and reset the "
                         "stream (default off; auto: on for the IMX265 only)")
parser.add_argument("--buffers", type=int, default=16,
                    help="number of stream buffers (default 16)")
parser.add_argument("--trigger", choices=["off", "gps", "hw", "sw"], default="off",
                    help="start mode: off: free-running (default); gps: GPS timepulse on the "
                         "trigger input, frames stamped with the pulse time; hw: one frame per "
                         "edge on the trigger input (Line0); sw: one frame per 't' key press. "
                         "The GUI's GPS checkbox switches between gps and the others")
parser.add_argument("--gps-rate", type=rate_arg, default="1",
                    help="GPS trigger rate: fps (30, 1.5) or pulse period ('250ms', '2s'); "
                         "default 1")
parser.add_argument("--pps", dest="gps_rate_alias", type=rate_arg, nargs="?", const="1",
                    default=None, help=argparse.SUPPRESS)   # = --trigger gps --gps-rate RATE
parser.add_argument("--gps-port", default="/dev/ttyAMA0",
                    help="u-blox GPS serial port (default /dev/ttyAMA0; 'none': no GPS - the "
                         "trigger pulses then must come at the selected rate by themselves)")
parser.add_argument("--gps-baud", type=int, default=9600, help="GPS baud rate (default 9600)")
parser.add_argument("--gps-pulse-ms", type=float, default=None,
                    help="timepulse length in ms (default: a quarter period, at most 100 ms); "
                         "the trigger uses only the rising edge. Short pulses make a narrow band "
                         "on a GPS LED in view, for timing checks")
parser.add_argument("--trigger-edge", choices=["rising", "falling"], default="rising",
                    help="active edge of the hardware trigger (default rising)")
parser.add_argument("--trigger-delay", type=float, default=None,
                    help="delay from trigger edge to exposure start, in the camera's units (us)")
parser.add_argument("--y-trigger", type=int, default=None, metavar="ROW",
                    help="VEYE, GPS trigger: set the trigger delay so the timepulse (the GPS LED "
                         "switching on) falls on this image row; follows exposure and ROI changes")
parser.add_argument("--roi", default=None,
                    help="sensor region x,y,w,h (default: full sensor); smaller = faster "
                         "(and needed for GPS rates above ~10 fps on a full IMX178)")
parser.add_argument("--record-dir", default=None,
                    help="base folder of the data: <night>/<target>/ inside it (default: [paths] "
                         "data_root of the config, ~/PyStarLightData; capture/datadirs.py)")
parser.add_argument("--record-format", choices=RECORD_FORMATS, default="ravf",
                    help="ravf (default; as ASTRID writes, survives a crash) or ser")
parser.add_argument("--record-start", default=None,
                    help="arm recording to start at this UTC time: HH:MM[:SS] (next occurrence) "
                         "or YYYY-MM-DDTHH:MM:SS")
parser.add_argument("--record-duration", type=float, default=None,
                    help="stop recording after this many seconds")
parser.add_argument("--record-frames", type=int, default=None,
                    help="stop recording after this many frames")
parser.add_argument("--stack-frames", type=int, default=16,
                    help="frames per live stack (default 16; GUI 'Stack & plate solve', key s)")
parser.add_argument("--focal-mm", type=float, default=0.0,
                    help="focal length of the lens / telescope in mm, for the plate-scale hint "
                         "of the live solve (default: the station's effective focal length, "
                         "[observer] focal_length_mm; none there: blind solve)")
parser.add_argument("--pixel-um", type=float, default=None,
                    help="pixel pitch in um (default: from the sensor, e.g. IMX178 2.4)")
parser.add_argument("--observer", default="", help="observer name for the file header")
parser.add_argument("--telescope", default="", help="telescope for the file header")
parser.add_argument("--pysyzygos", default=None, metavar="URL",
                    help="PySyzygos server for the Favorites button, e.g. http://home:8080 "
                         "(default [pysyzygos_server] url in the config; token: its token or "
                         "$PYSYZYGOS_TOKEN)")


def hardware_name():
    """The computer, for the file header.

    Returns:
        str: the board's model (Raspberry Pi: from the device tree), else the host name.
    """
    try:
        with open("/proc/device-tree/model") as f:
            return f.read().strip("\0\n ")
    except OSError:
        return socket.gethostname()


def gps_frame_info(gps):
    """Per-frame GPS fields of a GPS-stamped frame (RAVF: satellites, fix, almanac).

    Args:
        gps (Gps | None): the GPS; None: none connected.

    Returns:
        dict: satellites (used), fix (RAVF fix status) and almanac (0: leap seconds certain, 1: not).
    """
    if gps is None or not gps.has_fix():
        return {"satellites": gps.sats_used if gps else 0, "fix": ravf_writer.FIX_NONE,
                "almanac": 1}
    # almanac 0: leap seconds certain (NAV-TIMEUTC validUTC)
    return {"satellites": gps.sats_used, "fix": ravf_writer.FIX_TIME_POSITION,
            "almanac": 0 if gps.utc_valid else 1}


def main(argv=None):
    """Command line of the camera app: open the camera and GPS, run the window, shut down in order.

    Args:
        argv (list[str] | None): arguments; None: sys.argv.

    Raises:
        SystemExit: bad arguments, or no camera matches.
    """
    args = parser.parse_args(argv)
    # the data's base folder: --record-dir, else [paths] data_root, else ~/PyStarLightData
    args.record_dir = os.path.expanduser(args.record_dir or (localconfig.section("paths") or {}).get(
        "data_root") or datadirs.DEFAULT_ROOT)
    if args.repair:
        repair_main(args.repair)
        return
    if args.gps_rate_alias:
        args.trigger, args.gps_rate = "gps", args.gps_rate_alias

    cams = find_cameras()
    for i, c in enumerate(cams):
        print(f"[{i}] {c['vendor']} {c['model']}  serial {c['serial']}  id '{c['id']}'")
    if args.list:
        return
    cam_info = select_camera(cams, args.camera)
    if cam_info.get("backend") == "v4l2":
        cam_info.update(std=args.video_std, input=args.video_input,
                        size=tuple(int(v) for v in args.video_size.lower().split("x"))
                        if args.video_size else None)
        if args.trigger != "off":
            print(f"{cam_info['model']}: a video device cannot be triggered; free run "
                  "(time stamps: driver + Pi clock)")
            args.trigger = "off"

    session = gps = None
    try:
        camera = open_camera(cam_info)
        print(f"Connected to: {camera.get_model_name()} ({camera.get_vendor_name()})")
        session = s = CameraSession(camera, args.buffers, args.trigger_edge, args.trigger_delay)

        # ---- GPS ----
        if args.gps_port.lower() != "none":
            try:
                gps = gps_ublox.Gps(args.gps_port, args.gps_baud)
                if args.gps_pulse_ms:
                    gps.pulse_len_us = round(args.gps_pulse_ms * 1000)
                print(f"GPS on {args.gps_port}")
            except Exception as e:
                print(f"No GPS ({e})")
        s.gps = gps

        def layout_site():
            """(lat, lon) for the night's sunset: the GPS fix, else [observer]."""
            meta = station_header.site_meta(gps, localconfig.section("observer"))
            if meta.get("latitude") is None or meta.get("longitude") is None:
                return None
            return meta["latitude"], meta["longitude"]
        # <root>/<night>/<target>/ (capture/datadirs.py); the window's Folder field changes the root
        s.layout = datadirs.DataLayout(args.record_dir, site=layout_site)
        # the Pi clock from GPS UTC (no NTP in the field); [camera] set_system_clock
        cam_cfg = localconfig.section("camera")
        s.sysclock = sysclock.SystemClock(float(cam_cfg.get("system_clock_tolerance_ms", 20.0)),
                                          bool(cam_cfg.get("set_system_clock", True)))
        s.compass = gps_ublox.Compass.find()
        if s.compass is not None:
            print(f"Compass: {s.compass.kind}")

        # ---- camera settings, trigger, stream ----
        roi = tuple(int(v) for v in args.roi.split(",")) if args.roi else None
        s.configure(args.format, args.bits, roi, args.fps, args.exposure, args.gain,
                    args.max_exposure)
        s.apply_trigger("free" if args.trigger == "off" else args.trigger)
        if camera.kind == "aravis":
            camera.set_usb(args.usb_mode, args.bandwidth)   # before the stream is created
        if s.is_asi:
            if args.asi_bandwidth is not None:
                camera.set_usb_bandwidth(args.asi_bandwidth)
            if args.asi_high_speed is not None:
                camera.set_high_speed(args.asi_high_speed == "on")
            print(f"ASI: {camera.describe()}")

        s.controller = Controller(camera, s.apply_trigger, s.reconfigure,
                                  s.recover if s.is_veye else None)
        # files start with the model name; a video device's ("USB Video: USB Video") made safe
        file_name = (file_tag(camera.get_model_name()) if s.is_v4l2
                     else camera.get_model_name().replace(" ", "_"))
        s.controller.start()

        def header_info():
            """Metadata for a new recording (taken when it starts)."""
            stamper = s.grabber.stamper
            gps_stamped = stamper is not None and stamper.anchored
            gps_utc = gps_stamped and stamper.clock is not None
            bits = format_bits(s.pixel_format)
            info = {
                "instrument": camera.get_model_name(),
                "vendor": camera.get_vendor_name(),
                "serial": cam_info.get("serial", ""),
                "sensor": camera.get_model_name().split("-")[-1] if s.is_veye else "",
                "pixel_um": s.pixel_um,
                "timestamp_row": ("exposure start (global shutter: all rows)"
                                  if s.is_veye and s.timing.global_shutter
                                  else "exposure start of image row 0"),
                "pixel_format": s.pixel_format,
                "hardware": hardware_name(),
                "gain_db": s.controller.gain_db,
                "exposure_ns": 0 if s.exposure_fixed() else s.controller.exposure_us * 1000,
                "roi_x": s.region[0], "roi_y": s.region[1],
                "trigger": f"GPS timepulse {rate_str(stamper.rate)}" if gps_stamped
                           else "free run / external",
                "trigger_delay_ns": s.trigger_delay_ns() if gps_stamped else 0,
                "timestamp_source": ("GPS trigger pulse, GPS UTC" if gps_utc else
                                     "GPS trigger pulse, Pi clock (NTP)" if gps_stamped else
                                     "V4L2 driver time of the frame's transfer, Pi clock (NTP); "
                                     "not the exposure: an embedded time code (VTI) or GPS LED "
                                     "flashes in the image give the true time" if s.is_v4l2 else
                                     "Pi clock (NTP) when the frame had arrived over USB, minus the "
                                     "exposure (ZWO ASI SDK, free run; readout and transfer time not "
                                     "known)" if s.is_asi else
                                     "Pi clock (NTP)"),
                # measured on the IMX178 at 12 bit to ~0.1 ms; NTP ~1 ms; a video device:
                # transfer latency unknown, at least a frame; ASI: readout + USB transfer,
                # some ms to a frame (taken as 20 ms); else unknown
                "timing_accuracy_ns": (100_000 if gps_stamped and s.is_veye
                                       and s.timing.calibrated(bits) else
                                       5_000_000 if gps_stamped else
                                       int(camera.frame_period_ns() or 40e6) if s.is_v4l2 else
                                       20_000_000 if s.is_asi else
                                       2_000_000),
                "row_time_ns": s.timing.line(bits) if s.is_veye else 0,
                # every backend stamps the exposure start (worked out from the pulse, the frame
                # start or the arrival); a video device without an exposure control: unknown
                "timestamp_reference": "unknown" if s.exposure_fixed() else "start",
            }
            if s.is_v4l2:
                src = camera.describe_input()
                info["timestamp_row"] = (("frame transfer start (driver)" if s.stream.ts_soe
                                          else "frame transfer end (driver)")
                                         + (", as it is (exposure unknown)" if s.exposure_fixed()
                                            else ", minus the exposure"))
                info["comment"] = (f"video device {camera.device} ({camera.driver}, "
                                   f"{camera.pixel_format}{', ' + src if src else ''})")
            if s.is_asi:
                info["timestamp_row"] = "frame arrival (Pi clock), minus the exposure"
                info["comment"] = camera.describe()
            if camera.kind == "sim":
                info["comment"] = camera.describe()            # SIMULATED, never a real recording
            # station and equipment from the config's [observer]; the site from the GPS only
            # with a fix (else the config's, marked SITE-SOURCE "config")
            observer = localconfig.section("observer")
            info.update(station_header.station_meta(observer))
            info.update(station_header.site_meta(gps, observer))
            info["software_version"] = localconfig.software_version()
            return info

        s.recorder = Recorder(
            s.decode_raw, lambda: (s.width, s.height, s.decode.depth),     # follow a new ROI
            args.record_dir, name=file_name,
            fmt=args.record_format, header_info=header_info)
        s.recorder.text.update(observer=args.observer, telescope=args.telescope)
        if gps is not None:             # start / stop times on GPS UTC once anchored
            s.recorder.now = lambda: utc_now_ns(gps.clock)
        s.grabber = Grabber(None, camera.success, s.recorder)
        s.grabber.exposure_start = s.exposure_start

        def frame_info():
            info = {"exposure_ns": 0 if s.exposure_fixed() else int(s.controller.exposure_us * 1000)}
            if s.grabber.pulse_ns is not None:        # this frame is pulse-stamped
                info.update(gps_frame_info(gps))
            return info

        s.grabber.frame_info = frame_info
        slipguard.install(s, args.slip_guard)      # slipguard (temporary)

        s.pixel_um = args.pixel_um or s.pixel_um or pixel_um(camera.get_model_name())
        # the plate-scale hint of the live solve: --focal-mm, else the station's effective focal
        # length ([observer], as every recording says); the GUI changes it
        s.focal_mm = args.focal_mm or station_header.optics_mm(localconfig.section("observer"))[1]

        def stack_info():
            """FITS header values for a new stack (taken when it starts)."""
            info = {"instrument": f"{camera.get_vendor_name()} {camera.get_model_name()}",
                    "depth": s.decode.depth, "gain_db": s.controller.gain_db,
                    "roi_x": s.region[0], "roi_y": s.region[1],
                    "pixel_um": s.pixel_um, "focal_mm": s.focal_mm}
            if gps is not None and gps.has_fix() and gps.lat is not None:
                info.update(latitude=gps.lat, longitude=gps.lon, altitude=gps.alt or 0.0)
            return info

        s.stacker = LiveStacker(s.decode_raw, args.record_dir,
                                file_name, stack_info)
        s.grabber.stacker = s.stacker
        # star lock (guider.py, the GUI's Star lock panel): config [lock]
        s.locker = LockThread(StarLock(Settings(**localconfig.section("lock")),
                                       full_scale=s.decode.max_value), s.decode_raw)
        s.grabber.locker = s.locker
        s.focus = FocusMeter(s.decode_raw, full_scale=s.decode.max_value)   # Focuser window
        s.grabber.focus = s.focus
        # the Polar alignment window's star, followed while the knobs move it (polar_gui.py)
        s.polar = FocusMeter(s.decode_raw, full_scale=s.decode.max_value, r=POLAR_BOX, follow=POLAR_BOX)
        s.grabber.polar = s.polar

        # the GUI's imports (Qt: ~1 s) before streaming, so they don't starve the grabber
        from .gui import MainWindow
        from .qt import API, QtCore, QtWidgets, exec_app, fix_cv2_qt_env
        fix_cv2_qt_env()
        s.grabber.stream = s.create_stream()
        # the trigger mode once more, now that the pipeline exists (as a GPS toggle does it): a
        # VEYE quit while GPS-triggered then started without frames until GPS was toggled
        s.apply_trigger("free" if args.trigger == "off" else args.trigger)
        s.grabber.start()                   # before the frames come, as the buffers are few
        s.start_acquisition()
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        print(f"Qt: {API}")
        # Ctrl+C in the terminal; posted, so that it also works before exec_() runs
        signal.signal(signal.SIGINT, lambda *_: QtCore.QTimer.singleShot(0, app.quit))
        win = MainWindow(s, args)
        if args.record_start:
            win.on_record_button()          # armed from the command line
        win.show()
        print("Streaming. Keys: e/E exposure, g/G gain, d/D gamma, r record, "
              + ("t trigger, " if args.trigger == "sw" else "") + "q quit.")
        exec_app(app)

    finally:
        print("\nShutting down stream safely...")
        if session is not None:
            if session.grabber is not None and session.grabber.is_alive():
                session.grabber.running = False
                session.grabber.join(timeout=2)
            if session.recorder is not None:
                session.recorder.close()    # finishes the file (RAVF index, SER trailer)
            if session.stacker is not None:
                session.stacker.close()
            if session.locker is not None:
                session.locker.close()
            if session.focus is not None:
                session.focus.close()
            if getattr(session, "polar", None) is not None:
                session.polar.close()
            if session.controller is not None and session.controller.is_alive():
                session.controller.stop()
                session.controller.join(timeout=2)
            session.stop()
        if gps is not None:
            gps.close()                     # back to the GPS' default 1 Hz PPS


if __name__ == "__main__":
    main()
