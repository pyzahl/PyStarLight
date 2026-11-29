"""Where the camera's files go: one folder per observing night, inside it one per target.

    <root>/                     [paths] data_root (default ~/PyStarLightData), --record-dir, or
                                the camera window's Folder field
      <session>/                UTC date (YYYY-MM-DD) of the night's sunset at the site
        session.log             the night's notes: target folders, gotos, syncs, recordings
        *_lock.csv, *_photolog.csv ...   the night's other logs
        tmp/                    stacks made only for a plate solve (Solve & sync, Center, polar
                                alignment) and their solver files
        <target>/               recordings, live stacks, photos of that target / sky region

The session: during the night (the Sun below the horizon since its last setting) the UTC date
of that sunset, so a night across UTC midnight stays one folder; by day the day's own date
(the UTC date of its local noon, halfway between sunrise and sunset: the local calendar date at
any longitude), so daytime observing (the Sun, the Moon by day) is filed under that day, also
where the sunset falls after 00 UTC. The site is the GPS fix, else [observer] (no site, polar day
or night: the UTC date of now).

A new target folder starts when a new target name is typed (the Recording panel's asteroid /
star), or a goto lands at least NEW_REGION_DEG away from the current folder's position (with the
goto's target name, else the position as RA0347+2406). Jogs, Click & center and re-centering
stay in the folder; a goto back within NEW_REGION_DEG of an earlier folder of the night reuses
it. The night's folders are remembered in <session>/regions.json (also across restarts).

Standard library only (the Pi's system Python), like the rest of capture/.
"""
import json
import math
import os
import re
import threading
import time
from datetime import datetime, timezone

DEFAULT_ROOT = "~/PyStarLightData"
NEW_REGION_DEG = 2.0                 # a goto this far from the current folder: a new one
SUN_SET_ALT = -0.833                 # sunset / sunrise: upper limb on the horizon, refraction
SESSION_CACHE_S = 60.0


# ---------------------------------------------------------------------------
# The Sun (low precision, ~0.01 deg: plenty for a date)
# ---------------------------------------------------------------------------
def sun_altitude(lat, lon, t):
    """Altitude (deg) of the Sun's centre at unix time t, for latitude / longitude (east +)."""
    n = t / 86400.0 + 2440587.5 - 2451545.0                     # days from J2000.0
    L = math.radians((280.460 + 0.9856474 * n) % 360.0)
    g = math.radians((357.528 + 0.9856003 * n) % 360.0)
    lam = L + math.radians(1.915) * math.sin(g) + math.radians(0.020) * math.sin(2 * g)
    eps = math.radians(23.439 - 4e-7 * n)
    ra = math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam))
    dec = math.asin(math.sin(eps) * math.sin(lam))
    gmst = math.radians((280.46061837 + 360.98564736629 * n) % 360.0)
    h = gmst + math.radians(lon) - ra
    phi = math.radians(lat)
    return math.degrees(math.asin(math.sin(phi) * math.sin(dec)
                                  + math.cos(phi) * math.cos(dec) * math.cos(h)))


def sun_events(lat, lon, t0, t1, step=600.0):
    """[(t, 'set' | 'rise')] between unix times t0 and t1, to ~10 s."""
    out = []
    a0 = sun_altitude(lat, lon, t0) - SUN_SET_ALT
    t = t0
    while t < t1:
        t2 = min(t + step, t1)
        a2 = sun_altitude(lat, lon, t2) - SUN_SET_ALT
        if (a0 > 0) != (a2 > 0):
            lo, hi, alo = t, t2, a0
            while hi - lo > 10.0:
                mid = 0.5 * (lo + hi)
                am = sun_altitude(lat, lon, mid) - SUN_SET_ALT
                if (am > 0) == (alo > 0):
                    lo, alo = mid, am
                else:
                    hi = mid
            out.append((0.5 * (lo + hi), "set" if a0 > 0 else "rise"))
        t, a0 = t2, a2
    return out


def session_time(lat, lon, now=None):
    """(unix time whose UTC date names the session, 'night' | 'day') -- see the module doc --
    or None when the Sun neither rises nor sets around now (polar day / night)."""
    now = time.time() if now is None else now
    ev = sun_events(lat, lon, now - 36 * 3600, now + 36 * 3600)
    last_set = max((t for t, k in ev if k == "set" and t <= now), default=None)
    last_rise = max((t for t, k in ev if k == "rise" and t <= now), default=None)
    if last_set is not None and (last_rise is None or last_set > last_rise):
        return last_set, "night"                          # night: since this sunset
    next_set = min((t for t, k in ev if k == "set" and t > now), default=None)
    if last_rise is not None and next_set is not None:
        return 0.5 * (last_rise + next_set), "day"        # day: its local noon
    return None


def session_sunset(lat, lon, now=None):
    """Unix time of the sunset that began the night now in progress (None by day)."""
    s = session_time(lat, lon, now)
    return s[0] if s and s[1] == "night" else None


def session_name(site, now=None):
    """'YYYY-MM-DD' of the session (see the module doc); without a site the UTC date of now."""
    now = time.time() if now is None else now
    s = session_time(site[0], site[1], now) if site else None
    return datetime.fromtimestamp(now if s is None else s[0], timezone.utc).strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------
def safe_name(text):
    """A folder name from a target name: spaces to '_', only letters, digits and - + _ . kept."""
    s = re.sub(r"\s+", "_", str(text).strip())
    s = re.sub(r"[^A-Za-z0-9+\-_.]", "", s)
    s = re.sub(r"_+", "_", s).strip("._")
    return s[:80]


def region_name(ra, dec):
    """'RA0347+2406': the position of a field without a name (J2000 deg)."""
    m = int(round((ra % 360.0) / 15.0 * 60.0)) % (24 * 60)
    d = int(round(abs(dec) * 60.0))
    return f"RA{m // 60:02d}{m % 60:02d}{'-' if dec < 0 else '+'}{d // 60:02d}{d % 60:02d}"


def separation(ra1, dec1, ra2, dec2):
    a1, d1, a2, d2 = (math.radians(v) for v in (ra1, dec1, ra2, dec2))
    c = math.sin(d1) * math.sin(d2) + math.cos(d1) * math.cos(d2) * math.cos(a1 - a2)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


# ---------------------------------------------------------------------------
# The layout
# ---------------------------------------------------------------------------
class DataLayout:
    """The folders of the night (see the module doc). site: () -> (lat, lon, ...) or None."""

    def __init__(self, root=DEFAULT_ROOT, site=lambda: None, clock=time.time):
        self.root = root
        self.site, self.clock = site, clock
        self.lock = threading.Lock()
        self._session = None             # (name, computed at)
        self._loaded = None              # session whose regions are in memory
        self.regions = []                # [{"name", "ra", "dec"}] of the night, in order
        self.current = None              # index into regions

    # ---- folders ----
    def root_dir(self):
        return os.path.abspath(os.path.expanduser(self.root or DEFAULT_ROOT))

    def session(self):
        now = self.clock()
        if self._session is None or now - self._session[1] > SESSION_CACHE_S:
            try:
                site = self.site()
            except Exception:
                site = None
            self._session = (session_name(site, now), now)
        return self._session[0]

    def session_dir(self, make=True):
        d = os.path.join(self.root_dir(), self.session())
        if make:
            os.makedirs(d, exist_ok=True)
        return d

    def tmp_dir(self):
        d = os.path.join(self.session_dir(), "tmp")
        os.makedirs(d, exist_ok=True)
        return d

    def target_dir(self):
        """The current target's folder (made); 'untitled' before any name or goto."""
        with self.lock:
            self._load()
            name = self.regions[self.current]["name"] if self.current is not None else "untitled"
        d = os.path.join(self.session_dir(), name)
        os.makedirs(d, exist_ok=True)
        return d

    def target_name(self):
        with self.lock:
            self._load()
            return self.regions[self.current]["name"] if self.current is not None else None

    # ---- the night's notes ----
    def log(self, text):
        """One line in <session>/session.log: UTC time and the text."""
        stamp = datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            with open(os.path.join(self.session_dir(), "session.log"), "a") as f:
                f.write(f"{stamp}  {text}\n")
        except OSError as e:
            print(f"session log: {e}")

    # ---- target folders ----
    def set_name(self, text):
        """A target name typed (Recording panel): its folder from now on (an earlier one of that
        name tonight is reused). Empty: no change."""
        name = safe_name(text)
        if not name:
            return
        with self.lock:
            self._load()
            if self.current is not None and self.regions[self.current]["name"] == name:
                return
            i = next((k for k, r in enumerate(self.regions) if r["name"] == name), None)
            if i is None:
                self.regions.append({"name": name, "ra": None, "dec": None})
                i = len(self.regions) - 1
            self.current = i
            self._save()
        self.log(f"target folder {name} (name)")

    def note_goto(self, ra, dec, name=""):
        """A goto to (ra, dec) J2000 deg, of the named target if any: a new folder when it is
        NEW_REGION_DEG or more from the current folder's position (see the module doc)."""
        with self.lock:
            self._load()
            cur = self.regions[self.current] if self.current is not None else None
            if cur is not None and cur["ra"] is None:          # named, not yet placed: here it is
                cur["ra"], cur["dec"] = ra, dec
                self._save()
                return
            if cur is not None and separation(cur["ra"], cur["dec"], ra, dec) < NEW_REGION_DEG:
                return                                         # re-centering, a small hop
            near = [(separation(r["ra"], r["dec"], ra, dec), k) for k, r in enumerate(self.regions)
                    if r["ra"] is not None]
            near = [x for x in near if x[0] < NEW_REGION_DEG]
            if near:
                self.current = min(near)[1]                     # back to an earlier field
                self._save()
                what = f"{self.regions[self.current]['name']} (back)"
            else:
                base = safe_name(name) or region_name(ra, dec)
                taken = {r["name"] for r in self.regions}
                new, n = base, 2
                while new in taken:
                    new, n = f"{base}-{n}", n + 1
                self.regions.append({"name": new, "ra": ra, "dec": dec})
                self.current = len(self.regions) - 1
                self._save()
                what = f"{new} (goto)"
        self.log(f"target folder {what}")

    # ---- regions.json (the lock is held) ----
    def _load(self):
        s = self.session()
        if self._loaded == s:
            return
        self._loaded, self.regions, self.current = s, [], None
        try:
            with open(os.path.join(self.session_dir(make=False), "regions.json")) as f:
                data = json.load(f)
            self.regions = [r for r in data.get("regions", []) if r.get("name")]
            c = data.get("current")
            self.current = c if isinstance(c, int) and 0 <= c < len(self.regions) else None
        except (OSError, ValueError):
            pass

    def _save(self):
        try:
            with open(os.path.join(self.session_dir(), "regions.json"), "w") as f:
                json.dump({"regions": self.regions, "current": self.current}, f, indent=1)
        except OSError as e:
            print(f"regions.json: {e}")
