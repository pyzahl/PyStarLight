"""The night's data folders (capture/datadirs.py): session date from the sunset, target folders."""
import json
import os
from datetime import datetime, timezone

import pytest

from pystarlight.capture import datadirs as dd

HOME = (40.9553, -72.9279)                       # Rocky Point, NY: sunset 2026-11-28 21:25 UTC


def ts(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()


@pytest.mark.parametrize("when, site, night", [
    ("2026-11-28T23:00", HOME, "2026-11-28"),     # evening
    ("2026-11-29T04:30", HOME, "2026-11-28"),     # past UTC midnight: the same night
    ("2026-11-29T11:00", HOME, "2026-11-28"),     # just before sunrise
    ("2026-11-29T17:00", HOME, "2026-11-29"),     # afternoon: the day's own date
    ("2026-06-21T22:30", HOME, "2026-06-21"),     # summer evening by day (sunset ~00:30 UTC): today
    ("2026-06-22T02:00", HOME, "2026-06-22"),     # ... and that night: its sunset's UTC date
    ("2026-11-29T23:30", (34.05, -118.25), "2026-11-29"),   # LA 15:30 PST, sunset after 00 UTC
    ("2026-11-29T15:00", (-33.87, 151.21), "2026-11-29"),   # Sydney: night, sunset 08:4x UTC
    ("2026-11-29T03:00", (34.05, -118.25), "2026-11-29"),   # Los Angeles: sunset after 00 UTC
    ("2026-11-29T03:00", None, "2026-11-29"),     # no site: the UTC date
    ("2026-06-21T12:00", (78.2, 15.6), "2026-06-21"),       # Svalbard, midnight sun: no sunset
])
def test_session_name(when, site, night):
    assert dd.session_name(site, ts(when)) == night


def test_sunset_time():
    t = dd.session_sunset(*HOME, ts("2026-11-29T04:30"))
    assert abs(t - ts("2026-11-28T21:25:14")) < 120     # within 2 minutes


def test_names():
    assert dd.region_name(56.87, 24.105) == "RA0347+2406"
    assert dd.region_name(250.42, -36.46) == "RA1642-3628"
    assert dd.safe_name("709 Fringilla / TYC 1799-1441-1") == "709_Fringilla_TYC_1799-1441-1"
    assert dd.safe_name("  ") == ""


def make(tmp_path, when="2026-11-28T23:00"):
    clock = {"t": ts(when)}
    return dd.DataLayout(str(tmp_path), site=lambda: HOME, clock=lambda: clock["t"]), clock


def test_folders_and_log(tmp_path):
    lay, _ = make(tmp_path)
    night = tmp_path / "2026-11-28"
    assert lay.tmp_dir() == str(night / "tmp")
    assert lay.target_dir() == str(night / "untitled")
    lay.log("hello")
    assert (night / "session.log").read_text().strip().endswith("hello")


def test_target_rules(tmp_path):
    lay, _ = make(tmp_path)
    lay.set_name("709_Fringilla_TYC 1799-1441-1")         # typed: a folder of that name
    assert lay.target_name() == "709_Fringilla_TYC_1799-1441-1"
    lay.note_goto(56.2, 24.1)                              # first goto: places the named folder
    lay.note_goto(56.5, 24.5)                              # re-centering < 2 deg: same folder
    assert lay.target_name() == "709_Fringilla_TYC_1799-1441-1"
    lay.note_goto(83.8, -5.4, "M42")                       # far away, named goto: new folder
    assert lay.target_name() == "M42"
    lay.note_goto(250.4, 36.5)                             # far, coordinates only
    assert lay.target_name() == "RA1642+3630"
    lay.note_goto(56.9, 24.0)                              # back near the first: reused
    assert lay.target_name() == "709_Fringilla_TYC_1799-1441-1"
    lay.set_name("M42")                                    # typed again: that folder
    assert lay.target_name() == "M42"
    lay.note_goto(84.0, -5.0, "M42")                       # small hop there: stays
    lay.note_goto(10.0, 41.0, "M42")                       # same name elsewhere: a second one
    assert lay.target_name() == "M42-2"


def test_regions_survive_a_restart(tmp_path):
    lay, _ = make(tmp_path)
    lay.set_name("Pleiades")
    lay.note_goto(56.87, 24.1)
    again, _ = make(tmp_path, "2026-11-29T02:00")          # app restarted, same night
    assert again.target_name() == "Pleiades"
    again.note_goto(57.5, 24.5)                            # within 2 deg: still Pleiades
    assert again.target_name() == "Pleiades"
    data = json.loads((tmp_path / "2026-11-28" / "regions.json").read_text())
    assert [r["name"] for r in data["regions"]] == ["Pleiades"]


def test_next_night_starts_fresh(tmp_path):
    lay, clock = make(tmp_path)
    lay.set_name("Pleiades")
    clock["t"] = ts("2026-11-29T23:00")                    # the next evening
    lay._session = None
    assert lay.target_name() is None
    assert lay.target_dir() == os.path.join(str(tmp_path), "2026-11-29", "untitled")
