"""The time axes' zero: the movie's frame 0, also when the run starts at a later frame (plot.time_zero)."""

import matplotlib.pyplot as plt
import numpy as np
import pytest

from pystarlight import plot
from pystarlight.pipeline import LightCurves
from pystarlight.timestamps import parse_times


def curves(first, n=50, dt=0.1, t0=64475.0, date='2025-01-16', start='ok', shift=0.05, lost=0):
    """A run of n rows from frame `first` of a movie whose frame 0 is stamped t0 (s of the day); lost:
    seconds missing (dropped frames) before the run."""
    def hms(s):
        s = s % 86400
        return f'[{int(s // 3600):02d}:{int(s % 3600 // 60):02d}:{s % 60:09.6f}]'
    frames = np.arange(first, first + n)
    lc = LightCurves(columns={'target': {'frame': frames}}, date=[date] * n,
                     time=[hms(t0 + lost + f * dt) for f in frames])
    lc.time_shift_s = shift
    lc.movie_start = hms(t0) if start == 'ok' else start
    return lc


def axis(lc):
    fig, ax = plt.subplots()
    x = plot._time_axis(ax, lc, plot.seconds(lc))
    plt.close(fig)
    return x, ax.get_xlabel()


def test_zero_is_frame_0_wherever_the_run_starts():
    x0, label0 = axis(curves(0))
    x, label = axis(curves(200))
    assert x0[0] == pytest.approx(0, abs=1e-5) and x[0] == pytest.approx(200 * 0.1, abs=1e-5)
    assert label == label0 == 'Mid-exposure time from 2025-01-16 17:54:35.050 UTC in s'
    x, label = axis(curves(200, lost=3.0))               # dropped frames: the real time, not N / frame rate
    assert x[0] == pytest.approx(23.0, abs=1e-5) and label == label0


@pytest.mark.parametrize('start', [None, '', '[03:00:00.000000]', '[17:58:00.000000]'])
def test_without_a_usable_first_time_stamp(start):
    x, label = axis(curves(200, start=start))            # none (VTI), or a wrong one: N x the frame interval
    assert x[0] == pytest.approx(20.0, abs=1e-4) and '17:54:35.05' in label


def test_movie_starting_before_midnight():
    lc = curves(200, t0=86390.0, date='2025-01-17')      # frame 0 at 23:59:50, the run from 00:00:10
    assert parse_times(lc.time[:1])[0] == pytest.approx(10.0)
    x, label = axis(lc)
    assert x[0] == pytest.approx(20.0, abs=1e-5)
    assert label == 'Mid-exposure time from 2025-01-16 23:59:50.050 UTC in s'


def test_no_times_at_all():
    lc = curves(5)
    lc.time = [None] * len(lc.time)
    x, label = axis(lc)
    assert label == 'Frame' and x[0] == 5 and np.isnan(plot.time_zero(lc))
