"""Buffer host stamps: Aravis >= 0.9.3 stamps on CLOCK_MONOTONIC, older versions on the real-time clock."""
import time

from pystarlight.capture.acquisition import host_stamp


def test_realtime_stamp_passes():
    t = time.time_ns() - 50_000_000
    assert host_stamp(t) == (t, None)
    assert host_stamp(t, 123) == (t, 123)


def test_monotonic_stamp_is_moved_to_the_pi_clock():
    m = time.monotonic_ns() - 50_000_000
    real, mono = host_stamp(m)
    assert mono == m
    assert abs(real - (time.time_ns() - 50_000_000)) < 20_000_000      # within 20 ms


def test_stamp_near_neither_clock_passes():
    odd = time.time_ns() // 2          # decades from UTC and from the monotonic clock (uptime)
    assert host_stamp(odd) == (odd, None)
