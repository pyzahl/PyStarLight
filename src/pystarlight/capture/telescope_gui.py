"""The camera window's telescope docks (Qt dock widgets: docked beside the side panel, or
pulled out as windows of their own; hidden when not needed, the arrangement remembered).

NEW CODE. MountDock: the INDI connection (drivers picked from the installed ones, our own
indiserver or one already running, config [indi]), the mount's position (J2000, alt / az at the
GPS or config site), goto / goto without tracking / sync / tracking / abort / park, and the
plate-solve loop: Solve & sync (new stack -> solve -> sync) and Center (goto, solve & sync,
goto again until within CENTER_TOLERANCE_DEG, at most CENTER_ROUNDS times). Network and
slews run in threads; the dock polls its state twice a second. The focuser shares the
connection (`focuser`, shown in focuser_gui.py's window); a focuser alone (no mount driver)
connects too.
"""
import threading
import time

from . import bodies, indi, localconfig, sim_cam, starnames, station_header
from . import focuser as fc
from . import mount as mt
from .qt import QtCore, QtWidgets

CENTER_TOLERANCE_DEG = 1 / 60
CENTER_ROUNDS = 4
JOB_STEP_TIMEOUT_S = 600        # a stack or plate solve that takes longer: the job gives up
# after a goto, before the stack: the mount at rest and its reported position caught up (INDI
# polls the LX200 about once a second; a stack started early is centred short of the target,
# the sync then puts the mount's coordinates off by that much and the next goto overshoots)
SETTLE_S = 3.0
NO_DRIVER = "(none)"
JOG_BUTTON_PX = 36


def driver_combo(entries, current):
    """A combo box of INDI drivers plus '(none)', with `current` selected.

    A current driver that is not installed here is kept in the list: a remote server may have it.

    Args:
        entries (list[tuple[str, str]]): (label, executable) of the installed drivers.
        current (str | None): executable to select; None or '' selects '(none)'.

    Returns:
        QtWidgets.QComboBox: the combo, the executable as each entry's data.
    """
    combo = QtWidgets.QComboBox()
    combo.addItem(NO_DRIVER, "")
    for label, exe in sorted(entries, key=lambda e: (e[0].lower(), e[1])):
        combo.addItem(f"{label}  ({exe})", exe)
    if current and combo.findData(current) < 0:
        combo.addItem(f"{current}  (not installed here)", current)
    combo.setCurrentIndex(max(0, combo.findData(current or "")))
    narrow(combo)
    # a drop-down list that scrolls (Fusion's popup over the box runs off a small screen)
    combo.setStyleSheet("QComboBox { combobox-popup: 0; }")
    combo.setMaxVisibleItems(15)
    return combo


def narrow(combo, chars=10):
    """Keep a combo box from widening the panel to its longest entry (the list still shows it).

    Args:
        combo (QtWidgets.QComboBox): the combo box.
        chars (int): its width, in characters.
    """
    combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(chars)
    combo.view().setMinimumWidth(260)


def motion(st):
    """What the mount does, in words.

    Args:
        st (dict): the mount's status().

    Returns:
        str: 'slewing', 'parked', 'tracking', 'not tracking' or 'tracking not reported'.
    """
    return ("slewing" if st["slewing"] else "parked" if st["parked"] else
            "tracking" if st["tracking"] else
            "tracking not reported" if st["tracking"] is None else "not tracking")


class MountDock(QtWidgets.QDockWidget):
    def __init__(self, main):
        """Build the Mount dock and its INDI settings dialog from the config's [indi], start the 500 ms timer.

        Args:
            main (MainWindow): the camera window.
        """
        super().__init__("Mount", main)
        self.setObjectName("dock_mount")         # saveState / restoreState
        self.main = main
        self.cfg = {"mount_driver": "", "focuser_driver": "", "start_server": True,
                    "host": "localhost", "port": indi.PORT, "mount_connection": "usb", "mount_port": "",
                    **localconfig.section("indi")}
        self.server = self.client = self.mount = None
        self.focuser = None                      # the Focuser window's, on the same connection
        self.busy = ""                           # what a worker thread is doing
        self.error = self.focus_error = ""
        self.job = None                          # Solve & sync / Center state
        self.drivers = indi.drivers_installed()

        self.make_settings_dialog()

        w = QtWidgets.QWidget()
        g = QtWidgets.QGridLayout(w)
        g.setContentsMargins(6, 6, 6, 6)
        g.setSpacing(4)
        r = 0
        self.connect_button = QtWidgets.QPushButton("Connect")
        self.connect_button.setToolTip("drivers, USB / Wi-Fi, server: menu INDI Telescope Controls, "
                                       "INDI settings")
        self.connect_button.clicked.connect(self.on_connect)
        self.state_label = QtWidgets.QLabel("not connected")
        self.state_label.setWordWrap(True)
        g.addWidget(self.connect_button, r, 0)
        g.addWidget(self.state_label, r, 1, 1, 2)
        r += 1

        self.pos_label = QtWidgets.QLabel("")
        self.pos_label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.pos_label.setWordWrap(True)
        g.addWidget(self.pos_label, r, 0, 1, 3)
        r += 1

        self.target_edit = QtWidgets.QLineEdit()
        self.target_edit.setPlaceholderText("target RA Dec J2000, Polaris, Moon, Jupiter...")
        self.target_edit.setToolTip("J2000: 20:41:25.9 +45:16:49, 20h41m25.9s +45d16m49s or degrees; "
                                    "a star's name (Polaris, Atlas, alf UMi) or the Moon / a planet: its "
                                    "position at the Goto")
        g.addWidget(self.target_edit, r, 0, 1, 3)
        r += 1
        self.from_target = QtWidgets.QPushButton("From target")
        self.from_target.setToolTip("the camera window's target (Recording panel, once looked up)")
        self.from_target.clicked.connect(self.on_from_target)
        self.from_solve = QtWidgets.QPushButton("From solve")
        self.from_solve.setToolTip("the centre of the last plate solve")
        self.from_solve.clicked.connect(self.on_from_solve)
        self.click_center = QtWidgets.QPushButton("Click && center")
        self.click_center.setToolTip(
            "then click a star (or anywhere) on the image: Center brings it to the middle (needs a "
            "plate solve of this field for scale and orientation, e.g. Solve & sync)")
        self.click_center.clicked.connect(self.on_click_center)
        g.addWidget(self.from_target, r, 0)
        g.addWidget(self.from_solve, r, 1)
        g.addWidget(self.click_center, r, 2)
        r += 1

        self.goto_button = QtWidgets.QPushButton("Goto")
        self.goto_button.clicked.connect(lambda: self.on_goto(track=True))
        self.goto_still = QtWidgets.QPushButton("Goto, still")
        self.goto_still.setToolTip("slew there and stop tracking (pre-pointing: the field drifts through)")
        self.goto_still.clicked.connect(lambda: self.on_goto(track=False))
        self.center_button = QtWidgets.QPushButton("Center")
        self.center_button.setToolTip(
            f"goto the target, then stack, plate-solve and sync, and go again until within "
            f"{CENTER_TOLERANCE_DEG * 60:g}′ (at most {CENTER_ROUNDS} rounds)")
        self.center_button.clicked.connect(self.on_center)
        g.addWidget(self.goto_button, r, 0)
        g.addWidget(self.goto_still, r, 1)
        g.addWidget(self.center_button, r, 2)
        r += 1
        self.sync_button = QtWidgets.QPushButton("Sync")
        self.sync_button.setToolTip("tell the mount it points at the target position")
        self.sync_button.clicked.connect(self.on_sync)
        self.solve_sync = QtWidgets.QPushButton("Solve && sync")
        self.solve_sync.setToolTip("a new stack, plate-solved, and the mount synced to its centre")
        self.solve_sync.clicked.connect(self.on_solve_sync)
        self.abort_button = QtWidgets.QPushButton("Abort")
        self.abort_button.setStyleSheet("font-weight: bold;")
        self.abort_button.setToolTip("stop any goto, slew, homing or jog")
        self.abort_button.clicked.connect(self.on_abort)
        g.addWidget(self.sync_button, r, 0)
        g.addWidget(self.solve_sync, r, 1)
        g.addWidget(self.abort_button, r, 2)
        r += 1

        # the jog cross; its background shows tracking (green) / not tracking (red)
        self.jog_frame = QtWidgets.QFrame()
        self.jog_frame.setObjectName("jog")
        jg = QtWidgets.QGridLayout(self.jog_frame)
        jg.setContentsMargins(8, 8, 8, 8)
        jg.setSpacing(4)
        self.rate_combo = QtWidgets.QComboBox()
        self.rate_combo.setToolTip("jog speed (the driver's rates, x sidereal)")
        self.rate_combo.activated.connect(self.on_rate)
        narrow(self.rate_combo, 5)
        self.rate_combo.view().setMinimumWidth(90)
        jg.addWidget(self.rate_combo, 1, 1, QtCore.Qt.AlignCenter)
        self.jog_buttons = {}
        for d, (row, col) in {"N": (0, 1), "W": (1, 0), "E": (1, 2), "S": (2, 1)}.items():
            b = QtWidgets.QPushButton(d)
            b.setFixedSize(JOG_BUTTON_PX, JOG_BUTTON_PX)
            b.setStyleSheet("font-weight: bold;")
            b.setToolTip(f"hold to move {dict(N='north', S='south', W='west', E='east')[d]}")
            b.setAutoRepeat(False)
            b.pressed.connect(lambda d=d: self.on_jog(d, True))
            b.released.connect(lambda d=d: self.on_jog(d, False))
            jg.addWidget(b, row, col, QtCore.Qt.AlignCenter)
            self.jog_buttons[d] = b
        self.jogging = set()
        self.jog_frame.setSizePolicy(QtWidgets.QSizePolicy.Maximum, QtWidgets.QSizePolicy.Maximum)
        g.addWidget(self.jog_frame, r, 0, 1, 3, QtCore.Qt.AlignHCenter)
        r += 1
        self.track_check = QtWidgets.QCheckBox("Tracking")
        self.track_check.clicked.connect(lambda on: self.mount and self.mount.set_tracking(on))
        self.park_button = QtWidgets.QPushButton("Park")
        self.park_button.clicked.connect(self.on_park)
        self.home_button = QtWidgets.QPushButton("Home")
        self.home_button.setToolTip("slew to the mount's home position (when its driver offers one)")
        self.home_button.clicked.connect(self.on_home)
        g.addWidget(self.track_check, r, 0)
        g.addWidget(self.park_button, r, 1)
        g.addWidget(self.home_button, r, 2)
        r += 1
        self.msg_label = QtWidgets.QLabel("")
        self.msg_label.setWordWrap(True)
        self.msg_label.setStyleSheet("color: gray;")
        g.addWidget(self.msg_label, r, 0, 1, 3)
        g.setRowStretch(r + 1, 1)
        self.set_tint(None)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidget(w)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.setWidget(scroll)
        self.timer = QtCore.QTimer(self, timeout=self.poll, interval=500)
        self.timer.start()
        self.poll()

    # ---- INDI settings (a window of their own, menu INDI Telescope Controls) ----
    def make_settings_dialog(self):
        """Build the INDI settings dialog: drivers, connection, port, server."""
        d = self.settings_dialog = QtWidgets.QDialog(self.main)
        d.setWindowTitle("INDI settings")
        form = QtWidgets.QFormLayout(d)
        self.mount_combo = driver_combo(self.drivers.get("Telescopes", []), self.cfg.get("mount_driver"))
        self.focus_combo = driver_combo(self.drivers.get("Focusers", []), self.cfg.get("focuser_driver"))
        self.link_combo = QtWidgets.QComboBox()
        for text, data in (("USB (serial)", "usb"), ("Wi-Fi (TCP)", "wifi"), ("driver default", "")):
            self.link_combo.addItem(text, data)
        link = self.cfg.get("mount_connection", "usb")
        self.link_combo.setCurrentIndex(max(0, self.link_combo.findData(link if link is not None else "usb")))
        self.link_combo.setToolTip("how the driver reaches the mount (the AM5 driver's default is Wi-Fi)")
        self.port_edit = QtWidgets.QLineEdit(self.cfg.get("mount_port") or "")
        self.port_edit.setPlaceholderText("auto")
        self.port_edit.setToolTip("USB: serial port, e.g. /dev/ttyACM0; empty: the system port named ZWO, "
                                  "else the only one. Wi-Fi: the mount's host[:port], e.g. 192.168.1.50; "
                                  "empty: the driver's (the AM5's own hotspot 192.168.4.1:4030)")
        self.server_check = QtWidgets.QCheckBox("Start the INDI server here")
        self.server_check.setChecked(bool(self.cfg.get("start_server", True)))
        self.server_check.setToolTip("on: run indiserver with these drivers (stopped again on Disconnect "
                                     "and exit); off: connect to a server that already runs")
        host, port = self.cfg.get("host") or "localhost", self.cfg.get("port") or indi.PORT
        self.host_edit = QtWidgets.QLineEdit(f"{host}:{port}")
        self.host_edit.setToolTip("INDI server host:port")
        for c in (self.mount_combo, self.focus_combo):      # room here: the full driver names
            c.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToContents)
        form.addRow("Mount driver", self.mount_combo)
        form.addRow("Connection", self.link_combo)
        form.addRow("Port / address", self.port_edit)
        form.addRow("Focuser driver", self.focus_combo)
        form.addRow("", self.server_check)
        form.addRow("INDI server", self.host_edit)
        self.settings_note = QtWidgets.QLabel("Saved in the config's [indi] on Connect.")
        self.settings_note.setStyleSheet("color: gray;")
        form.addRow(self.settings_note)
        close = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        close.rejected.connect(d.hide)
        form.addRow(close)

    def show_settings(self):
        """The menu entry INDI settings: show the dialog, in front."""
        self.settings_dialog.show()
        self.settings_dialog.raise_()

    # ---- connection ----
    def on_connect(self):
        """The Connect / Disconnect button.

        Connect saves the INDI settings (into a config in use, never a new one), then in a thread starts
        the server if wanted, connects, and finds the mount (site and time set) and the focuser. Errors
        go to the message line.
        """
        if self.client is not None:
            self.disconnect_indi()
            return
        mount_drv, focus_drv = self.mount_combo.currentData(), self.focus_combo.currentData()
        host, _, port = self.host_edit.text().strip().rpartition(":")
        try:
            port = int(port)
        except ValueError:
            host, port = self.host_edit.text().strip(), indi.PORT
        host = host or "localhost"
        own = self.server_check.isChecked()
        link, link_port = self.link_combo.currentData(), self.port_edit.text().strip()
        if localconfig.config_path() is not None:      # only into a config in use, never a new one
            try:
                localconfig.update_section("indi", {"mount_driver": mount_drv, "focuser_driver": focus_drv,
                                                    "start_server": own, "host": host, "port": port,
                                                    "mount_connection": link, "mount_port": link_port})
            except Exception as e:
                print(f"[indi] not saved to the config: {e}")

        def work():
            try:
                if own:
                    if not (mount_drv or focus_drv):
                        raise RuntimeError("pick a mount (and / or focuser) driver first")
                    self.server = indi.Server([mount_drv, focus_drv], port=port).start()
                client = indi.Client(host, port).connect()
                self.client = client
                # a focuser alone is fine: the mount is then looked for only briefly
                mdev = client.find_device(indi.TELESCOPE, 15.0 if mount_drv or not focus_drv else 2.0)
                fdev = fc.find(client, 10.0 if focus_drv else 1.0)
                if mdev is None and fdev is None:
                    raise RuntimeError("no mount or focuser among the INDI devices")
                self.error = self.focus_error = ""
                if mdev is not None:
                    m = mt.Mount(client, mdev)
                    used = m.set_link(link, link_port)
                    if used:
                        print(f"mount: {m.device} on {used}")
                    m.connect()
                    site = self.site()
                    if site:
                        m.set_site(*site)
                    m.set_time()
                    self.mount = m
                if fdev is not None:                 # after the mount: a failing focuser can't hold it up
                    try:
                        self.focuser = fc.Focuser(client, fdev).connect(timeout=10.0)
                    except RuntimeError as e:
                        self.focus_error = str(e)
                if self.focuser is None:
                    why = self.focus_error or (f"no focuser from {focus_drv}." if focus_drv
                                               else "no focuser driver picked.")
                    self.focus_error = f"{why} {fc.usb_hint(focus_drv)}".strip()
            except Exception as e:
                self.error = str(e)
                self.disconnect_indi()
            self.busy = ""

        self.busy = "connecting..."
        threading.Thread(target=work, daemon=True).start()

    def disconnect_indi(self):
        """Stop a jog, close the connection and stop the INDI server if it was started here."""
        self.job = None
        if self.mount is not None and self.client is not None and self.client.connected:
            try:
                self.mount.stop_jog()
            except OSError:
                pass
        self.jogging = set()
        if self.client is not None:
            self.client.close()
        if self.server is not None:
            self.server.stop()
        self.client = self.server = self.mount = self.focuser = None

    def site(self):
        """The observing site: the GPS fix, else the config's [observer] site.

        Returns:
            tuple[float, float, float] | None: (latitude in deg, longitude in deg, altitude in m); None
                when neither is known.
        """
        meta = station_header.site_meta(self.main.c.gps, localconfig.section("observer"))
        if meta.get("latitude") is None or meta.get("longitude") is None:
            return None
        return meta["latitude"], meta["longitude"], meta.get("altitude") or 0.0

    # ---- target ----
    def target(self):
        """The target field as a J2000 position.

        RA Dec as typed, a star's proper name (offline table), the Moon or a planet (where it is now), a
        star named on the image by the last plate solve, or the target looked up in the stack panel (no
        network needed for any of them).

        Returns:
            tuple[float, float] | None: (ra, dec) J2000, deg; None when not understood (the reason goes
                to the message line).
        """
        text = self.target_edit.text()
        try:
            return mt.parse_radec(text)
        except ValueError:
            pass
        star = starnames.lookup(text)                # a star's proper name: offline table
        if star is not None:
            return starnames.position(star)
        if bodies.is_body(text):                     # the Moon / a planet: where it is now
            try:
                _, ra, dec = bodies.position(text, self.site())
                return ra, dec
            except Exception as e:
                self.error = str(e)
                return None
        found = self.named_star(text)
        if found is None:
            self.error = (f"'{text.strip()}' is neither RA Dec nor a star named on the image "
                          "(or the stack panel's target), a star's name, the Moon or a planet: "
                          "type RA Dec, e.g. "
                          "00:35:03 +04:02:07")
        return found

    def named_star(self, text):
        """Look a name up among the plate solve's named stars and the stack panel's target.

        Spaces, hyphens and case do not matter.

        Args:
            text (str): the star's name.

        Returns:
            tuple[float, float] | None: (ra, dec) J2000, deg; None if it is not there.
        """
        def key(s):
            return "".join(ch for ch in str(s).lower() if ch.isalnum())
        want = key(text)
        if not want:
            return None
        main = self.main
        found = getattr(main, "target_found", None)          # (as typed, catalogue name)
        if found and main.target_radec and want in (key(found[0]), key(found[1])):
            return tuple(main.target_radec)
        for m in getattr(main, "marks", None) or []:
            if m.get("ra") is not None and key(m.get("name", "")) == want:
                return m["ra"], m["dec"]
        return None

    def set_target(self, ra, dec):
        """Write a position into the target field.

        Args:
            ra (float): right ascension J2000, deg.
            dec (float): declination J2000, deg.
        """
        self.target_edit.setText(f"{mt.hms(ra).replace('h', ':').replace('m', ':').rstrip('s')} "
                                 f"{mt.dms(dec).replace('°', ':').replace('′', ':').rstrip('″')}")

    def on_from_target(self):
        """The From target button: the camera window's target into the target field.

        The Moon and planets go in by name (Goto / Sync compute the position then), others as RA Dec.
        """
        name = self.main.target_name()
        if bodies.is_body(name):                     # by name: Goto / Sync compute it then
            self.target_edit.setText(name)
        elif self.main.target_radec:
            self.set_target(*self.main.target_radec)
        else:
            self.error = ("no position for the target yet: Favorites, a plate solve that finds it, or "
                          "type RA Dec here")

    def on_from_solve(self):
        """The From solve button: the centre of the last plate solve into the target field."""
        sol = self.main.solution
        if sol:
            self.set_target(sol["center"]["ra"], sol["center"]["dec"])
        else:
            self.error = "no plate solution yet (Stack & plate solve, key s)"

    def on_click_center(self):
        """Arm the image: the next click there is centred (Center loop)."""
        sol = self.main.solution
        if self.mount is None:
            return
        if not sol or not sol.get("wcs"):
            self.error = "click & center: plate-solve this field first (Solve & sync)"
            return
        self.main.view.pick_callback = self.on_click_picked
        self.main.view.setCursor(QtCore.Qt.CrossCursor)
        self.error = "click on the image where to center"

    def click_target(self, x, y):
        """The J2000 target that brings a live-image pixel to the middle.

        Its offset from the image centre, taken through the last solution's WCS (scale, orientation), is
        applied to where the mount says it points (so a field moved since the solve still works).

        Args:
            x (float): clicked column of the live image, px.
            y (float): clicked row, px.

        Returns:
            tuple[tuple[float, float], float]: (ra, dec) J2000 in deg, and the offset from the middle in
                deg.

        Raises:
            RuntimeError: the mount reports no position.
        """
        from astropy.io import fits
        from astropy.wcs import WCS
        main, c = self.main, self.main.c
        w = WCS(fits.getheader(main.solution["wcs"]))
        rx, ry = c.region[:2]
        dx, dy = main.marks_shift
        sx, sy = main.marks_roi[0] - rx + dx, main.marks_roi[1] - ry + dy   # frame = stack + shift
        (ra_c, ra_p), (dec_c, dec_p) = w.wcs_pix2world([c.width / 2 - sx, x - sx],
                                                         [c.height / 2 - sy, y - sy], 0)
        sep = mt.separation(ra_c, dec_c, ra_p, dec_p)
        pa = mt.position_angle(ra_c, dec_c, ra_p, dec_p)
        here = self.mount.position()
        if here is None:
            raise RuntimeError("the mount reports no position")
        return mt.offset_by(*here, pa, sep), sep

    def on_click_picked(self, x, y):
        """The click after Click & center: its position becomes the target, then the Center loop runs.

        Args:
            x (float): clicked column of the live image, px.
            y (float): clicked row, px.
        """
        try:
            (ra, dec), sep = self.click_target(x, y)
        except Exception as e:
            self.error = f"click & center: {e}"
            return
        self.set_target(ra, dec)
        self.error = f"centering the clicked point ({sep * 60:.1f}′ from the middle)"
        self.on_center()

    # ---- motion ----
    def note_goto(self, t):
        """Tell the night's target folders and the session log about a goto.

        The folders follow the target (a new one 2 deg or more away, named after the target if it has a
        name, not for a typed RA Dec).

        Args:
            t (tuple[float, float]): the goto's (ra, dec) J2000, deg.
        """
        text = self.target_edit.text().strip()
        try:
            mt.parse_radec(text)
            name = ""                                   # typed coordinates: no name
        except ValueError:
            name = text
        layout = self.main.data_layout() if hasattr(self.main, "data_layout") else None
        if layout is not None:
            layout.note_goto(t[0], t[1], name)
            layout.log(f"goto {mt.hms(t[0])} {mt.dms(t[1])}{' ' + name if name else ''}")

    def note_sync(self, ra, dec, why):
        """Write a sync into the session log.

        Args:
            ra (float): right ascension J2000, deg.
            dec (float): declination J2000, deg.
            why (str): where the position is from ('target', 'plate solve').
        """
        layout = self.main.data_layout() if hasattr(self.main, "data_layout") else None
        if layout is not None:
            layout.log(f"sync {mt.hms(ra)} {mt.dms(dec)} ({why})")

    def on_goto(self, track=True):
        """The Goto and Goto, still buttons: slew to the target field's position.

        Args:
            track (bool): track there (Goto); False: stop tracking on arrival (Goto, still).
        """
        t = self.target()
        if self.mount is not None and t:
            self.note_goto(t)
            self.mount.goto(*t, track=track)
            self.error = ""

    def on_sync(self):
        """The Sync button: tell the mount (in a thread) that it points at the target position."""
        t = self.target()
        if self.mount is not None and t:
            self.note_sync(*t, "target")
            threading.Thread(target=self.mount.sync, args=t, daemon=True).start()

    def on_abort(self):
        """The Abort button: end Solve & sync / Center and stop any goto, slew, homing or jog."""
        self.job = None
        if self.mount is not None:
            self.jogging.clear()
            self.mount.stop_jog()
            self.mount.abort()

    def confirm(self, title, text):
        """A guard against a stray click: Yes / No, No the default.

        Args:
            title (str): the question box's title.
            text (str): the question.

        Returns:
            bool: True for Yes.
        """
        box = QtWidgets.QMessageBox.question(self, title, text,
                                             QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                                             QtWidgets.QMessageBox.No)
        return box == QtWidgets.QMessageBox.Yes

    TINTS = {True: "#c8e6c9", False: "#ffcdd2"}      # tracking: light green, not: light red
    # night mode (the camera's View menu): dark tints with a border, (background, border)
    NIGHT_TINTS = {True: ("#0c2a0c", "#2e6b2e"), False: ("#2a0606", "#7a0000"), None: (None, "#4a0000")}
    night = False

    def set_night(self, on):
        """Night mode on / off: the jog area's tint again in the matching colours.

        Args:
            on (bool): night mode is on.
        """
        self.night = on
        self.set_tint(self.tracking_shown)

    def set_tint(self, tracking):
        """Colour the jog area: green tracking, red not tracking, plain not connected or not reported.

        Night mode: dark green / dark red with a border, or a dim red outline.

        Args:
            tracking (bool | None): the mount tracks; None: unknown.
        """
        self.tracking_shown = tracking
        if self.night:
            bg, border = self.NIGHT_TINTS[tracking]
            self.jog_frame.setStyleSheet(
                f"QFrame#jog {{ {f'background: {bg};' if bg else ''} border: 1px solid {border}; "
                f"border-radius: 6px; }}")
        else:
            color = self.TINTS.get(tracking)
            self.jog_frame.setStyleSheet(
                f"QFrame#jog {{ background: {color}; border-radius: 6px; }}" if color else
                "QFrame#jog { border: 1px solid palette(mid); border-radius: 6px; }")
        self.jog_frame.setToolTip({True: "tracking", False: "not tracking"}.get(
            tracking, "tracking not reported by the driver" if self.mount else "not connected"))

    def on_home(self):
        """The Home button: after a Yes, slew to the mount's home position."""
        self.job = None
        if self.mount is not None and self.confirm(
                "Home", f"Slew {self.mount.device} to its home position?\n(any recording keeps running)"):
            try:
                self.mount.home()
                self.error = ""
            except RuntimeError as e:
                self.error = str(e)

    def on_jog(self, direction, on):
        """A jog button (N, S, W, E) was pressed or released: start or stop moving that way.

        Args:
            direction (str): 'N', 'S', 'W' or 'E'.
            on (bool): True while pressed.
        """
        if self.mount is None:
            return
        (self.jogging.add if on else self.jogging.discard)(direction)
        self.mount.jog(direction, on)

    def on_rate(self, index):
        """A jog speed was picked: set it and remember it for this mount.

        Args:
            index (int): its entry in the speed list.
        """
        element = self.rate_combo.itemData(index)
        if self.mount is not None and element:
            self.mount.set_rate(element)
            self.main.settings.setValue(f"mount/{self.mount.device}/jog_rate", element)

    def fill_rates(self):
        """The driver's slew rates into the speed list, once per connection (the last one used
        selected again)."""
        rates, current = self.mount.rates()
        if [self.rate_combo.itemData(i) for i in range(self.rate_combo.count())] == [k for k, _ in rates]:
            return
        self.rate_combo.clear()
        for element, label in rates:
            self.rate_combo.addItem(label, element)
        saved = self.main.settings.value(f"mount/{self.mount.device}/jog_rate", None)
        if saved and self.rate_combo.findData(saved) >= 0 and saved != current:
            self.mount.set_rate(saved)
            current = saved
        self.rate_combo.setCurrentIndex(max(0, self.rate_combo.findData(current)))

    def on_park(self):
        """The Park / Unpark button: unpark at once, park after a Yes."""
        if self.mount is None:
            return
        if self.mount.parked():
            self.mount.park(False)                 # unpark: no harm in it
        elif self.confirm("Park", f"Park {self.mount.device}? It slews to its park position and stops "
                                  "tracking; gotos are refused until Unpark."):
            self.job = None
            self.mount.park(True)

    # ---- plate-solve loop ----
    def on_solve_sync(self):
        """The Solve & sync button: a new stack, plate-solved, then the mount synced to its centre."""
        if self.mount is not None:
            self.job = {"kind": "sync", "phase": "stack", "count": self.main.solve_count}
            self.main.on_stack_button("solve")

    def on_center(self):
        """The Center button: goto the target, then solve, sync and go again until it is centred.

        At most CENTER_ROUNDS rounds, done within CENTER_TOLERANCE_DEG; step_job() does the steps.
        """
        t = self.target()
        if self.mount is None or not t:
            return
        self.job = {"kind": "center", "phase": "slew", "target": t, "round": 1}
        self.note_goto(t)
        self.mount.goto(*t, track=True)

    def step_job(self):
        """Advance Solve & sync / Center by one step (called by poll)."""
        job, main, m = self.job, self.main, self.mount
        if job is None or m is None:
            return
        st = main.c.stacker
        if job["phase"] != job.get("timed_phase"):          # each step gets its own time
            job["timed_phase"], job["since"] = job["phase"], time.monotonic()
        elif job["phase"] in ("stack", "solve") and time.monotonic() - job["since"] > JOB_STEP_TIMEOUT_S:
            self.error, self.job = f"{job['kind']}: gave up waiting for the {job['phase']}", None
            return
        if job["phase"] == "slew":
            if not m.slewing():
                job.update(phase="settle", until=time.monotonic() + SETTLE_S)
        elif job["phase"] == "settle":
            if m.slewing():                              # still moving (a correction pass)
                job["until"] = time.monotonic() + SETTLE_S
            elif time.monotonic() > job["until"]:
                job.update(phase="stack", count=main.solve_count, started=time.monotonic())
                main.on_stack_button("solve")
        elif job["phase"] == "stack":
            if st.state == "done" and st.path:
                if main.solve_thread is not None or main.solved_path == st.path:
                    job["phase"] = "solve"          # the camera's automatic solve has it already
                elif main.solve_thread is None:
                    main.start_solve(st.path)
                    job["phase"] = "solve"
            elif st.error:
                self.error, self.job = f"stack failed: {st.error}", None
        elif job["phase"] == "solve":
            if main.solve_thread is None:
                if main.solve_count == job["count"] or main.solution is None:
                    self.error, self.job = main.solve_log or "plate solve failed", None
                    return
                c = main.solution["center"]
                self.note_sync(c["ra"], c["dec"], "plate solve")
                threading.Thread(target=m.sync, args=(c["ra"], c["dec"]), daemon=True).start()
                if job["kind"] == "sync":
                    self.job = None
                    self.error = f"synced to {mt.hms(c['ra'])} {mt.dms(c['dec'])}"
                    return
                if bodies.is_body(self.target_edit.text()):    # the Moon moves 0.5' a minute
                    job["target"] = self.target() or job["target"]
                off = mt.separation(c["ra"], c["dec"], *job["target"])
                if off <= CENTER_TOLERANCE_DEG:
                    self.job = None
                    self.error = f"centred: {off * 60:.1f}′ off after {job['round']} round(s)"
                elif job["round"] >= CENTER_ROUNDS:
                    self.job = None
                    self.error = f"still {off * 60:.1f}′ off after {job['round']} rounds"
                else:
                    job["round"] += 1
                    job["phase"] = "sync-wait"
                    job["off"] = off
                    job["until"] = time.monotonic() + 2.0
        elif job["phase"] == "sync-wait" and time.monotonic() > job["until"]:
            job["phase"] = "slew"
            m.goto(*job["target"], track=True)

    # ---- status ----
    def poll(self):
        """Timer (every 500 ms): advance Solve & sync / Center and show the mount's state.

        Also notices a lost connection, stops a jog whose button is no longer down and tells the
        simulated camera and the camera window where the mount points.
        """
        connected = self.mount is not None and self.client is not None and self.client.connected
        if self.client is not None and not self.client.connected and not self.busy:
            self.error = self.error or f"INDI connection lost ({self.client.error or 'server gone'})"
            self.disconnect_indi()
            connected = False
        self.connect_button.setText("Disconnect" if self.client is not None else "Connect")
        self.connect_button.setEnabled(not self.busy)
        for w in (self.mount_combo, self.focus_combo, self.server_check, self.host_edit,
                  self.link_combo, self.port_edit):
            w.setEnabled(self.client is None and not self.busy)
        for w in (self.goto_button, self.goto_still, self.center_button, self.click_center, self.sync_button,
                  self.solve_sync, self.track_check, self.park_button, self.abort_button,
                  self.home_button, self.rate_combo, *self.jog_buttons.values()):
            w.setEnabled(connected)
        try:
            self.step_job()
        except Exception as e:
            self.error, self.job = f"{e}", None
        if connected:
            self.fill_rates()
            for d in list(self.jogging):          # a release lost (focus, window change): stop
                if not self.jog_buttons[d].isDown():
                    self.on_jog(d, False)
            st = self.mount.status()
            sim_cam.set_pointing(st["ra"], st["dec"])     # a simulated camera follows the mount
            self.watch_slew(st)
            what = motion(st)
            if self.job:
                what += f" · {self.job['kind']}: {self.job['phase']}" + (
                    f" (round {self.job['round']})" if "round" in self.job else "")
            self.state_label.setText(f"{st['device']}: {what}")
            text = ""
            if st["ra"] is not None:
                text = f"RA {mt.hms(st['ra'])}  Dec {mt.dms(st['dec'])}  (J2000)"
                site = self.site()
                if site:
                    alt, az = mt.altaz(st["ra"], st["dec"], site[0], site[1])
                    text += f"\nalt {alt:.1f}°  az {az:.1f}°"
            self.pos_label.setText(text)
            known = st["tracking"] is not None     # None: the driver has no tracking switch
            if self.tracking_shown is not st["tracking"]:
                self.set_tint(st["tracking"])      # None: plain, as unknown
            self.track_check.setEnabled(known)
            self.track_check.setToolTip("" if known else
                "this mount driver cannot switch or report tracking (set it on the mount)")
            self.track_check.blockSignals(True)
            self.track_check.setChecked(bool(st["tracking"]))
            self.track_check.blockSignals(False)
            self.park_button.setText("Unpark" if st["parked"] else "Park")
            self.home_button.setEnabled(st["can_home"])
            if not st["can_home"]:
                self.home_button.setToolTip("this mount driver offers no home position")
            msg = st["message"]
        else:
            self.state_label.setText(self.busy or ("connected, no mount" if self.client is not None
                                                   else "not connected"))
            if self.tracking_shown is not None:
                self.set_tint(None)
            sim_cam.set_pointing(None, None)
            self.pos_label.setText("")
            msg = ""
        self.msg_label.setText("\n".join(t for t in (self.error, msg) if t))
        label = getattr(self.main, "mount_status", None)
        if label is not None:
            label.setText(self.summary() if connected else "")

    # ---- the field moves with a slew: markers and star lock follow (camera window) ----
    def watch_slew(self, st):
        """Tell the camera window about slews: the markers and the star lock follow.

        At the start field_moving() is called (the lock stops), at the end field_moved() with the shift
        of the field it expects, from the positions before and after.

        Args:
            st (dict): the mount's status().
        """
        slewing = bool(st["slewing"])
        pos = (st["ra"], st["dec"]) if st["ra"] is not None else None
        if slewing and not getattr(self, "was_slewing", False):
            self.slew_from = getattr(self, "still_pos", None)
            hook = getattr(self.main, "field_moving", None)
            if hook is not None:
                hook()
        elif not slewing and getattr(self, "was_slewing", False):
            hook = getattr(self.main, "field_moved", None)
            if hook is not None:
                hook(self.field_shift(getattr(self, "slew_from", None), pos))
        if not slewing:
            self.still_pos = pos
        self.was_slewing = slewing

    def field_shift(self, before, after):
        """How far the stars move on the image between two pointings, by the last plate solution's WCS.

        Args:
            before (tuple[float, float] | None): (ra, dec) J2000 before, deg.
            after (tuple[float, float] | None): (ra, dec) J2000 after, deg.

        Returns:
            tuple[float, float] | None: (dx, dy), px; None when a position or the solution is not known.
        """
        sol = getattr(self.main, "solution", None)
        if not before or not after or not sol or not sol.get("wcs"):
            return None
        try:
            from astropy.io import fits
            from astropy.wcs import WCS
            w = WCS(fits.getheader(sol["wcs"]))
            (x0, x1), (y0, y1) = w.wcs_world2pix([before[0], after[0]], [before[1], after[1]], 0)
            return float(x0 - x1), float(y0 - y1)
        except Exception:
            return None

    def summary(self):
        """One line for the camera window's status bar.

        Returns:
            str: the mount and what it does, '' when not connected.
        """
        if self.mount is None:
            return ""
        st = self.mount.status()
        return f"{st['device']}: {motion(st)}"

    def shutdown(self):
        """The camera window closes: stop the timer and disconnect."""
        self.timer.stop()
        self.disconnect_indi()

