"""Background threads between camera and GUI.

  - Grabber:    pops buffers from the stream and keeps only the newest one, undecoded
                (older ones are recycled straight back to the camera); stamps and hands
                every frame to the recorder while recording.
  - Controller: applies exposure/gain/trigger changes to the camera in the background, so
                the GUI never blocks on slow register access or stream restarts.
"""
import collections
import threading
import time

from .cameras import try_call
from .slipguard import buffer_rows  # slipguard

DAY_NS = 86_400 * 10**9


def host_stamp(ts_ns, mono_ns=None):
    """A buffer's host time stamp -> (Pi clock ns, CLOCK_MONOTONIC ns or None).

    Aravis stamps buffers on the real-time clock up to 0.8.36, on CLOCK_MONOTONIC from 0.8.37 and
    0.9.3 ("all: use monotonic time"): a monotonic stamp is years before any UTC start time, so an
    armed recording never started (seen with 0.8.37 on Debian). A stamp near neither clock is
    passed through.

    Args:
        ts_ns (int): the buffer's time stamp, ns on either clock.
        mono_ns (int | None): its CLOCK_MONOTONIC stamp where the backend has it, ns.

    Returns:
        tuple[int, int | None]: (Pi clock, CLOCK_MONOTONIC) in ns.
    """
    real = time.time_ns()
    if abs(ts_ns - real) < DAY_NS:
        return ts_ns, mono_ns
    mono = time.monotonic_ns()
    if abs(ts_ns - mono) < DAY_NS:
        return ts_ns + (real - mono), ts_ns if mono_ns is None else mono_ns
    return ts_ns, mono_ns

class Grabber(threading.Thread):
    """Pops frames from the stream and holds on to only the newest *undecoded* buffer.

    No pixel work happens here: at 160 fps, decoding every frame in this thread would
    hog Python's GIL and starve the GUI. The main thread decodes only what it displays.
    """

    def __init__(self, stream, success, recorder=None):
        """Prepare the thread; start() begins taking frames.

        Args:
            stream (Stream | None): the camera's stream; None: set before start().
            success (object): the backend's buffer status of a complete frame.
            recorder (Recorder | None): gets the frames while recording.
        """
        super().__init__(daemon=True)
        self.stream = stream
        self.recorder = recorder    # gets a raw copy of every frame while recording
        self.stacker = None         # LiveStacker: gets a raw copy of a frame when it is free
        self.locker = None          # guider.LockThread (star lock): the same, when it is free
        self.focus = None           # focus.FocusMeter (Focuser window): the same
        self.polar = None           # focus.FocusMeter following a star (Polar alignment window)
        # Count frames missing from gaps in the frame timing too: the Pi's CSI-2 receiver
        # drops frames without a sequence gap when no buffer is free. frame_period_ns():
        # expected spacing when free-running (None: don't check, e.g. triggered).
        self.frame_period_ns = None
        # PulseStamper while GPS-triggered (None: free run etc.); the recorder then starts
        # and stops by pulse time (by the Pi clock while the stamper returns no pulse)
        self.stamper = None
        # exposure_start(frame_ns, pulse_ns or None) -> row-0 exposure start (UTC ns), the
        # time stamp written to the recording
        self.exposure_start = lambda frame_ns, pulse_ns: frame_ns
        # frame_info() -> dict of per-frame values for the recording (exposure, GPS status)
        self.frame_info = dict
        self.exp_ns = None          # exposure start of the newest frame
        self.pulse_ns = None        # its trigger pulse (GPS)
        self.success = success      # buffer status of a complete frame for this backend
        self.lock = threading.Lock()
        self.latest = None          # (buffer, frame_id, stamp_ns) not yet taken by the GUI
        self.dropped = 0            # frame-ID gaps (frames lost before reaching us)
        self.missed = 0             # GPS pulses without a frame
        self.bad = {}               # non-SUCCESS buffer statuses -> count
        self.cam_fps = 0.0
        self.intervals = collections.deque(maxlen=200)  # frame-start spacing (ns), recent frames
        self.running = True
        self.last_ok = time.monotonic()
        self.paused = False         # pause(): the stream is about to be replaced
        self.parked = False         # ... and this thread has let go of it
        self.generation = 0         # +1 per new stream (frame IDs and timing restart)
        # slipguard (temporary, VEYE IMX265 word slips): slipguard.install() sets the factory
        self.slipguard_factory = None   # () -> SlipGuard for the current stream
        self.on_slip = None             # called on every slipped frame (rate-limits itself)
        self.slipped = 0                # frames left out: camera word slip
        self.slip_events = 0            # aligned -> slipped transitions

    def pause(self):
        """Stop using the stream (before it is replaced); returns once this thread is idle."""
        self.paused = True
        t = time.monotonic() + 2.0
        while not self.parked and time.monotonic() < t:
            time.sleep(0.005)

    def resume(self, stream):
        """Go on with a new stream after pause().

        Args:
            stream (Stream): the new stream.
        """
        self.stream = stream
        self.generation += 1
        self.paused = False

    def run(self):
        """Thread: take, stamp and hand on frames until running is False."""
        last_id = None
        last_ns, last_starts = None, None
        last_stamper, last_pulse = None, None
        last_gen = self.generation
        guard, guard_key, in_slip = None, None, False    # slipguard
        t0, n = time.monotonic(), 0
        while self.running:
            if self.paused:
                self.parked = True
                time.sleep(0.01)
                continue
            self.parked = False
            if self.generation != last_gen:     # new stream: nothing to compare with
                last_gen = self.generation
                last_id = last_ns = last_starts = last_stamper = last_pulse = None
                self.intervals.clear()
            buf = self.stream.timeout_pop_buffer(200_000)  # short timeout -> quick shutdown
            dt = time.monotonic() - t0
            if dt >= 1.0:
                self.cam_fps, t0, n = n / dt, time.monotonic(), 0
            if buf is None:
                continue
            status = buf.get_status()
            if status != self.success:
                name = getattr(status, "value_nick", str(status))
                self.bad[name] = self.bad.get(name, 0) + 1
                if self.bad[name] in (1, 10, 100) or self.bad[name] % 1000 == 0:
                    print(f"Frame not complete: status '{name}' x{self.bad[name]}")
                self.stream.push_buffer(buf)
                continue
            self.last_ok = time.monotonic()
            fid = buf.get_frame_id()
            if last_id is not None and fid > last_id + 1:
                self.dropped += fid - last_id - 1
            last_id = fid
            frame_ns, mono_ns = host_stamp(buf.get_system_timestamp(), getattr(buf, "mono_ns", None))
            starts = getattr(self.stream, "starts", 0)
            if self.frame_period_ns is not None:
                if last_ns is not None and starts == last_starts:   # not across a restart
                    period = self.frame_period_ns()
                    dt = frame_ns - last_ns
                    if dt > 1.5 * period:
                        self.dropped += round(dt / period) - 1
            if last_ns is not None and starts == last_starts:
                self.intervals.append(frame_ns - last_ns)
            elif starts != last_starts:
                self.intervals.clear()          # restarted: old spacing no longer applies
            last_ns, last_starts = frame_ns, starts
            stamper = self.stamper
            pulse = None
            if stamper is not None:
                # the driver's CLOCK_MONOTONIC stamp where the backend has it: no Pi-clock round trip
                pulse = stamper(frame_ns, mono_ns)   # None: not anchored yet
                if (stamper is last_stamper and last_pulse is not None and pulse is not None
                        and stamper.settled):   # not while the rate changes
                    gap = pulse - last_pulse
                    if gap > (stamper.stride + 0.5) * stamper.period_ns:
                        self.missed += round(gap / stamper.period_ns) - stamper.stride
                last_stamper, last_pulse = stamper, pulse
            exp_ns = self.exposure_start(frame_ns, pulse)
            self.exp_ns, self.pulse_ns = exp_ns, pulse
            sel_ns = exp_ns if pulse is None else pulse     # what start/stop times refer to
            if self.slipguard_factory is not None:      # slipguard: a new stream starts aligned
                if guard_key != (self.generation, starts):
                    guard_key, guard, in_slip = (self.generation, starts), self.slipguard_factory(), False
                if guard.check_rows(buffer_rows(buf, guard.height)):
                    self.slipped += 1
                    if not in_slip:
                        self.slip_events += 1
                    in_slip = True
                    self.stream.push_buffer(buf)        # not recorded, stacked or shown
                    if self.on_slip is not None:
                        self.on_slip()
                    n += 1
                    continue
                in_slip = False
            if self.recorder is not None:
                if self.recorder.wants(sel_ns):
                    self.recorder.put(buf.get_data(), fid, sel_ns, exp_ns, self.frame_info())
            stacker = self.stacker
            if stacker is not None and stacker.wants():
                stacker.put(buf.get_data(), exp_ns, self.frame_info())
            locker = self.locker
            if locker is not None and locker.wants():
                locker.put(buf.get_data(), exp_ns)
            focus = self.focus
            if focus is not None and focus.wants():
                focus.put(buf.get_data(), exp_ns)
            polar = self.polar
            if polar is not None and polar.wants():
                polar.put(buf.get_data(), exp_ns)
            with self.lock:
                old, self.latest = self.latest, (buf, fid, exp_ns)
            if old is not None:                 # GUI didn't want it in time -> recycle
                self.stream.push_buffer(old[0])
            n += 1

    def take(self):
        """Hand the newest buffer to the caller, who must push it back to the stream.

        Returns:
            tuple[Buffer, int, int] | None: (buffer, frame number, exposure start as UTC in ns); None
                when there is no new one.
        """
        with self.lock:
            item, self.latest = self.latest, None
        return item


class Controller(threading.Thread):
    """Applies camera settings off the GUI thread; only the newest request per key is sent."""

    def __init__(self, camera, apply_trigger, reconfigure, recover=None):
        """Prepare the thread and read the camera's exposure and gain.

        Args:
            camera (AravisCamera | Camera): the open camera.
            apply_trigger (callable): mode -> None, configures the trigger
                (CameraSession.apply_trigger).
            reconfigure (callable): (region, pixel_format) -> None, rebuilds the stream
                (CameraSession.reconfigure).
            recover (callable | None): () -> bool, reboots a hung camera (CameraSession.recover); None:
                not possible.
        """
        super().__init__(daemon=True)
        self.camera = camera
        self.apply_trigger = apply_trigger  # mode -> configures the camera (not acquiring)
        self.recover = recover              # () -> camera rebooted and set up again (VEYE hang)
        # reconfigure(region=(x, y, w, h) or None, pixel_format=name or None): rebuilds the stream
        self.reconfigure = reconfigure
        self.reconfigs = 0                  # +1 per rebuilt stream (the GUI follows)
        self.cond = threading.Condition()
        self.pending = {}
        self.running = True
        self.restarts = 0
        self.busy = False
        # cached values actually applied by the camera (read back after each change)
        self.exposure_us = camera.get_exposure_time()
        self.gain_db = camera.get_gain()

    def request(self, key, value):
        """Ask for a setting; it replaces a request for the same key that still waits.

        Args:
            key (str): 'exposure', 'gain', 'delay', 'trigger', 'reconfigure', 'recover' or 'restart'.
            value (object): exposure in us, gain in dB, trigger delay in us, trigger mode, dict of
                region and / or pixel_format (merged with a waiting one); recover and restart: any
                value.
        """
        with self.cond:
            if key == "reconfigure" and key in self.pending:    # region and format both
                value = {**self.pending[key], **value}
            self.pending[key] = value
            self.cond.notify()

    def run(self):
        """Thread: apply the requests as they come, until stop(); errors are printed."""
        while self.running:
            with self.cond:
                while not self.pending and self.running:
                    self.cond.wait(0.5)
                todo, self.pending = self.pending, {}
                self.busy = bool(todo)
            try:
                if "reconfigure" in todo:
                    self.reconfigure(**todo["reconfigure"])
                    self.reconfigs += 1
                if "recover" in todo and self.recover is not None:
                    self.recover()
                    self.reconfigs += 1             # the GUI follows a new stream
                    self.restarts += 1
                if "trigger" in todo and "recover" not in todo:
                    print(f"Trigger mode: {todo['trigger']}")
                    self.camera.stop_acquisition()
                    self.apply_trigger(todo["trigger"])
                    self.camera.start_acquisition()
                if "delay" in todo:
                    # the camera ignores the delay register while acquiring
                    self.camera.stop_acquisition()
                    us = todo["delay"]
                    try_call(lambda us=us: self.camera.set_float("TriggerDelay", us))
                    self.camera.start_acquisition()
                if "exposure" in todo:
                    self.camera.set_exposure_time(todo["exposure"])
                    self.exposure_us = self.camera.get_exposure_time()
                if "gain" in todo:
                    self.camera.set_gain(todo["gain"])
                    self.gain_db = self.camera.get_gain()
                if "restart" in todo:
                    print("Restarting acquisition...")
                    self.camera.stop_acquisition()
                    self.camera.start_acquisition()
                    self.restarts += 1
            except Exception as e:
                print(f"Camera setting failed: {e}")
            self.busy = False

    def stop(self):
        """End the thread (after the change it is working on)."""
        self.running = False
        with self.cond:
            self.cond.notify()
