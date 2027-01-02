"""A focuser through INDI (capture/indi.py): position, steps in and out, go to, abort, temperature.

NEW CODE, standard library only. INDI focusers come in three kinds: absolute (ABS_FOCUS_POSITION:
ZWO EAF, most stepper focusers), relative only (REL_FOCUS_POSITION: steps, no position read back)
and timer (FOCUS_TIMER: DC motors, run for ms). An absolute focuser is moved by absolute targets
(also the steps: position + n, kept within 0 .. FOCUS_MAX); a relative one by FOCUS_MOTION, then
the steps (the driver takes the direction set when the steps arrive); its position is counted
here from the steps sent ("moved" since connect).
"""
import glob
import os

from .indi import FOCUSER, TELESCOPE

ABS, REL, TIMER = "ABS_FOCUS_POSITION", "REL_FOCUS_POSITION", "FOCUS_TIMER"
# focusers known by their USB id -> (name, INDI driver): a hint when another driver is picked
USB_FOCUSERS = {("03c3", "1f10"): ("ZWO EAF", "indi_asi_focuser")}


def usb_focusers(root="/sys/bus/usb/devices"):
    """The known focusers plugged in (Linux sysfs).

    Args:
        root (str): folder of the USB devices.

    Returns:
        list[tuple[str, str]]: (name, INDI driver); [] on other systems.
    """
    found = []
    for dev in sorted(glob.glob(os.path.join(root, "*"))):
        try:
            with open(os.path.join(dev, "idVendor")) as v, open(os.path.join(dev, "idProduct")) as p:
                key = (v.read().strip().lower(), p.read().strip().lower())
        except OSError:
            continue
        if key in USB_FOCUSERS and USB_FOCUSERS[key] not in found:
            found.append(USB_FOCUSERS[key])
    return found


def usb_hint(driver, root="/sys/bus/usb/devices"):
    """A hint when a known focuser is on USB and another driver is picked.

    Args:
        driver (str): the driver picked.
        root (str): folder of the USB devices.

    Returns:
        str: the hint naming the driver; '' when there is nothing to say.
    """
    for name, want in usb_focusers(root):
        if driver != want:
            return f"A {name} is on USB: pick its driver {want} (INDI settings), then Connect again."
    return ""


def find(client, timeout=5.0):
    """The focuser among the INDI devices.

    One with the FOCUSER interface, preferably not also a mount (some mount drivers drive a focuser too).

    Args:
        client (indi.Client): connected INDI client.
        timeout (float): wait for such a device, s.

    Returns:
        str | None: the device name; None without one.
    """
    if client.find_device(FOCUSER, timeout) is None:
        return None
    devices = [d for d in client.devices() if client.interfaces(d) & FOCUSER]
    return next((d for d in devices if not client.interfaces(d) & TELESCOPE), devices[0])


class Focuser:
    def __init__(self, client, device=None, timeout=10.0):
        """The focuser, not yet connected.

        Args:
            client (indi.Client): connected INDI client.
            device (str | None): the focuser's device name (None: find()).
            timeout (float): wait for such a device, s.

        Raises:
            RuntimeError: no focuser among the INDI devices.
        """
        self.client = client
        self.device = device or find(client, timeout)
        if self.device is None:
            raise RuntimeError("no focuser among the INDI devices")
        self.moved = 0                  # steps sent since connect (relative focusers)

    def connect(self, timeout=20.0):
        """Connect the driver to the focuser and wait for a property that moves it.

        Args:
            timeout (float): wait for the connection and for the property, s each.

        Returns:
            Focuser: itself.

        Raises:
            RuntimeError: the driver did not connect.
        """
        if not self.client.connect_device(self.device, timeout):
            raise RuntimeError(f"{self.device}: could not connect")
        c = self.client
        c.wait(lambda: any(c.get(self.device, n) is not None for n in (ABS, REL, TIMER)), timeout)
        return self

    def _has(self, name):
        return self.client.get(self.device, name) is not None

    def kind(self):
        """What the driver offers.

        Returns:
            str | None: 'absolute', 'relative', 'timer' or None.
        """
        return ("absolute" if self._has(ABS) else "relative" if self._has(REL) else
                "timer" if self._has(TIMER) else None)

    def position(self):
        """The absolute position.

        Returns:
            float | None: steps; None when the focuser has none.
        """
        v = self.client.number(self.device, ABS)
        return v.get("FOCUS_ABSOLUTE_POSITION") if v else None

    def maximum(self):
        """The largest absolute position (FOCUS_MAX).

        Returns:
            float | None: steps; None when the driver does not say.
        """
        v = self.client.number(self.device, "FOCUS_MAX")
        return v.get("FOCUS_MAX_VALUE") if v else None

    def temperature(self):
        """The focuser's temperature.

        Returns:
            float | None: as the driver gives it (deg C); None without a probe.
        """
        v = self.client.number(self.device, "FOCUS_TEMPERATURE")
        t = v.get("TEMPERATURE") if v else None
        return t if t is not None and t == t and t > -100 else None     # EAF without probe: -273

    def moving(self):
        """Whether the focuser moves.

        Returns:
            bool: True while it does.
        """
        return any(self.client.state(self.device, n) == "Busy" for n in (ABS, REL, TIMER))

    def alert(self):
        """Whether the property it is moved by is in Alert (the EAF keeps an unused one in Alert).

        Returns:
            bool: True when it is.
        """
        main = next((n for n in (ABS, REL, TIMER) if self._has(n)), None)
        return main is not None and self.client.state(self.device, main) == "Alert"

    def _direction(self, outward):
        if self._has("FOCUS_MOTION"):
            self.client.set_switch(self.device, "FOCUS_MOTION",
                                   {"FOCUS_OUTWARD" if outward else "FOCUS_INWARD": True})

    def move_to(self, position):
        """Go to an absolute position (absolute focusers); returns at once.

        Args:
            position (float): steps; rounded and clipped to 0 .. FOCUS_MAX.

        Returns:
            int: the position sent, steps.

        Raises:
            RuntimeError: the focuser has no absolute position.
        """
        if not self._has(ABS):
            raise RuntimeError(f"{self.device} has no absolute position")
        top = self.maximum()
        position = max(0, round(position))
        if top:
            position = min(position, int(top))
        self.client.set_number(self.device, ABS, {"FOCUS_ABSOLUTE_POSITION": position})
        return position

    def move_by(self, steps):
        """Move out or in by a number of steps; returns at once.

        Args:
            steps (float): steps, out (> 0) or in (< 0); a timer focuser: that many ms.

        Raises:
            RuntimeError: the driver offers no way to move it.
        """
        steps = int(round(steps))
        if not steps:
            return
        if self._has(ABS):
            pos = self.position()
            if pos is not None:
                self.move_to(pos + steps)
                return
        if self._has(REL):
            self._direction(steps > 0)
            self.client.set_number(self.device, REL, {"FOCUS_RELATIVE_POSITION": abs(steps)})
            self.moved += steps
        elif self._has(TIMER):
            self._direction(steps > 0)
            self.client.set_number(self.device, TIMER, {"FOCUS_TIMER_VALUE": abs(steps)})
        else:
            raise RuntimeError(f"{self.device}: no way to move it (no position, steps or timer)")

    def abort(self):
        """Stop the motion, where the driver can."""
        if self._has("FOCUS_ABORT_MOTION"):
            self.client.set_switch(self.device, "FOCUS_ABORT_MOTION", {"ABORT": True})

    def message(self):
        """The driver's newest message about this focuser.

        Returns:
            str: the text; '' when there is none.
        """
        return next((text for dev, text in reversed(self.client.messages) if dev == self.device), "")

    def status(self):
        """Everything the GUI shows, in one dict.

        Returns:
            dict: device, kind, position, max (steps or None), moved (steps sent since connect, relative
            focusers), moving, alert, temperature, message.
        """
        return {"device": self.device, "kind": self.kind(), "position": self.position(),
                "max": self.maximum(), "moved": self.moved, "moving": self.moving(),
                "alert": self.alert(), "temperature": self.temperature(), "message": self.message()}


def lost_hint(message):
    """What to do when the driver says the device is gone (ZWO's SDK: error 4, removed).

    After a USB reset the driver keeps a dead handle until it is started again.

    Args:
        message (str): the driver's message.

    Returns:
        str: the hint; '' for any other message.
    """
    m = message.lower()
    if "error: 4" in m or "removed" in m or "input/output error" in m:
        return ("The focuser dropped off USB (the Pi cuts all USB ports on over-current: power the "
                "focuser from 12 V or a powered hub). Disconnect, then Connect.")
    return ""
