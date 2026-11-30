"""Simulated camera (capture/sim_cam.py): listing, default choice, pointing, rendering."""
import math

import numpy as np
import pytest

from pystarlight.capture import sim_cam
from pystarlight.capture.cameras import select_camera
from pystarlight.wcs import localcat


def test_never_the_default_camera():
    cams = sim_cam.find_cameras()
    with pytest.raises(SystemExit):
        select_camera(cams, None)
    assert select_camera(cams, "sim:M13")["field"] == "M13"


def test_project_centre_and_east():
    xi, eta, front = sim_cam.project(np.array([10.0, 10.1]), np.array([20.0, 20.0]), 10.0, 20.0)
    assert front.all() and abs(xi[0]) < 1e-12 and abs(eta[0]) < 1e-12
    assert xi[1] > 0                                   # larger RA is east


class FakeGaia:
    """A few hundred stars scattered around any centre (the tests' config has no catalogue)."""
    def cone(self, ra, dec, radius_arcsec, epoch=None):
        rng = np.random.default_rng(1)
        r = radius_arcsec / 3600.0
        out = []
        for g, dx, dy in zip(rng.uniform(6, 14, 400), rng.uniform(-r, r, 400), rng.uniform(-r, r, 400)):
            out.append({"ra": ra + dx / math.cos(math.radians(dec)), "dec": dec + dy, "g": float(g)})
        return out


@pytest.fixture(autouse=True)
def fake_catalogue(monkeypatch):
    monkeypatch.setattr(localcat, "local_catalog", lambda cfg=None: FakeGaia())


def test_mount_field_has_the_pointing_error():
    sim_cam.set_pointing(100.0, 30.0)
    try:
        cam = sim_cam.Camera({"field": "mount"})
        ra, dec = cam.centre()
        e_ra, e_dec = float(cam.cfg["error_ra_arcmin"]), float(cam.cfg["error_dec_arcmin"])
        assert dec == pytest.approx(30.0 + e_dec / 60.0)
        assert (ra - 100.0) * math.cos(math.radians(30.0)) * 60.0 == pytest.approx(e_ra)
    finally:
        cam.close()
        sim_cam.set_pointing(None, None)


def test_named_field_starts_there_and_follows_the_mount_after_a_sync():
    sim_cam.set_pointing(10.0, 5.0)                     # unsynced mount somewhere else
    try:
        cam = sim_cam.Camera({"field": "Pleiades"})
        assert cam.centre() == pytest.approx(sim_cam.FIELDS["Pleiades"])
        sim_cam.set_pointing(200.0, -10.0)              # unsynced coordinates jump (time / site set):
        assert cam.centre() == pytest.approx(sim_cam.FIELDS["Pleiades"])   # the field stays
        sim_cam.note_sync(*sim_cam.FIELDS["Pleiades"])  # Solve & sync: the solved centre
        assert cam.centre() == pytest.approx(sim_cam.FIELDS["Pleiades"])   # the sky did not move
        assert cam.error == pytest.approx((0.0, 0.0), abs=1e-9)
        sim_cam.set_pointing(200.0, -10.0)              # INDI still reports the pre-sync coordinates:
        assert cam.centre() == pytest.approx(sim_cam.FIELDS["Pleiades"])   # ignored, no jump
        sim_cam.set_pointing(200.0 + 1e-4, -10.0)       # (and a tracking tick of them)
        assert cam.centre() == pytest.approx(sim_cam.FIELDS["Pleiades"])
        ra, dec = sim_cam.FIELDS["Pleiades"]
        sim_cam._after_sync = None                      # (the lag window is over)
        sim_cam.set_pointing(ra + 1.0, dec - 0.5)       # a goto / jog: the field follows
        assert cam.centre() == pytest.approx((ra + 1.0, dec - 0.5))
        sim_cam.note_sync(ra, dec)                      # a wrong manual sync: the sky stays,
        assert cam.centre() == pytest.approx((ra + 1.0, dec - 0.5))   # the coordinates are off now
    finally:
        cam.close()
        sim_cam.set_pointing(None, None)


def test_mount_sync_calls_the_hook(monkeypatch):
    from pystarlight.capture import mount
    seen = []
    monkeypatch.setattr(mount, "SYNC_HOOKS", [lambda ra, dec: seen.append((ra, dec))])

    class Client:
        def set_switch(self, *a): pass
        def wait(self, *a): return True
        def switch(self, *a): return None
        def number(self, *a): return None
        def get(self, *a): return None
        def state(self, *a): return "Idle"
        def set_number(self, *a): pass
    m = mount.Mount.__new__(mount.Mount)
    m.client, m.device, m._untrack = Client(), "Sim", None
    try:
        m.sync(56.87, 24.1)
    except Exception:
        pass                                            # sending is not the point here
    assert seen == [(56.87, 24.1)]


def test_frame_has_stars():
    cam = sim_cam.Camera({"field": "M13"})
    cam.set_exposure_time(1e6)
    img = cam.frame()
    assert img.shape == cam.sensor[::-1] and img.dtype == np.uint16
    assert len(cam.sky.g) > 50 and img.max() > 20 * np.median(img)
    cam.set_pixel_format_from_string("Mono8")
    assert cam.frame().dtype == np.uint8


def test_on_the_indi_simulator():
    """Sync and goto on INDI's telescope simulator: the simulated sky follows (skipped without it)."""
    import shutil
    import socket
    import time

    from pystarlight.capture import indi
    from pystarlight.capture import mount as mt
    if not (shutil.which("indiserver") and shutil.which("indi_simulator_telescope")):
        pytest.skip("no indiserver / telescope simulator")
    with socket.socket() as s:
        s.bind(("localhost", 0))
        port = s.getsockname()[1]
    srv = indi.Server(["indi_simulator_telescope"], port=port).start()
    client = indi.Client(port=port).connect()
    cam = None
    try:
        m = mt.Mount(client).connect()
        m.set_site(40.96, -72.93, 79.0)
        m.set_time()
        m.park(False)
        time.sleep(0.5)
        sim_cam.set_pointing(*m.position())
        cam = sim_cam.Camera({"field": "Pleiades"})
        assert cam.centre() == pytest.approx(sim_cam.FIELDS["Pleiades"])
        m.sync(*sim_cam.FIELDS["Pleiades"])            # as Solve & sync would, after solving
        time.sleep(1.0)
        sim_cam.set_pointing(*m.position())
        assert cam.centre() == pytest.approx(sim_cam.FIELDS["Pleiades"], abs=0.02)
        target = (65.0, 20.0)
        m.goto(*target)
        assert m.wait_slew(120)
        sim_cam.set_pointing(*m.position())
        ra, dec = cam.centre()
        assert ra == pytest.approx(target[0], abs=0.05) and dec == pytest.approx(target[1], abs=0.05)
    finally:
        if cam is not None:
            cam.close()
        sim_cam.set_pointing(None, None)
        client.close()
        srv.stop()
