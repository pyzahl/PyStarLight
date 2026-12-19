"""GPS 1PPS LED flash timing (timestamps/ppsflash.py) and `pystarlight retime`."""

import math

import numpy as np
import pytest

from pystarlight.movie import Frame, MovieReader
from pystarlight.timestamps import ppsflash as pf

T0 = 1766035200.3          # 2025-12-18 05:20:00.3 UTC: frame 0's true exposure start


def overlap(a, T, W):
    """Light of the flashes (on at every whole second for W) within the exposure [a, a + T]."""
    tot = 0.0
    for s in range(int(math.floor(a)) - 1, int(math.ceil(a + T)) + 1):
        tot += max(0.0, min(a + T, s + W) - max(a, s))
    return tot


def simulate(n=1500, fps=25.0, T=0.03, W=0.1, amp=200.0, noise=2.0, off=0.137, drift=40e-6,
             drops=(100, 101, 555, 900), seed=1):
    """(true exposure starts, frame levels, camera stamps): stamps late by `off`, drifting."""
    rng = np.random.default_rng(seed)
    true = T0 + np.arange(n) / fps
    keep = np.ones(n, bool)
    keep[list(drops)] = False
    true = true[keep]
    lv = np.array([1000 + 30 * np.sin(t / 7) + amp * overlap(t, T, W) / T for t in true])
    lv += rng.normal(0, noise, len(lv))
    return true, lv, true + off + drift * (true - true[0])


def test_stamps_corrected_to_the_flashes():
    true, lv, stamps = simulate()
    tm = pf.find_flashes(lv, stamps, exposure=0.03, pulse_s=0.1)
    assert len(tm.used) == len(tm.flashes) == 60
    assert tm.model == 'line'
    err = tm.corrected() - true
    assert np.abs(err).max() < 1e-4
    assert tm.summary()['offset_median_s'] == pytest.approx(0.137, abs=0.003)
    assert tm.summary()['drift_ppm'] == pytest.approx(40, abs=5)
    assert len(tm.gaps) == 3                       # the seconds with dropped frames
    assert tm.fps == pytest.approx(25.0)


def test_exposure_measured_when_the_frame_phase_walks():
    true, lv, stamps = simulate(fps=25.013)
    tm = pf.find_flashes(lv, stamps, exposure=None, pulse_s=0.1)
    assert tm.exposure_from == 'measured from the flashes'
    assert tm.exposure == pytest.approx(0.03, abs=0.001)
    assert np.abs(tm.corrected() - true).max() < 5e-4


def test_unknown_exposure_falls_back_with_a_warning():
    true, lv, stamps = simulate()                  # phase locked: no flash with both ends partial
    tm = pf.find_flashes(lv, stamps, exposure=None, pulse_s=0.1)
    assert tm.exposure == pytest.approx(tm.interval)
    assert any('exposure unknown' in n for n in tm.notes)


def test_typed_start_with_dropped_frames():
    true, lv, _ = simulate()
    tprov = true[0] + 0.3 + np.arange(len(lv)) / 25.0          # start typed 0.3 s off, nominal fps
    tm = pf.find_flashes(lv, tprov, exposure=0.03, pulse_s=0.1, mode='start')
    assert len(tm.used) == 60                      # a step from dropped frames is not an outlier
    assert tm.model == 'interp'
    err = np.abs(tm.corrected() - true)
    bad = np.zeros(len(true), bool)                # the seconds that lost frames: placement unknown
    for s, n, e in tm.gaps:
        bad |= (true >= s) & (true < s + (e - n + 1))
    assert err[~bad].max() < 1e-3
    assert len(tm.gaps) == 3


def test_flash_off_the_second_grid_is_left_out():
    true, lv, stamps = simulate()
    i = np.argmin(np.abs(true - (T0 + 10.2)))     # a glint 0.5 s after a second
    lv[i:i + 2] += 200
    tm = pf.find_flashes(lv, stamps, exposure=0.03, pulse_s=0.1)
    out = [f for f in tm.flashes if not f.used]
    assert len(out) == 1 and 'off the second grid' in out[0].note
    assert np.abs(tm.corrected() - true).max() < 1e-4


def test_no_flash_raises():
    rng = np.random.default_rng(0)
    with pytest.raises(ValueError, match='no flash'):
        pf.find_flashes(1000 + rng.normal(0, 2, 300), T0 + np.arange(300) / 25, 0.03)


def test_utc_text():
    u = pf.parse_utc('2025-12-18T05:20:00.300')
    assert u == pytest.approx(T0)
    assert pf.format_utc(u) == ('2025-12-18', '05:20:00.300000')
    assert pf.parse_utc('05:20:00.3', '2025-12-18') == pytest.approx(T0)
    with pytest.raises(ValueError):
        pf.parse_utc('05:20:00')


def test_frame_level_ignores_stars():
    img = np.full((64, 64), 100, np.uint16)
    assert pf.frame_level(img) == pytest.approx(100)
    img[10, 10] = 60000                            # a star / hot pixel: trimmed
    img[30, 30] = 60000
    assert pf.frame_level(img, step=1) == pytest.approx(100)
    assert pf.frame_level(img, roi=(0, 0, 32, 32), step=1) == pytest.approx(100)


class FakeReader(MovieReader):
    """Frames with a flat sky + the flash, stamped by a camera clock."""

    def __init__(self, true, stamps, T=0.03, W=0.1, amp=150.0):
        self.path = 'fake.ser'
        self.metadata = {'EXPOSURE-S': T, 'OBSERVER': 'Tester', 'TIMESTAMP-REFERENCE': 'start'}
        rng = np.random.default_rng(3)
        self._img = [np.clip(1000 + amp * overlap(t, T, W) / T + rng.normal(0, 3, (24, 32)), 0, 65535)
                     .astype(np.uint16) for t in true]
        self._stamps = stamps

    def __len__(self):
        return len(self._img)

    def read(self, index):
        d, t = pf.format_utc(self._stamps[index])
        return Frame(index, self._img[index], d, t)


def test_retimed_ravf(tmp_path):
    pytest.importorskip('ravf')
    from pystarlight import retime
    from pystarlight.movie import open_movie
    true, _, stamps = simulate(n=400, drops=(50,))
    reader = FakeReader(true, stamps)
    tm = pf.analyse_movie(reader, fmt='SER')
    assert tm.exposure_from == 'recording'
    out = tmp_path / 'fake.retimed.ravf'
    res = retime.write_ravf(reader, tm, out)
    retime.save_json(tm, tmp_path / 'fake.retimed.ppsflash.json', 'fake.ser')
    retime.plot(tm, tmp_path / 'fake.retimed.ppsflash.png')
    assert res['frames'] == len(true)
    with open_movie(str(out)) as mv:
        assert len(mv) == len(true)
        assert mv.metadata['OBSERVER'] == 'Tester'
        assert 'GPS 1PPS LED flash' in mv.metadata['TIMESTAMP-SOURCE']
        got = np.array([pf.unix_time(f.date, f.time) for f in mv.frames()])
        np.testing.assert_array_equal(mv.read(7).image, reader.read(7).image)
    assert np.abs(got - true).max() < 2e-4


def test_cli_on_an_avi_without_stamps(tmp_path):
    cv2 = pytest.importorskip('cv2')
    pytest.importorskip('ravf')
    from pystarlight import retime
    from pystarlight.movie import open_movie
    true, _, _ = simulate(n=300, fps=25.0, T=0.04, drops=(), amp=60.0)
    avi = tmp_path / 'grabber.avi'
    wr = cv2.VideoWriter(str(avi), cv2.VideoWriter_fourcc(*'FFV1'), 25.0, (32, 24), isColor=False)
    if not wr.isOpened():
        pytest.skip('no FFV1 writer')
    rng = np.random.default_rng(5)
    for t in true:
        img = 60 + 60 * overlap(t, 0.04, 0.1) / 0.04 + rng.normal(0, 1, (24, 32))
        wr.write(np.clip(img, 0, 255).astype(np.uint8))
    wr.release()
    start = ' '.join(pf.format_utc(true[0] - 0.2))            # typed 0.2 s off
    assert retime.main([str(avi), '--start', start.replace(' ', 'T'), '--exposure-ms', '40']) == 0
    out = tmp_path / 'grabber.retimed.ravf'
    assert (tmp_path / 'grabber.retimed.ppsflash.json').exists()
    with open_movie(str(out)) as mv:
        got = np.array([pf.unix_time(f.date, f.time) for f in mv.frames()])
        assert mv.metadata['IMAGE-BIT-DEPTH'] == 8
    assert np.abs(got - true).max() < 1e-3


def test_cli_refuses_to_overwrite(tmp_path, capsys):
    from pystarlight import retime
    src = tmp_path / 'x.avi'
    src.write_bytes(b'')
    out = tmp_path / 'x.retimed.ravf'
    out.write_bytes(b'')
    with pytest.raises(SystemExit):
        retime.main([str(src)])
    assert 'exists' in capsys.readouterr().err


class InterlacedReader(MovieReader):
    """PAL-like woven frames: two fields 20 ms apart, each integrating 20 ms; first field per `tff`."""

    def __init__(self, n=500, tff=True, start=T0, stamp_off=0.21, amp=80.0, seed=4):
        self.path = 'tv.avi'
        self.metadata = {'fps': 25.0}
        self.tff = tff
        rng = np.random.default_rng(seed)
        self.true_fields = []
        self._img = []
        for i in range(n):
            t1 = start + i / 25.0
            t2 = t1 + 0.02
            self.true_fields += [t1, t2]
            first = 60 + amp * overlap(t1, 0.02, 0.1) / 0.02
            second = 60 + amp * overlap(t2, 0.02, 0.1) / 0.02
            img = np.empty((48, 40))
            img[0::2] = first if tff else second        # top field rows
            img[1::2] = second if tff else first
            img[1::2] += 3                              # a grabber offset between the fields
            self._img.append(np.clip(img + rng.normal(0, 1, img.shape), 0, 255).astype(np.uint8))
        self.true_fields = np.array(self.true_fields)
        self._stamps = start + stamp_off + np.arange(n) / 25.0

    def __len__(self):
        return len(self._img)

    def read(self, index):
        d, t = pf.format_utc(self._stamps[index])
        return Frame(index, self._img[index], d, t)


@pytest.mark.parametrize('tff', [True, False])
def test_interlaced_fields_and_their_order(tff):
    rd = InterlacedReader(tff=tff)
    tm = pf.analyse_movie(rd, fields='auto', exposure=0.02)
    assert tm.fields == ('tff' if tff else 'bff')
    assert len(tm.t_prov) == 2 * len(rd)
    assert np.abs(tm.corrected() - rd.true_fields).max() < 3e-4
    with pytest.raises(ValueError, match='field order'):                # the order matters
        pf.analyse_movie(rd, fields='bff' if tff else 'tff', exposure=0.02)


def test_interlaced_ravf_has_the_fields_as_frames(tmp_path):
    pytest.importorskip('ravf')
    from pystarlight import retime
    from pystarlight.movie import open_movie
    rd = InterlacedReader(n=200, tff=False)
    tm = pf.analyse_movie(rd, fields='auto', exposure=0.02)
    out = tmp_path / 'tv.retimed.ravf'
    res = retime.write_ravf(rd, tm, out)
    assert res['frames'] == 400
    with open_movie(str(out)) as mv:
        assert mv.read(0).image.shape == (24, 40)
        got = np.array([pf.unix_time(f.date, f.time) for f in mv.frames()])
        np.testing.assert_array_equal(mv.read(0).image, rd.read(0).image[1::2])   # bottom field first
        assert 'fields as frames' in mv.metadata['COMMENT']
    assert np.abs(got - rd.true_fields).max() < 3e-4
    woven = tmp_path / 'tv.woven.ravf'
    assert retime.write_ravf(rd, tm, woven, woven=True)['frames'] == 200
