"""A telescope mount through INDI (capture/indi.py): goto, sync, tracking, park, site and time.

NEW CODE, standard library only. Positions in and out are J2000 (ICRS; plate solutions and
catalogues): INDI mounts take the current epoch (EQUATORIAL_EOD_COORD, "JNow"), so they are
precessed both ways (IAU 1976, Meeus ch. 21; nutation and aberration, under 1', are left to
the plate-solve sync). A mount that offers EQUATORIAL_COORD (J2000) is given J2000 directly.

goto() follows ASTRID: the slew always runs with ON_COORD_SET = TRACK (some mounts ignore
SLEW-without-tracking, and the end of a slew is seen as the coordinates' state leaving Busy);
tracking is switched off afterwards when the slew was asked for without it (pre-pointing).
"""
import math
import threading
import time
from datetime import datetime, timezone

from .indi import TELESCOPE

# called with (ra, dec) J2000 deg just before a sync is sent (capture/sim_cam: the simulated sky
# keeps its place while the mount's coordinates jump, as on a real mount)
SYNC_HOOKS = []

ALIGNMENT = "Alignment"     # LX200 drivers: Polar / AltAz / Land (Land = tracking off on the GM K150)

J2000_JD = 2451545.0


def julian_day(when=None):
    """Julian date of a UTC time.

    Args:
        when (datetime.datetime | None): the time, UTC if it has no zone (None: now).

    Returns:
        float: JD (UTC).
    """
    when = when or datetime.now(timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.timestamp() / 86400.0 + 2440587.5


def _matrix(jd):
    """IAU 1976 precession matrix J2000 -> mean equator and equinox of jd (Meeus 21.2-21.4)."""
    t = (jd - J2000_JD) / 36525.0
    a = math.radians(1 / 3600)
    zeta = (2306.2181 * t + 0.30188 * t * t + 0.017998 * t ** 3) * a
    z = (2306.2181 * t + 1.09468 * t * t + 0.018203 * t ** 3) * a
    theta = (2004.3109 * t - 0.42665 * t * t - 0.041833 * t ** 3) * a
    cz, sz, cZ, sZ, ct, st = (math.cos(zeta), math.sin(zeta), math.cos(z), math.sin(z),
                              math.cos(theta), math.sin(theta))
    return ((cZ * ct * cz - sZ * sz, -cZ * ct * sz - sZ * cz, -cZ * st),
            (sZ * ct * cz + cZ * sz, -sZ * ct * sz + cZ * cz, -sZ * st),
            (st * cz, -st * sz, ct))


def _rotate(m, ra_deg, dec_deg, inverse=False):
    ra, dec = math.radians(ra_deg), math.radians(dec_deg)
    v = (math.cos(dec) * math.cos(ra), math.cos(dec) * math.sin(ra), math.sin(dec))
    if inverse:
        m = tuple(zip(*m))
    x, y, zz = (sum(m[i][k] * v[k] for k in range(3)) for i in range(3))
    return math.degrees(math.atan2(y, x)) % 360.0, math.degrees(math.asin(max(-1.0, min(1.0, zz))))


def j2000_to_jnow(ra_deg, dec_deg, jd=None):
    """Precess a J2000 position to the equator and equinox of date (IAU 1976).

    Args:
        ra_deg (float): right ascension, J2000 deg.
        dec_deg (float): declination, J2000 deg.
        jd (float | None): UTC Julian date of the equinox (None: now).

    Returns:
        tuple[float, float]: (ra, dec) of date, deg.
    """
    return _rotate(_matrix(jd or julian_day()), ra_deg, dec_deg)


def jnow_to_j2000(ra_deg, dec_deg, jd=None):
    """Precess a position of date back to J2000 (IAU 1976).

    Args:
        ra_deg (float): right ascension of date, deg.
        dec_deg (float): declination of date, deg.
        jd (float | None): UTC Julian date of the equinox (None: now).

    Returns:
        tuple[float, float]: (ra, dec), J2000 deg.
    """
    return _rotate(_matrix(jd or julian_day()), ra_deg, dec_deg, inverse=True)


def sidereal_deg(jd, lon_east_deg):
    """Local mean sidereal time (IAU 1982 GMST, Meeus 12.4).

    Args:
        jd (float): UTC Julian date.
        lon_east_deg (float): longitude, deg, east positive.

    Returns:
        float: sidereal time, deg (0 .. 360).
    """
    t = (jd - J2000_JD) / 36525.0
    gmst = (280.46061837 + 360.98564736629 * (jd - J2000_JD) + 0.000387933 * t * t
            - t ** 3 / 38710000.0)
    return (gmst + lon_east_deg) % 360.0


class Mount:
    """The mount device of an INDI client (the first with the TELESCOPE interface)."""

    def __init__(self, client, device=None, timeout=10.0):
        """The mount, not yet connected.

        Args:
            client (indi.Client): connected INDI client.
            device (str | None): the mount's device name (None: the first with the TELESCOPE interface).
            timeout (float): wait for such a device, s.

        Raises:
            RuntimeError: no mount among the INDI devices.
        """
        self.client = client
        self.device = device or client.find_device(TELESCOPE, timeout)
        if self.device is None:
            raise RuntimeError("no mount among the INDI devices")
        self._untrack = None            # a goto without tracking: switch it off once there

    # ---- connection, site, time ----
    def set_link(self, mode="", port="", timeout=5.0):
        """How the driver reaches the mount, before connecting.

        Args:
            mode (str): 'usb' (serial), 'wifi' (TCP) or '' (the driver's default; the AM5 driver's is Wi-Fi).
            port (str): usb: a serial device, or '' for the listed system port named ZWO, else the only one
                listed (the driver's auto search stays on); wifi: 'host' or 'host:port' of the mount ('': the
                driver's, the AM5's own hotspot 192.168.4.1:4030).
            timeout (float): wait for the driver's properties, s each.

        Returns:
            str | None: the port or address used, if known.
        """
        c, dev = self.client, self.device
        if mode and c.wait_property(dev, "CONNECTION_MODE", timeout):
            want = "CONNECTION_SERIAL" if mode == "usb" else "CONNECTION_TCP"
            if want in (c.switch(dev, "CONNECTION_MODE") or {}):
                c.set_switch(dev, "CONNECTION_MODE", {want: True})
        if mode == "wifi":
            if not c.wait_property(dev, "DEVICE_ADDRESS", timeout):
                return None
            if port:
                host, _, tcp = port.partition(":")
                tcp = tcp or (c.text(dev, "DEVICE_ADDRESS") or {}).get("PORT", "")
                c.set_text(dev, "DEVICE_ADDRESS", {"ADDRESS": host, "PORT": tcp})
            a = c.text(dev, "DEVICE_ADDRESS") or {}
            return f"{a.get('ADDRESS', '')}:{a.get('PORT', '')}"
        if not c.wait_property(dev, "DEVICE_PORT", timeout):
            return None
        if port:
            c.set_text(dev, "DEVICE_PORT", {"PORT": port})
            return port
        c.wait_property(dev, "SYSTEM_PORTS", 2.0)
        ports = list(c.switch(dev, "SYSTEM_PORTS") or {})
        pick = next((p for p in ports if "zwo" in p.lower()), ports[0] if len(ports) == 1 else None)
        if pick:
            c.set_switch(dev, "SYSTEM_PORTS", {pick: True})
            c.wait(lambda: (c.text(dev, "DEVICE_PORT") or {}).get("PORT", "").endswith(pick)
                   or pick in (c.text(dev, "DEVICE_PORT") or {}).get("PORT", ""), 2.0)
        return (c.text(dev, "DEVICE_PORT") or {}).get("PORT")

    def connect(self, timeout=20.0):
        """Connect the driver to the mount and wait for its coordinates.

        Args:
            timeout (float): wait for the connection and for the coordinates, s each.

        Returns:
            Mount: itself.

        Raises:
            RuntimeError: the driver did not connect.
        """
        if not self.client.connect_device(self.device, timeout):
            raise RuntimeError(f"{self.device}: could not connect")
        self.client.wait_property(self.device, "EQUATORIAL_EOD_COORD", timeout)
        return self

    def set_site(self, lat, lon, elev_m=0.0):
        """Give the mount the site, where the driver takes it.

        Args:
            lat (float): latitude, deg, north positive.
            lon (float): longitude, deg, east positive (INDI wants 0 .. 360 east).
            elev_m (float): elevation, m.
        """
        if self.client.get(self.device, "GEOGRAPHIC_COORD") is not None:
            self.client.set_number(self.device, "GEOGRAPHIC_COORD",
                                   {"LAT": lat, "LONG": lon % 360.0, "ELEV": elev_m or 0.0})

    def set_time(self, when=None):
        """Give the mount the UTC time (offset 0), where the driver takes it.

        Args:
            when (datetime.datetime | None): aware time (None: now).
        """
        when = (when or datetime.now(timezone.utc)).astimezone(timezone.utc)
        if self.client.get(self.device, "TIME_UTC") is not None:
            self.client.set_text(self.device, "TIME_UTC",
                                 {"UTC": when.strftime("%Y-%m-%dT%H:%M:%S"), "OFFSET": "0"})

    # ---- state ----
    def _j2000_property(self):
        return self.client.get(self.device, "EQUATORIAL_COORD") is not None

    def position(self):
        """Where the mount points.

        Returns:
            tuple[float, float] | None: (ra, dec), J2000 deg; None when not known.
        """
        if self._j2000_property():
            v = self.client.number(self.device, "EQUATORIAL_COORD")
            return (v["RA"] * 15.0, v["DEC"]) if v else None
        v = self.client.number(self.device, "EQUATORIAL_EOD_COORD")
        return jnow_to_j2000(v["RA"] * 15.0, v["DEC"]) if v else None

    def slewing(self):
        """Whether a goto is under way (the coordinates' state is Busy).

        Returns:
            bool: True while slewing.
        """
        name = "EQUATORIAL_COORD" if self._j2000_property() else "EQUATORIAL_EOD_COORD"
        return self.client.state(self.device, name) == "Busy"

    def tracking(self):
        """Whether the mount tracks.

        Without TELESCOPE_TRACK_STATE (indi_lx200generic) an LX200 "Alignment" switch stands in: Land = not
        tracking, Polar / AltAz = tracking (the GM K150 maps :AL# / :AP# to RA tracking off / on; the driver
        reads it from <ACK> on connect, a change on the hand box is not seen).

        Returns:
            bool | None: True / False; None when the driver can neither report nor switch tracking.
        """
        sw = self.client.switch(self.device, "TELESCOPE_TRACK_STATE")
        if sw is not None:
            return bool(sw.get("TRACK_ON"))
        al = self.client.switch(self.device, ALIGNMENT)
        if al is not None and "Land" in al:
            return not al.get("Land")
        return None

    def parked(self):
        """Whether the driver reports the mount as parked.

        Returns:
            bool: True when parked; False also when the driver has no park.
        """
        return bool((self.client.switch(self.device, "TELESCOPE_PARK") or {}).get("PARK"))

    def status(self):
        """Everything the GUI shows, in one dict.

        Returns:
            dict: device, connected, ra, dec (J2000 deg or None), slewing (also while homing), tracking
            (None: not known), parked, can_home, message (the newest INDI message).
        """
        pos = self.position()
        return {"device": self.device, "connected": bool(
                    (self.client.switch(self.device, "CONNECTION") or {}).get("CONNECT")),
                "ra": pos[0] if pos else None, "dec": pos[1] if pos else None,
                "slewing": self.slewing() or self.homing(), "tracking": self.tracking(),
                "parked": self.parked(), "can_home": self.can_home(),
                "message": self.client.messages[-1][1] if self.client.messages else ""}

    # ---- motion ----
    def _send_coords(self, ra_deg, dec_deg):
        if self._j2000_property():
            self.client.set_number(self.device, "EQUATORIAL_COORD", {"RA": ra_deg / 15.0, "DEC": dec_deg})
        else:
            ra, dec = j2000_to_jnow(ra_deg, dec_deg)
            self.client.set_number(self.device, "EQUATORIAL_EOD_COORD", {"RA": ra / 15.0, "DEC": dec})

    def goto(self, ra_deg, dec_deg, track=True):
        """Slew to a J2000 position; returns at once.

        Args:
            ra_deg (float): right ascension, J2000 deg.
            dec_deg (float): declination, J2000 deg.
            track (bool): False switches tracking off once there (pre-point).
        """
        self.client.set_switch(self.device, "ON_COORD_SET", {"TRACK": True})
        self._send_coords(ra_deg, dec_deg)
        self._untrack = None
        if not track:
            self._untrack = threading.Thread(target=self._track_off_after_slew, daemon=True)
            self._untrack.start()

    def _track_off_after_slew(self, timeout=600.0):
        self.client.wait(lambda: self.slewing(), 3.0)              # the slew has started
        if self.client.wait(lambda: not self.slewing(), timeout):
            self.set_tracking(False)

    def wait_slew(self, timeout=600.0):
        """Block until a slew has ended.

        Args:
            timeout (float): at most this long, s.

        Returns:
            bool: True when it has ended; False at the timeout or when the connection is lost.
        """
        time.sleep(0.5)
        return self.client.wait(lambda: not self.slewing(), timeout)

    def sync(self, ra_deg, dec_deg):
        """Tell the mount it points at this J2000 position (from a plate solve).

        Args:
            ra_deg (float): right ascension, J2000 deg.
            dec_deg (float): declination, J2000 deg.
        """
        for hook in SYNC_HOOKS:
            hook(ra_deg, dec_deg)
        self.client.set_switch(self.device, "ON_COORD_SET", {"SYNC": True})
        self._send_coords(ra_deg, dec_deg)
        self.client.wait(lambda: not self.slewing(), 5.0)
        self.client.set_switch(self.device, "ON_COORD_SET", {"TRACK": True})

    # ---- manual motion (jog) ----
    JOG = {"N": ("TELESCOPE_MOTION_NS", "MOTION_NORTH"), "S": ("TELESCOPE_MOTION_NS", "MOTION_SOUTH"),
           "W": ("TELESCOPE_MOTION_WE", "MOTION_WEST"), "E": ("TELESCOPE_MOTION_WE", "MOTION_EAST")}

    def rates(self):
        """The driver's slew rates (AM5: 0.25x .. 1440x sidereal).

        Returns:
            tuple[list[tuple[str, str]], str | None]: ([(element, label)], the current element); ([], None)
            when the driver has none.
        """
        prop = self.client.get(self.device, "TELESCOPE_SLEW_RATE")
        if prop is None:
            return [], None
        return ([(k, prop.labels.get(k, k)) for k in prop.values],
                next((k for k, on in prop.values.items() if on), None))

    def set_rate(self, element):
        """Choose the slew rate of the manual motion.

        Args:
            element (str): one of the elements of rates().
        """
        self.client.set_switch(self.device, "TELESCOPE_SLEW_RATE", {element: True})

    def jog(self, direction, on):
        """Move at the slew rate while on.

        Args:
            direction (str): 'N', 'S', 'W' or 'E'.
            on (bool): True starts the motion, False stops that axis.
        """
        name, element = self.JOG[direction]
        prop = self.client.get(self.device, name)
        if prop is None:
            return
        self.client.set_switch(self.device, name, {element: True} if on else {k: False for k in prop.values})

    def stop_jog(self):
        """Stop the manual motion of both axes."""
        for name in ("TELESCOPE_MOTION_NS", "TELESCOPE_MOTION_WE"):
            prop = self.client.get(self.device, name)
            if prop is not None and any(prop.values.values()):
                self.client.set_switch(self.device, name, {k: False for k in prop.values})

    # ---- guide pulses (the star lock) ----
    GUIDE = {"N": ("TELESCOPE_TIMED_GUIDE_NS", "TIMED_GUIDE_N", "TIMED_GUIDE_S"),
             "S": ("TELESCOPE_TIMED_GUIDE_NS", "TIMED_GUIDE_S", "TIMED_GUIDE_N"),
             "W": ("TELESCOPE_TIMED_GUIDE_WE", "TIMED_GUIDE_W", "TIMED_GUIDE_E"),
             "E": ("TELESCOPE_TIMED_GUIDE_WE", "TIMED_GUIDE_E", "TIMED_GUIDE_W")}

    def can_guide(self):
        """Whether the driver takes timed guide pulses (INDI's guider interface).

        Returns:
            bool: True when it has them for both axes.
        """
        return all(self.client.get(self.device, n) is not None
                   for n in ("TELESCOPE_TIMED_GUIDE_NS", "TELESCOPE_TIMED_GUIDE_WE"))

    def guide_rate(self):
        """The guide rates, x sidereal.

        Returns:
            tuple[float | None, float | None] | None: (west / east, north / south); None when the driver has
            none.
        """
        v = self.client.number(self.device, "GUIDE_RATE")
        if not v:
            return None
        if "RATE" in v:                         # one rate for both axes (the AM5 driver)
            return v["RATE"], v["RATE"]
        return v.get("GUIDE_RATE_WE"), v.get("GUIDE_RATE_NS")

    def pulse(self, direction, ms):
        """Move at the guide rate for a time (the mount times it).

        Args:
            direction (str): 'N', 'S', 'W' or 'E'.
            ms (float): length of the pulse, ms.
        """
        name, on, off = self.GUIDE[direction]
        self.client.set_number(self.device, name, {on: float(ms), off: 0.0})

    def set_tracking(self, on):
        """Switch tracking, or its stand-in, the LX200 "Alignment" switch (see tracking()); nothing without.

        Args:
            on (bool): tracking on / off.
        """
        if self.client.get(self.device, "TELESCOPE_TRACK_STATE") is not None:
            self.client.set_switch(self.device, "TELESCOPE_TRACK_STATE",
                                   {"TRACK_ON": True} if on else {"TRACK_OFF": True})
        elif "Land" in (self.client.switch(self.device, ALIGNMENT) or {}):
            self.client.set_switch(self.device, ALIGNMENT, {"Polar": True} if on else {"Land": True})

    def abort(self):
        """Stop every motion."""
        self.client.set_switch(self.device, "TELESCOPE_ABORT_MOTION", {"ABORT": True})

    # home: INDI 2's standard TELESCOPE_HOME (FIND / SET / GO), else a driver's own GO_HOME (the
    # AM5 driver of INDI 1.9); the element to switch on is read from the driver
    HOME_PROPERTIES = ("TELESCOPE_HOME", "GO_HOME")

    def _home_property(self):
        for name in self.HOME_PROPERTIES:
            prop = self.client.get(self.device, name)
            if prop is not None and prop.values:
                return prop
        return None

    def can_home(self):
        """Whether the driver offers a home position.

        Returns:
            bool: True when it does.
        """
        return self._home_property() is not None

    def homing(self):
        """Whether the mount is on its way home.

        Returns:
            bool: True while it is.
        """
        prop = self._home_property()
        return prop is not None and prop.state == "Busy"

    def home(self):
        """Slew to the mount's home position.

        Raises:
            RuntimeError: the driver offers none.
        """
        prop = self._home_property()
        if prop is None:
            raise RuntimeError(f"{self.device}: the driver offers no home position")
        element = "GO" if "GO" in prop.values else next(iter(prop.values))
        self.client.set_switch(self.device, prop.name, {element: True})

    def park(self, on=True):
        """Park or unpark, where the driver can.

        Args:
            on (bool): True parks, False unparks.
        """
        if self.client.get(self.device, "TELESCOPE_PARK") is not None:
            self.client.set_switch(self.device, "TELESCOPE_PARK", {"PARK": True} if on else {"UNPARK": True})


# ---------------------------------------------------------------------------
# Coordinates as typed and shown
# ---------------------------------------------------------------------------
def parse_radec(text):
    """Coordinates as typed.

    '310.357 45.28' (degrees), '20:41:25.7 +45:16:49', '20 41 25.7 45 16 49' or
    '20h41m25.7s +45d16m49s'.

    Args:
        text (str): the text.

    Returns:
        tuple[float, float]: (ra, dec), deg.

    Raises:
        ValueError: none of these forms, or out of range.
    """
    s = text.strip().lower()
    for ch in "hmd°'\"s,":
        s = s.replace(ch, " ")
    s = s.replace(":", " ").replace("+", " +").replace("−", "-")
    parts = s.split()
    if len(parts) == 2:
        ra, dec = float(parts[0]), float(parts[1])
    elif len(parts) == 6 or (len(parts) > 3 and ":" in text):
        h, m, sec = (float(p) for p in parts[:3])
        d = [float(p) for p in parts[3:6]] + [0.0] * (6 - len(parts))
        sign = -1.0 if parts[3].startswith("-") else 1.0
        ra = 15.0 * (h + m / 60 + sec / 3600)
        dec = sign * (abs(d[0]) + d[1] / 60 + d[2] / 3600)
    else:
        raise ValueError(f"not RA Dec: {text!r}")
    if not (0 <= ra < 360 and -90 <= dec <= 90):
        raise ValueError(f"out of range: {text!r}")
    return ra, dec


def hms(ra_deg):
    """Right ascension as text, e.g. '20h41m25.7s'.

    Args:
        ra_deg (float): right ascension, deg.

    Returns:
        str: hours, minutes, seconds to 0.1 s.
    """
    h = (ra_deg % 360.0) / 15.0
    hh, rem = divmod(round(h * 36000), 36000)
    mm, ss = divmod(rem, 600)
    return f"{int(hh) % 24:02d}h{int(mm):02d}m{ss / 10:04.1f}s"


def dms(dec_deg):
    """Declination as text, e.g. '+45°16′49″'.

    Args:
        dec_deg (float): declination, deg.

    Returns:
        str: sign, degrees, minutes, seconds to 1".
    """
    sign = "-" if dec_deg < 0 else "+"
    dd, rem = divmod(round(abs(dec_deg) * 3600), 3600)
    mm, ss = divmod(rem, 60)
    return f"{sign}{int(dd):02d}°{int(mm):02d}′{int(ss):02d}″"


def altaz(ra_deg, dec_deg, lat, lon, when=None):
    """Altitude and azimuth of a J2000 position (no refraction).

    Args:
        ra_deg (float): right ascension, J2000 deg.
        dec_deg (float): declination, J2000 deg.
        lat (float): latitude, deg, north positive.
        lon (float): longitude, deg, east positive.
        when (datetime.datetime | None): UTC time (None: now).

    Returns:
        tuple[float, float]: (altitude, azimuth from north through east), deg.
    """
    jd = julian_day(when)
    ra, dec = j2000_to_jnow(ra_deg, dec_deg, jd)
    h = math.radians(sidereal_deg(jd, lon) - ra)
    phi, d = math.radians(lat), math.radians(dec)
    alt = math.asin(math.sin(phi) * math.sin(d) + math.cos(phi) * math.cos(d) * math.cos(h))
    az = math.atan2(-math.sin(h) * math.cos(d),
                    math.cos(phi) * math.sin(d) - math.sin(phi) * math.cos(d) * math.cos(h))
    return math.degrees(alt), math.degrees(az) % 360.0


def position_angle(ra1, dec1, ra2, dec2):
    """Position angle of the second position seen from the first.

    Args:
        ra1 (float): right ascension of the first, deg.
        dec1 (float): its declination, deg.
        ra2 (float): right ascension of the second, deg.
        dec2 (float): its declination, deg.

    Returns:
        float: position angle, deg (0 .. 360, north through east).
    """
    a1, d1, a2, d2 = (math.radians(v) for v in (ra1, dec1, ra2, dec2))
    y = math.sin(a2 - a1) * math.cos(d2)
    x = math.cos(d1) * math.sin(d2) - math.sin(d1) * math.cos(d2) * math.cos(a2 - a1)
    return math.degrees(math.atan2(y, x)) % 360.0


def offset_by(ra, dec, pa_deg, sep_deg):
    """The position sep_deg away from (ra, dec) towards a position angle.

    Args:
        ra (float): right ascension, deg.
        dec (float): declination, deg.
        pa_deg (float): position angle, deg (north through east).
        sep_deg (float): distance, deg.

    Returns:
        tuple[float, float]: (ra, dec), deg.
    """
    a, d, p, s = (math.radians(v) for v in (ra, dec, pa_deg, sep_deg))
    d2 = math.asin(max(-1.0, min(1.0, math.sin(d) * math.cos(s) + math.cos(d) * math.sin(s) * math.cos(p))))
    a2 = a + math.atan2(math.sin(p) * math.sin(s) * math.cos(d), math.cos(s) - math.sin(d) * math.sin(d2))
    return math.degrees(a2) % 360.0, math.degrees(d2)


def separation(ra1, dec1, ra2, dec2):
    """Angle between two positions.

    Args:
        ra1 (float): right ascension of the first, deg.
        dec1 (float): its declination, deg.
        ra2 (float): right ascension of the second, deg.
        dec2 (float): its declination, deg.

    Returns:
        float: the angle, deg.
    """
    a1, d1, a2, d2 = (math.radians(v) for v in (ra1, dec1, ra2, dec2))
    c = math.sin(d1) * math.sin(d2) + math.cos(d1) * math.cos(d2) * math.cos(a1 - a2)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))
