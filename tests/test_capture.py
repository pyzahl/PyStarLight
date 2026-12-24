"""Capture recording formats: RAVF / SER writers, crash recovery, repair, recorder thread."""
import calendar
import os
import shutil
import struct
import time

import numpy as np
import pytest

from pystarlight import movie
from pystarlight.capture import ravf_writer, recorder, ser_writer, timing
from pystarlight.capture.timing import GpsClock, PulseStamper, exposure_start

T0 = 1_792_000_000 * 10**9 + 123_456_000        # a UTC time in 2026, Unix ns
W, H = 40, 24


def frames(n, depth=12):
    rng = np.random.default_rng(1)
    return [rng.integers(0, 2**depth, (H, W), dtype=np.uint16) for _ in range(n)]


def record(writer_cls, path, imgs, close=True):
    w = writer_cls(str(path), W, H, 12, {"observer": "Tester", "instrument": "Cam",
                                         "telescope": "Scope", "gain_db": 6.0})
    for i, img in enumerate(imgs):
        w.write(img, T0 + i * 100_000_000, {"frame_id": 10 + i, "exposure_ns": 20_000_000,
                                            "satellites": 9, "fix": 3, "almanac": 0})
    if close:
        w.close()
    else:
        w.sync()
    return w


def check(reader, imgs):
    assert len(reader) == len(imgs)
    for i, img in enumerate(imgs):
        fr = reader.read(i)
        np.testing.assert_array_equal(fr.image, img)
        assert fr.time.startswith(f"17:46:40.{123 + 100 * i:03d}")


# ---------------------------------------------------------------------------
# RAVF
# ---------------------------------------------------------------------------
def test_ravf_matches_ravf_package(tmp_path):
    ravf = pytest.importorskip("ravf")
    imgs = frames(5)
    path = tmp_path / "a.ravf"
    record(ravf_writer.RavfWriter, path, imgs)
    with open(path, "rb") as fh:
        r = ravf.RavfReader(fh)
        assert r.frame_count() == 5
        assert r.metadata_value("OBSERVER").txt == "Tester"
        assert r.metadata_value("IMAGE-BIT-DEPTH") == 12
        assert r.metadata_value("FRAMES-COUNT") == 5
        assert [ravf_writer.ravf_to_unix(t) for t in r.timestamps()] == \
            [T0 + i * 100_000_000 for i in range(5)]
        err, image, info, status = r.getPymovieMainImageAndStatusData(fh, 3)
        np.testing.assert_array_equal(image, imgs[3])
        assert status["sequence"] == 3 and status["satellites"] == 9
        assert status["satellite_fix_status"] == 3 and status["exposure_duration"] == 20_000_000
    rd = movie.open_movie(path)
    assert not rd.recovered
    check(rd, imgs)
    assert rd.read(0).time.startswith("17:46:40.123")    # 1_792_000_000 s = 17:46:40 UTC


def test_ravf_unfinished_is_read_and_repaired(tmp_path):
    ravf = pytest.importorskip("ravf")
    imgs = frames(6)
    live = tmp_path / "live.ravf"
    w = record(ravf_writer.RavfWriter, live, imgs, close=False)     # "crash": never closed
    crashed = tmp_path / "crashed.ravf"
    data = live.read_bytes()
    crashed.write_bytes(data[:len(data) - 100])                    # last frame cut short
    w.close()

    with pytest.warns(UserWarning, match="unfinished"):
        rd = movie.open_movie(crashed)
    assert rd.recovered
    check(rd, imgs[:5])
    rd.close()
    size = crashed.stat().st_size                       # reading left the file alone
    assert "repaired, 5 frames" in recorder.repair(str(crashed))
    assert crashed.stat().st_size < size + 4 + 16 * 5 + 1
    with open(crashed, "rb") as fh:
        r = ravf.RavfReader(fh)
        assert r.frame_count() == 5 and r.metadata_value("FRAMES-COUNT") == 5
    check(movie.open_movie(crashed), imgs[:5])
    assert "complete" in recorder.repair(str(crashed))


def test_ravf_no_frames(tmp_path):
    path = tmp_path / "empty.ravf"
    w = ravf_writer.RavfWriter(str(path), W, H, 12, {})
    w.sync()
    assert "repaired, 0 frames" in recorder.repair(str(path))
    w.close()


# ---------------------------------------------------------------------------
# SER
# ---------------------------------------------------------------------------
def test_ser_complete(tmp_path):
    imgs = frames(4)
    path = tmp_path / "a.ser"
    record(ser_writer.SerWriter, path, imgs)
    assert not os.path.exists(str(path) + ".times")
    rd = movie.open_movie(path)
    assert not rd.recovered and rd.metadata["NumTimestamps"] == 4
    check(rd, imgs)
    assert rd.read(1).time.startswith("17:46:40.223")
    assert "complete, 4 frames" in recorder.repair(str(path))


def test_ser_records_the_bayer_pattern(tmp_path):
    """A colour camera's SER says its Bayer pattern (ColorID), also after a repair; mono: 0."""
    import struct
    imgs = frames(2)
    for fmt, cid in (("BayerBG16", 11), ("BayerRG8", 8), ("Mono16", 0)):
        path = tmp_path / f"{fmt}.ser"
        w = ser_writer.SerWriter(str(path), W, H, 12, {"pixel_format": fmt})
        for i, img in enumerate(imgs):
            w.write(img, T0 + i * 100_000_000)
        w.sync()
        assert struct.unpack_from("<i", path.read_bytes(), 18)[0] == cid       # while recording
        cut = tmp_path / f"cut-{fmt}.ser"
        cut.write_bytes(path.read_bytes())
        shutil.copy(str(path) + ".times", str(cut) + ".times")
        w.close()
        assert movie.open_movie(path).color_id == cid
        ser_writer.repair(str(cut))
        assert struct.unpack_from("<i", cut.read_bytes(), 18)[0] == cid       # kept by repair


def test_ser_unfinished_keeps_timestamps(tmp_path, capsys):
    imgs = frames(5)
    live = tmp_path / "live.ser"
    w = record(ser_writer.SerWriter, live, imgs, close=False)
    crashed = tmp_path / "crashed.ser"
    data = live.read_bytes()
    crashed.write_bytes(data[:len(data) - 10])                     # last frame cut short
    shutil.copy(str(live) + ".times", str(crashed) + ".times")
    w.close()

    with pytest.warns(UserWarning, match="unfinished"):
        rd = movie.open_movie(crashed)
    check(rd, imgs[:4])
    assert rd.read(3).time.startswith("17:46:40.423")
    del rd
    recorder.main([str(crashed) + ".times"])            # the sidecar names its SER file
    assert "repaired, 4 frames" in capsys.readouterr().out
    assert not os.path.exists(str(crashed) + ".times")
    rd = movie.open_movie(crashed)
    assert not rd.recovered and rd.metadata["NumTimestamps"] == 4
    check(rd, imgs[:4])


# ---------------------------------------------------------------------------
# Recorder thread
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("fmt", ["ravf", "ser"])
def test_recorder_writes_frames(tmp_path, fmt):
    imgs = frames(8)
    rec = recorder.Recorder(lambda raw: np.frombuffer(raw, "<u2").reshape(H, W),
                            lambda: (W, H, 12), str(tmp_path), "cam", fmt=fmt)
    rec.tag = "UCAC4 634-113397"                # the target, before the time stamp
    rec.arm(start_ns=T0, max_frames=6)
    for i, img in enumerate(imgs):
        if rec.wants(T0 + i):
            rec.put(img.tobytes(), i, T0 + i, T0 + i * 100_000_000, {"exposure_ns": 1000})
    deadline = time.monotonic() + 5
    while rec.frames < 6 and time.monotonic() < deadline:
        time.sleep(0.01)
    rec.close()
    assert rec.state == "idle" and rec.last_frames == 6
    assert rec.last_path.endswith("." + fmt)
    assert os.path.basename(rec.last_path).startswith("cam_UCAC4-634-113397_20")
    check(movie.open_movie(rec.last_path), imgs[:6])


def test_file_tag():
    assert recorder.file_tag("Gaia DR3 1963716673315870848") == "Gaia-DR3-1963716673315870848"
    assert recorder.file_tag(" (2) Pallas / TYC 1-2-3 ") == "2-Pallas-TYC-1-2-3"
    assert recorder.file_tag("") == "" and recorder.file_tag(None) == ""


# ---------------------------------------------------------------------------
# Timing
# ---------------------------------------------------------------------------
def test_pulse_stamper_and_exposure_start():
    st = PulseStamper("10", lag_ns=33_000_000)
    pulse = 1_792_000_000 * 10**9 + 300_000_000
    assert st(pulse + 34_000_000) == pulse
    # VEYE GPS: pulse + 0.9967 x delay + (period - exposure) + 0.51 ms
    assert exposure_start(0, pulse, 8000, 1000, True, 30_120_000) == \
        pulse + 996_700 + 30_120_000 - 8_000_000 + 510_000
    assert exposure_start(pulse, None, 8000, None, False) == pulse - 8_000_000


def test_sensor_timing_profiles():
    from pystarlight.capture.timing import (
        IMX178,
        SONY_GLOBAL,
        onset_delay_us,
        pulses_per_frame,
        sensor_timing,
    )
    assert sensor_timing("MV-MIPI-IMX178M") is IMX178
    assert sensor_timing("MV-MIPI-IMX265M") is SONY_GLOBAL
    other = sensor_timing("MV-MIPI-SC130M")
    assert not other.calibrated(12) and not other.global_shutter
    pulse = 1_792_000_000 * 10**9
    # IMX178 unchanged: busy 2 periods + 3 ms (full frame: 15 fps with no delay, not 20)
    assert pulses_per_frame(15, 30_120_000, 0) == 1
    assert pulses_per_frame(20, 30_120_000, 0) == 2
    # Sony global shutter: exposure starts at the trigger, all rows; readout overlaps the next
    # exposure, so ~video rate (55 fps full frame: 18.2 ms)
    g = SONY_GLOBAL
    assert g.line(12) == 0
    assert exposure_start(0, pulse, 8000, 1000, True, 18_200_000, g) == pulse + 1_000_000
    assert g.frame_lag_ns(18_200_000, 8_000_000, 0) == 9_000_000
    assert pulses_per_frame(50, 18_200_000, 0, g) == 1
    # y-trigger: pulse in the middle of the exposure, whatever the row
    assert onset_delay_us(500, 10, 18_200_000, 8_000_000, 0, g) == pytest.approx(96_000)


S0 = 1_792_000_000 * 10**9       # a whole UTC second (ns)
TRUE_OFF = S0 - 5_000 * 10**9    # UTC - CLOCK_MONOTONIC (the truth)
LAG = 33_000_000                 # pulse -> frame start
BURST = 80_000_000               # epoch -> start of the GPS message burst


def anchored_stamper(monkeypatch, pi_error_ns=400_000_000):
    """A 1 Hz stamper with a GpsClock, anchored on 4 seconds of pulses and GPS labels. The Pi
    clock is off by pi_error_ns: GPS stamps must not depend on it."""
    monkeypatch.setattr(timing, "pi_minus_mono_ns", lambda: TRUE_OFF + pi_error_ns)
    clock = GpsClock()
    st = PulseStamper(1, LAG, clock)
    out = []
    for k in range(4):
        pulse_mono = S0 + k * 10**9 - TRUE_OFF
        out.append(st(pulse_mono + LAG + 50_000 + TRUE_OFF + pi_error_ns))
        clock.label(pulse_mono + BURST, S0 + k * 10**9 + 1234)
    return st, clock, out


def test_gps_clock_anchors_without_pi_clock(monkeypatch):
    st, clock, out = anchored_stamper(monkeypatch)
    assert out[:3] == [None, None, None]       # 3 labelled seconds before anchoring
    assert clock.anchored and not clock.suspect
    assert out[3] == S0 + 3 * 10**9
    assert abs(clock.burst_lag_ns - BURST) < 100_000
    frame = S0 + 4 * 10**9 - TRUE_OFF + LAG + TRUE_OFF + 400_000_000
    assert st(frame) == S0 + 4 * 10**9


def test_gps_clock_needs_consistent_seconds(monkeypatch):
    monkeypatch.setattr(timing, "pi_minus_mono_ns", lambda: TRUE_OFF)
    clock = GpsClock()
    st = PulseStamper(1, LAG, clock)
    for k in range(4):                          # GPS seconds skip: no anchoring
        pulse_mono = S0 + k * 10**9 - TRUE_OFF
        st(pulse_mono + LAG + TRUE_OFF)
        clock.label(pulse_mono + BURST, S0 + 2 * k * 10**9)
    assert not clock.anchored
    clock.reset()
    for k in range(4):                          # bursts too late after the pulse: no anchoring
        pulse_mono = S0 + k * 10**9 - TRUE_OFF
        st(pulse_mono + LAG + TRUE_OFF)
        clock.label(pulse_mono + 700_000_000, S0 + k * 10**9)
    assert not clock.anchored


def test_gps_clock_anchors_on_every_other_pulse(monkeypatch):
    monkeypatch.setattr(timing, "pi_minus_mono_ns", lambda: TRUE_OFF)
    clock = GpsClock()
    st = PulseStamper(1, LAG, clock)
    for k in range(8):                          # long trigger delay: a frame every 2nd pulse
        pulse_mono = S0 + k * 10**9 - TRUE_OFF
        if k % 2 == 0:
            st(pulse_mono + LAG + TRUE_OFF)
        clock.label(pulse_mono + BURST, S0 + k * 10**9)
    assert clock.anchored
    assert st(S0 + 8 * 10**9 + LAG) == S0 + 8 * 10**9


def test_gps_clock_flags_wrong_second(monkeypatch):
    st, clock, _ = anchored_stamper(monkeypatch)
    for k in range(4, 7):                       # GPS now names the next second: inconsistent
        clock.label(S0 + k * 10**9 - TRUE_OFF + BURST, S0 + (k + 1) * 10**9)
    assert clock.suspect and clock.stale()


def test_rate_change_stamps_both_grids_then_new(monkeypatch):
    st, clock, _ = anchored_stamper(monkeypatch, pi_error_ns=0)
    pi = TRUE_OFF                               # frame_ns = mono + pi (Pi clock right here)

    def frame(utc_pulse):
        return utc_pulse - TRUE_OFF + LAG + pi

    st.change_rate(30)
    t5 = S0 + 5 * 10**9
    assert st(frame(t5)) == t5                  # old 1 Hz pulse
    p = t5 + (7 * 10**9 + 15) // 30              # GPS already switched: 7/30 s later
    assert st(frame(p)) == p
    assert not st.settled
    st.rate_confirmed(t5 + 300_000_000 - TRUE_OFF)
    q = t5 + 12 * 10**9 // 30                    # 400 ms: after the ACK
    assert st(frame(q)) == q and st.settled and st.rates == [30]
    assert st.off_grid == 0
    st.cancel_change()
    assert st.rates == [30]


def test_gps_clock_follows_pi_clock_drift(monkeypatch):
    st, clock, _ = anchored_stamper(monkeypatch, pi_error_ns=0)
    st.change_rate(30)
    st.rate_confirmed(S0 + 4 * 10**9 - TRUE_OFF)
    drift = 30e-6                               # the Pi's monotonic clock runs 30 ppm fast
    t_anchor = S0 + 3 * 10**9
    for i in range(30 * 300):                   # 5 minutes at 30 Hz
        utc = S0 + 5 * 10**9 + (i * 10**9 + 15) // 30
        mono = utc - TRUE_OFF + round((utc - t_anchor) * drift)
        assert st(mono + LAG + TRUE_OFF) == utc
    assert abs(clock.drift + drift) < 1e-6        # offset UTC - Pi falls
    assert st.off_grid == 0


def test_parse_rate():
    from fractions import Fraction

    from pystarlight.capture.timing import parse_rate, rate_str
    assert parse_rate("30") == parse_rate("30 fps") == parse_rate("30Hz") == 30
    assert parse_rate("250 ms") == parse_rate("0.25 s") == 4
    assert parse_rate("1.5") == parse_rate("666.667 ms") == Fraction(10**6, 666_667)
    assert parse_rate("0,5") == parse_rate("2 s") == Fraction(1, 2)
    assert rate_str(parse_rate("1.5")) == "1.5 fps (666.667 ms)"
    assert rate_str(30) == "30 fps"
    assert parse_rate("200") == parse_rate("5 ms") == 200
    for bad in ("", "fast", "0", "1 ms", "2 min", "120 s"):
        with pytest.raises(ValueError):
            parse_rate(bad)


def test_non_whole_hz_rate_takes_grid_from_tim_tp(monkeypatch):
    from pystarlight.capture.timing import parse_rate
    st, clock, _ = anchored_stamper(monkeypatch, pi_error_ns=0)
    rate = parse_rate("1.5")
    period = 666_667_000
    st.change_rate(rate)
    st.rate_confirmed(S0 + 4 * 10**9 - TRUE_OFF)
    origin = S0 + 4 * 10**9 + 123_456_789          # the GPS's own phase for this period

    def frame(utc_pulse):
        return utc_pulse - TRUE_OFF + LAG + TRUE_OFF

    first = origin + period
    assert st(frame(first)) is None                 # no TIM-TP since the switch yet
    clock.timepulse(origin + 2 * period, origin + 2 * period - TRUE_OFF - 300_000_000)
    for n in range(2, 40):
        assert st(frame(origin + n * period)) == origin + n * period
    assert st.grid_moved == 0 and st.off_grid == 0
    clock.timepulse(origin + 50 * period + 5_000_000, origin + 50 * period - TRUE_OFF)
    st(frame(origin + 41 * period))
    assert st.grid_moved == 1
    clock.timepulse(S0 + 60 * 10**9, S0 + 30 * 10**9 - TRUE_OFF)    # 30 s off: GPS time?
    assert clock.tp[0] != S0 + 60 * 10**9


def test_tim_tp():
    from pystarlight.capture.gps_ublox import tim_tp
    week, tow_ms = 2441, 345_600_123
    sub = 2**31                                      # + 0.5 ms
    p = struct.pack("<IIiHBB", tow_ms, sub, 0, week, 0x03, 0)
    assert tim_tp(p) == (315_964_800 + week * 604_800) * 10**9 + tow_ms * 10**6 + 500_000
    assert tim_tp(struct.pack("<IIiHBB", tow_ms, sub, 0, week, 0x02, 0)) is None   # GNSS time


def test_nav_timeutc():
    from pystarlight.capture.gps_ublox import nav_timeutc

    def payload(valid, nano=-1234):
        return struct.pack("<IIiHBBBBBB", 0, 50, nano, 2026, 10, 28, 21, 15, 7, valid)
    secs = calendar.timegm((2026, 10, 28, 21, 15, 7, 0, 0, 0))
    assert nav_timeutc(payload(0x07)) == secs * 10**9 - 1234
    assert nav_timeutc(payload(0x03)) is None   # UTC not valid (leap seconds unknown)
    assert nav_timeutc(b"\0" * 10) is None


# ---------------------------------------------------------------------------
# Player: time stamps, problems (no GUI)
# ---------------------------------------------------------------------------
def test_player_timing_and_problems(tmp_path):
    pytest.importorskip("ravf")
    from pystarlight.capture.player import load_timing, problems
    imgs = frames(8)
    path = tmp_path / "gaps.ravf"
    w = ravf_writer.RavfWriter(str(path), W, H, 12, {})
    fid, t = 0, T0
    for i, img in enumerate(imgs):
        if i == 3:
            fid, t = fid + 2, t + 2 * 100_000_000     # two frames dropped
        if i == 6:
            t += 40_000_000                            # late frame
        w.write(img, t, {"frame_id": fid, "exposure_ns": 20_000_000, "satellites": 7, "fix": 3,
                         "almanac": 0})
        fid, t = fid + 1, t + 100_000_000
    w.close()
    times, info = load_timing(str(path))
    assert len(times) == 8 and times[0] == pytest.approx(T0 / 1e9)
    assert [d["sequence"] for d in info] == [0, 1, 2, 5, 6, 7, 8, 9]
    assert info[0]["satellites"] == 7 and info[0]["fix"] == 3 and info[0]["exposure_ms"] == 20.0
    flags, rep = problems(times, info)
    assert rep.step == pytest.approx(0.1, abs=1e-6)       # float64 Unix seconds: ~0.24 us
    assert set(flags) == {3, 6}
    assert "2 frame(s) missing" in flags[3] and "2 frame(s) dropped" in flags[3]
    assert flags[6] == "irregular step"


def test_player_timing_ser(tmp_path):
    from pystarlight.capture.player import load_timing, problems
    path = tmp_path / "a.ser"
    record(ser_writer.SerWriter, path, frames(5))
    times, info = load_timing(str(path))
    np.testing.assert_allclose(np.diff(times), 0.1, atol=1e-6)
    assert problems(times, info)[0] == {}


def test_player_command():
    from pystarlight.capture.gui import player_command
    cmd = player_command("/data/x.ravf")
    assert cmd[1:] == ["-m", "pystarlight.capture.player", "/data/x.ravf"]


def test_player_asks_for_a_file(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    try:
        from pystarlight.capture import player
        from pystarlight.capture.qt import QtWidgets
    except ImportError as e:
        pytest.skip(f"no Qt: {e}")
    from pystarlight.capture.qt import QtCore
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    for fmt in (QtCore.QSettings.NativeFormat, QtCore.QSettings.IniFormat):   # not the user's settings
        QtCore.QSettings.setPath(fmt, QtCore.QSettings.UserScope, str(tmp_path / "settings"))
    path = tmp_path / "a.ser"
    record(ser_writer.SerWriter, path, frames(3))
    win = player.PlayerWindow(None)
    asked = []

    def dialog(parent, title, start, filters):
        asked.append(start)
        return str(path), ""
    monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileName", dialog)
    assert win.open_dialog() and win.path == str(path) and len(win.mv) == 3
    assert win.open_dialog() and asked[-1] == str(tmp_path)          # the next one starts there
    monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileName", lambda *a: ("", ""))
    assert win.open_dialog() is False and win.path == str(path)       # Cancel: as it was
    win.close()
    assert app is not None


def test_player_shows_the_analysis_light_curve(tmp_path):
    import json

    from pystarlight.capture.player import load_analysis
    rec = tmp_path / "m.ravf"
    assert load_analysis(rec) is None                                   # not analysed yet
    n = 100
    target = np.where((np.arange(n) >= 40) & (np.arange(n) < 60), 50.0, 1000.0)
    lines = ["# roles: target=target, ref1=reference, check1=check",
             "FrameNum,date,timeInfo,signal-target,signal-ref1,signal-check1"]
    lines += [f"{i},2026-11-02,[01:00:00],{target[i]},2000,1500" for i in range(n)]
    (tmp_path / "m.pystarlight.csv").write_text("\n".join(lines) + "\n")
    times = 1793581200.0 + 0.1 * np.arange(n)                           # 2026-11-02T01:00:00Z, 10 fps
    c = load_analysis(rec, times)
    assert c["what"] == "target target / 1 reference" and c["marks"] == [] and len(c["frames"]) == n
    assert abs(c["flux"][10] - 1.0) < 1e-9 and abs(c["flux"][50] - 0.05) < 1e-9   # / its median 0.5
    (tmp_path / "m.event.json").write_text(json.dumps({
        "target": {"aperture": "target"}, "references": [{"aperture": "ref1"}],
        "photometry": {"normalize_window": 11},
        "step_fit": {"levels": [{"start_utc": "2026-11-02T01:00:00.0Z", "end_utc": "2026-11-02T01:00:04.0Z",
                                 "flux": 0.5}],
                     "transitions": [{"kind": "D", "utc": "2026-11-02T01:00:04.0000Z"},
                                     {"kind": "R", "utc": "2026-11-02T01:00:06.0000Z"}]}}))
    c = load_analysis(rec, times)
    assert [(round(i, 3), k) for i, k, _ in c["marks"]] == [(40.0, "D"), (60.0, "R")]
    assert c["levels"] == [(0.0, 40.0, pytest.approx(1.0))] and c["marks"][0][2] == "01:00:04.000"


def test_player_target_position_from_the_analysis(tmp_path):
    import json

    from pystarlight.capture.player import load_analysis
    rec = tmp_path / "m.ser"
    lines = ["# roles: ap1=target, ref1=reference",
             "FrameNum,date,timeInfo,signal-ap1,xc-ap1,yc-ap1,signal-ref1"]
    lines += [f"{i},,,{1000},{100 + 0.5 * i},{50.25},2000" for i in range(5, 15)]   # frames 5..14
    (tmp_path / "m.pystarlight.csv").write_text("\n".join(lines) + "\n")
    c = load_analysis(rec)
    assert c["label"] == "target ap1" and c["xy"][0][0] == 102.5 and c["xy"][1][3] == 50.25
    assert list(c["frames"][:2]) == [5.0, 6.0]
    (tmp_path / "m.event.json").write_text(json.dumps({"target": {"aperture": "ap1",
                                                                  "name": "UCAC4 544-008819"}}))
    assert load_analysis(rec)["label"] == "UCAC4 544-008819"


def test_exposure_slider_switches_range(monkeypatch):
    """Typing more than 2 s switches the slider to 0.5 .. 60 s, typing less than 1 s back; the
    slider itself never switches (a drag stays in its range)."""
    from types import SimpleNamespace
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    try:
        from pystarlight.capture import gui
        from pystarlight.capture.qt import QtWidgets
    except ImportError as e:
        pytest.skip(f"no Qt: {e}")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])   # noqa: F841
    sent = []
    w = SimpleNamespace(c=SimpleNamespace(exp_min=32.0, exp_max=60e6,
                                          controller=SimpleNamespace(request=lambda k, v: sent.append(v))),
                        target={"exposure": 20e3},
                        exp_slider=QtWidgets.QSlider(maximum=gui.EXP_STEPS),
                        exp_spin=QtWidgets.QDoubleSpinBox())
    w.exp_spin.setRange(0, 1e6)
    for name in ("exp_ranges", "choose_exp_range", "exp_to_slider", "slider_to_exp", "set_exposure",
                 "set_exposure_widgets", "step_exposure"):
        setattr(w, name, getattr(gui.MainWindow, name).__get__(w))
    w._quiet = gui.MainWindow._quiet
    w.remember_camera_settings = lambda: None
    w.choose_exp_range(20e3)
    assert w.exp_range == (32.0, 2e6)
    w.set_exposure(5e6, typed=True)                       # typed 5 s: long range
    assert w.exp_range == (0.5e6, 60e6) and sent[-1] == 5e6
    assert w.slider_to_exp(w.exp_slider.value()) == pytest.approx(5e6, rel=0.01)
    w.set_exposure(1.5e6, typed=True)                     # 1.5 s: stays long
    assert w.exp_range == (0.5e6, 60e6)
    w.set_exposure(0.6e6)                                 # slider drag below 1 s: stays long
    assert w.exp_range == (0.5e6, 60e6)
    w.set_exposure(0.8e6, typed=True)                     # typed below 1 s: back to short
    assert w.exp_range == (32.0, 2e6)
    w.set_exposure(90e6, typed=True)                      # capped at the camera's / --max-exposure
    assert sent[-1] == 60e6
    w.c.exp_max = 1e6                                     # a camera that stops at 1 s: short only
    w.exp_range = None
    w.set_exposure(5e6, typed=True)
    assert w.exp_range == (32.0, 1e6)


def test_exposure_and_gain_remembered_per_camera(monkeypatch, tmp_path):
    """Gain and exposure as last used with the camera model; --gain / --exposure win."""
    from types import SimpleNamespace
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    try:
        from pystarlight.capture import gui
        from pystarlight.capture.qt import QtCore, QtWidgets
    except ImportError as e:
        pytest.skip(f"no Qt: {e}")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])   # noqa: F841
    for fmt in (QtCore.QSettings.NativeFormat, QtCore.QSettings.IniFormat):   # not the user's settings
        QtCore.QSettings.setPath(fmt, QtCore.QSettings.UserScope, str(tmp_path / "settings"))

    def window(**args):
        sent = {}
        c = SimpleNamespace(exp_min=32.0, exp_max=60e6, gain_min=0.0, gain_max=35.0,
                            describe=lambda: "ZWO ASI432MM",
                            controller=SimpleNamespace(request=lambda k, v: sent.__setitem__(k, v)))
        w = SimpleNamespace(c=c, args=SimpleNamespace(**{"exposure": None, "gain": None, **args}),
                            target={"exposure": 50e3, "gain": 10.9},
                            settings=QtCore.QSettings("PyStarLight", "camera"))
        for name in ("camera_key", "restore_camera_settings", "remember_camera_settings"):
            setattr(w, name, getattr(gui.MainWindow, name).__get__(w))
        return w, sent

    w, sent = window()
    w.restore_camera_settings()                 # nothing saved: the camera's own values
    assert sent == {} and w.target == {"exposure": 50e3, "gain": 10.9}
    w.target.update(exposure=2e3, gain=20.0)
    w.remember_camera_settings()
    w.settings.sync()
    w, sent = window()
    w.restore_camera_settings()
    assert sent == {"exposure": 2e3, "gain": 20.0} and w.target["gain"] == 20.0
    w, sent = window(gain=5.0)                  # an explicit --gain wins (already set by configure)
    w.restore_camera_settings()
    assert sent == {"exposure": 2e3}


def test_veye_line_width_multiple_of_64_on_imx265():
    from pystarlight.capture.veye_mvcam import line_width
    assert line_width("MV-MIPI-IMX265M", 2064) == 2048          # slips at 2064, not at 2048
    assert line_width("MV-MIPI-IMX178M", 3088) == 3088          # never slipped: full width
    assert line_width("MV-MIPI-IMX178M", 3088, "2048") == 2048  # PYSTARLIGHT_VEYE_WIDTH
    assert line_width("MV-MIPI-IMX265M", 2064, "") == 2048
    assert line_width("MV-MIPI-IMX265M", 2064, "5000") == 2064
    assert line_width("MV-MIPI-IMX265M", 2064, "2050") == 2048




def test_longest_exposure_for_a_gps_rate():
    """Every pulse taken: VEYE busy model (IMX178 2 frame periods, Sony global shutter 1), a
    3 % / 1 ms margin; None when the region cannot read out fast enough."""
    from pystarlight.capture.timing import IMX178, SONY_GLOBAL, max_exposure_us
    assert max_exposure_us(50, 0, SONY_GLOBAL) == pytest.approx(18_000, abs=10)
    assert max_exposure_us(6, 0, SONY_GLOBAL) == pytest.approx(160_667, abs=10)
    assert max_exposure_us(10, 0, IMX178) == pytest.approx(46_500, abs=10)
    assert max_exposure_us(30, 0, IMX178, readout_ns=30e6) is None       # full IMX178 frame
    assert max_exposure_us(10, 20e6, SONY_GLOBAL) < max_exposure_us(10, 0, SONY_GLOBAL)
    assert max_exposure_us(2) == pytest.approx(485_000, abs=10)          # other cameras


def test_veye_reboot_waits_for_the_camera(monkeypatch):
    """The camera's own reboot (register 0x001C): it may not acknowledge the write and does not
    answer for a moment; done once it answers with a fresh uptime."""
    from types import SimpleNamespace

    from pystarlight.capture import veye_mvcam as v
    monkeypatch.setattr(v.time, "sleep", lambda s: None)
    answers = [OSError("nak"), OSError("nak"), 120]

    def read(reg):
        assert reg == v.REG_UPTIME
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    written = []

    def write(reg, val):
        written.append((reg, val))
        raise OSError("restarting")
    cam = SimpleNamespace(regs=SimpleNamespace(read=read, write=write), fps_reg=2104)
    cls = next(c for c in vars(v).values() if isinstance(c, type) and hasattr(c, "reboot"))
    assert cls.reboot(cam, timeout=5) is True
    assert written == [(v.REG_SYSTEM_REBOOT, 1)] and cam.fps_reg is None


def test_photo_fits_with_the_plate_solution(tmp_path):
    """capture/photo.py: header cards (time, exposure, camera, target, named stars) and the
    solution's WCS moved onto the photo (another region and tracked drift); astropy reads it."""
    pytest.importorskip("astropy")
    from astropy.io import fits
    from astropy.wcs import WCS

    from pystarlight.capture import photo
    w = WCS(naxis=2)
    w.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    w.wcs.crval, w.wcs.crpix = (8.69, 4.23), (1024.5, 772.5)
    w.wcs.cd = [[0, 1.78 / 3600], [1.78 / 3600, 0]]
    stack_wcs = tmp_path / "stack.wcs.fit"
    w.to_fits().writeto(stack_wcs)
    shift = (-100.0 + 3.0, -50.0 - 2.0)          # photo region 100, 50 px further, drift +3, -2 px
    cards = photo.wcs_cards(str(stack_wcs), shift)
    info = {"instrument": "VEYE MV-MIPI-IMX265M", "depth": 12, "gain_db": 24.0, "roi_x": 100,
            "roi_y": 50, "pixel_um": 3.45, "focal_mm": 400.0, "width": 800, "height": 600}
    ns = 1_794_888_000_123_000_000
    hdr_cards = photo.header(info, ns, 1.0, cards, [("UCAC4 471-000881", 8.70, 4.19, 120.0, 340.5)],
                             ("TYC 1-2-3", 8.75, 4.2), "1.1.0")
    img = np.arange(600 * 800, dtype=np.uint16).reshape(600, 800)
    path = photo.save(str(tmp_path), "cam", img, hdr_cards, ns)
    assert path.endswith("_photo.fits")
    with fits.open(path) as f:
        h, data = f[0].header, f[0].data
    assert data.shape == (600, 800) and data[1, 2] == 802
    assert h["DATE-OBS"].startswith("2026-11-17T") and h["EXPTIME"] == 1.0 and h["OBJECT"] == "TYC 1-2-3"
    assert h["STAR1"].startswith("UCAC4 471-000881 8.700000 +4.190000 120.0 340.5")
    sky = WCS(h).all_pix2world([[1023.5 - 97, 771.5 - 52]], 0)[0]      # the stack's reference pixel
    assert sky == pytest.approx((8.69, 4.23), abs=1e-6)
    assert h["RA"] == pytest.approx(WCS(h).all_pix2world([[399.5, 299.5]], 0)[0][0], abs=1e-6)


def test_player_opens_a_dropped_file(tmp_path, monkeypatch):
    """Drag and drop from a file manager (file URLs): a recording opens, a FITS frame stands for
    its folder, anything else is refused; a broken file leaves the open one as it was."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    try:
        from pystarlight.capture import player
        from pystarlight.capture.qt import QtCore, QtGui, QtWidgets
    except ImportError as e:
        pytest.skip(f"no Qt: {e}")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    for fmt in (QtCore.QSettings.NativeFormat, QtCore.QSettings.IniFormat):
        QtCore.QSettings.setPath(fmt, QtCore.QSettings.UserScope, str(tmp_path / "settings"))
    ser = tmp_path / "a.ser"
    record(ser_writer.SerWriter, ser, frames(3))
    (tmp_path / "notes.txt").write_text("x")
    (tmp_path / "broken.ravf").write_bytes(b"not a recording")
    fits_dir = tmp_path / "frames"
    fits_dir.mkdir()
    (fits_dir / "f0001.fits").write_bytes(b"")

    def mime(*paths, remote=False):
        m = QtCore.QMimeData()
        m.setUrls([QtCore.QUrl("https://example.org/a.ser") if remote else QtCore.QUrl.fromLocalFile(str(p))
                   for p in paths])
        return m
    assert player.dropped_path(mime(tmp_path / "notes.txt", ser)) == str(ser)      # the first recording
    assert player.dropped_path(mime(fits_dir / "f0001.fits")) == str(fits_dir)       # its folder
    assert player.dropped_path(mime(fits_dir)) == str(fits_dir)
    assert player.dropped_path(mime(tmp_path / "notes.txt")) is None
    assert player.dropped_path(mime(ser, remote=True)) is None

    win = player.PlayerWindow(None)
    assert win.acceptDrops()
    move = QtCore.Qt.CopyAction

    def drag(m):
        e = QtGui.QDragEnterEvent(QtCore.QPoint(10, 10), move, m, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier)
        win.dragEnterEvent(e)
        return e.isAccepted()

    def drop(m):
        e = QtGui.QDropEvent(QtCore.QPointF(10, 10), move, m, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier)
        win.dropEvent(e)
    assert drag(mime(ser)) and not drag(mime(tmp_path / "notes.txt"))
    drop(mime(ser))
    assert win.path == str(ser) and len(win.mv) == 3
    drop(mime(tmp_path / "broken.ravf"))                                # a message, the SER stays
    assert win.path == str(ser) and len(win.mv) == 3 and win.mv.read(2) is not None
    assert "broken.ravf" in win.statusBar().currentMessage()
    win.close()
    assert app is not None


def test_photo_countdown(monkeypatch):
    """A long photo (> 1 s) counts down on its button: at worst the frame under way plus the
    photo once the exposure is set, the photo alone after a frame that was not it."""
    from types import SimpleNamespace
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    try:
        from pystarlight.capture import gui
    except ImportError as e:
        pytest.skip(f"no Qt: {e}")
    now = [100.0]
    monkeypatch.setattr(gui.time, "monotonic", lambda: now[0])
    w = SimpleNamespace(photo=None)
    left = lambda: gui.MainWindow.photo_left(w)              # noqa: E731
    assert left() == ""
    w.photo = {"us": 500_000}
    assert left() == ""                                      # short: no countdown
    w.photo = {"us": 40e6}
    assert left() == " (setting)"
    w.photo["end"] = now[0] + 80.0                           # exposure set: <= 2 x 40 s
    now[0] += 0.5
    assert left() == " 80 s"
    w.photo["end"] = now[0] + 40.0                           # a frame that was not the photo
    now[0] += 39.2
    assert left() == " 1 s"
    now[0] += 1.0
    assert left() == " (reading)"


def test_focal_length_from_solution(monkeypatch):
    """A plate solution sets the Focal length box when its scale says otherwise (> 0.5 %)."""
    from types import SimpleNamespace
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    try:
        from pystarlight.capture import gui
    except ImportError as e:
        pytest.skip(f"no Qt: {e}")
    box = SimpleNamespace(v=400.0)
    box.value = lambda: box.v
    box.setValue = lambda v: setattr(box, "v", v)
    w = SimpleNamespace(c=SimpleNamespace(pixel_um=3.45), focal_spin=box, solve_log="",
                        solution={"scale_arcsec": 0.956})
    gui.MainWindow.focal_from_solution(w)
    assert box.v == pytest.approx(744.4, abs=0.1) and "744.4 mm" in w.solve_log
    box.v = 745.0                                   # the same solution again: left alone
    gui.MainWindow.focal_from_solution(w)
    assert box.v == 745.0
    w.solution = {"scale_arcsec": 0.9555}           # a new one within 0.5 %: left alone
    gui.MainWindow.focal_from_solution(w)
    assert box.v == 745.0


def test_long_photo_sums_frames(monkeypatch):
    """A photo longer than the camera's longest exposure: n frames after the exposure is set,
    summed, EXPTIME the total, the time stamp the first frame's."""
    from types import SimpleNamespace

    import numpy as np
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    try:
        from pystarlight.capture import gui
    except ImportError as e:
        pytest.skip(f"no Qt: {e}")

    class Now:                                   # threads run at once
        def __init__(self, target, args, daemon):
            self.go = lambda: target(*args)

        def start(self):
            self.go()
    monkeypatch.setattr(gui.threading, "Thread", Now)
    saved = []
    w = SimpleNamespace(c=SimpleNamespace(controller=SimpleNamespace(busy=False, exposure_us=10e6)),
                        img=np.ones((2, 3), np.uint16), now_ns=lambda: 1_000_000_000,
                        end_photo=lambda msg: setattr(w, "photo", None),
                        save_photo=lambda *a: saved.append(a))
    w.photo = {"us": 10e6, "n": 3, "sum": None, "count": 0, "first_ns": None, "applied": None}
    gui.MainWindow.check_photo(w, None)                       # exposure applied
    assert gui.MainWindow.photo_left(w) == " 40 s"
    gui.MainWindow.check_photo(w, 1_010_000_000)              # started before: not the photo
    for t in (2, 3, 4):
        gui.MainWindow.check_photo(w, t * 1_000_000_000)
    img, first, exposure_s, n = saved[0]
    assert n == 3 and exposure_s == 30.0 and first == 2_000_000_000 and img.max() == 3.0
    assert w.photo is None


def test_lost_camera_settings_are_sent_again(monkeypatch):
    """After a reboot the camera may run its defaults (0 dB, 5 ms): sent again every 3 s, 5 x."""
    from types import SimpleNamespace
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    try:
        from pystarlight.capture import gui
    except ImportError as e:
        pytest.skip(f"no Qt: {e}")
    sent = []
    ctl = SimpleNamespace(busy=False, gain_db=0.0, exposure_us=5000.0,
                          request=lambda k, v: sent.append((k, v)))
    w = SimpleNamespace(c=SimpleNamespace(controller=ctl), photo=None,
                        target={"gain": 19.3, "exposure": 63667.0})
    check = lambda t: gui.MainWindow.check_camera_settings(w, t)     # noqa: E731
    check(0.0)
    check(2.0)
    assert sent == []                                                # seen, not yet 3 s
    check(3.5)
    assert sent == [("exposure", 63667.0), ("gain", 19.3)]
    for t in range(1, 10):
        check(3.5 + 3.1 * t)
    assert len(sent) == 10                                           # 5 tries
    ctl.gain_db, ctl.exposure_us = 19.3, 60000.0                     # back (exposure clamped a bit)
    check(100.0)
    assert w.settings_tries == 0


def test_recover_sets_manual_exposure_and_gain():
    """A rebooted camera comes back with its power-up settings (maybe auto exposure / gain,
    which ignore the manual values): recover() sets manual mode, then exposure and gain."""
    import threading
    from types import SimpleNamespace

    from pystarlight.capture import cameras

    class Cam:
        def __init__(self):
            self.auto, self.exp, self.gain, self.log = True, 5000.0, 0.0, []

        def reboot(self):
            self.auto = True                       # power-up settings
            return True

        def set_manual(self):
            self.auto = False

        def set_exposure_time(self, us):
            if not self.auto:
                self.exp = us

        def set_gain(self, db):
            if not self.auto:
                self.gain = db

        def clear_triggers(self):
            self.log.append("free")

        def __getattr__(self, name):               # stream / format / region calls: no-ops
            return lambda *a, **k: None

    s = cameras.CameraSession.__new__(cameras.CameraSession)
    s.camera = cam = Cam()
    s.grabber = SimpleNamespace(pause=lambda: None, take=lambda: None, resume=lambda st: None,
                                stream=None)
    s.stream_lock, s.stream, s.n_buffers = threading.Lock(), None, 4
    s.pixel_format, s.region = "Y12", (0, 0, 8, 8)
    s.controller = SimpleNamespace(exposure_us=63667.0, gain_db=19.3)
    s._refresh = lambda: None
    assert s.recover()
    assert not cam.auto and cam.exp == 63667.0 and cam.gain == 19.3 and cam.log == ["free"]


def test_stamper_takes_the_drivers_monotonic_time(monkeypatch):
    """A step of the Pi clock between the backend's conversion (monotonic -> Pi clock) and the
    stamper's way back misplaced a frame by the step (camera test clock, 2026-12-24: one-frame
    slips at 54 fps); with the driver's CLOCK_MONOTONIC stamp the frame lands on its pulse."""
    _, clock, _ = anchored_stamper(monkeypatch, pi_error_ns=0)
    st = PulseStamper(54, LAG, clock)
    pulse = S0 + 10 * 10**9 + 7 * 10**9 // 54          # a 54 Hz pulse, on the UTC grid
    mono = pulse - TRUE_OFF + LAG
    frame_ns = mono + TRUE_OFF                          # converted with the Pi clock before the step
    monkeypatch.setattr(timing, "pi_minus_mono_ns", lambda: TRUE_OFF + 26_500_000)   # stepped
    assert abs(st(frame_ns) - pulse) > 15_000_000       # the old way: a whole period off
    assert abs(st(frame_ns, mono) - pulse) <= 1         # the driver's stamp: right


def test_gps_clock_does_not_learn_a_single_outlier(monkeypatch):
    _, clock, _ = anchored_stamper(monkeypatch, pi_error_ns=0)
    period = 10**9 // 54
    for k in range(5):                                  # good frames, 1 s apart
        mono = S0 + (20 + k) * 10**9 - TRUE_OFF
        clock.observe(mono + LAG, S0 + (20 + k) * 10**9 + LAG)
    n = len(clock.samples)
    mono = S0 + 30 * 10**9 - TRUE_OFF
    clock.observe(mono + LAG, S0 + 30 * 10**9 + LAG + period)   # taken for the next pulse
    assert len(clock.samples) == n and clock.rejected == 1
    assert abs(clock.utc(mono) - (S0 + 30 * 10**9)) < 100_000
    for k in range(1, GpsClock.OUTLIER_RUN):           # but a real move is followed after a few
        m = S0 + (30 + k) * 10**9 - TRUE_OFF
        clock.observe(m + LAG, S0 + (30 + k) * 10**9 + LAG + period)
    assert len(clock.samples) == n + 1
