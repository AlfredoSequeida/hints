"""Keyboard and mouse for GNOME, which has its own interface for remote control."""

import os

from evdev import ecodes
from gi import require_version

require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib

BUS_NAME = "org.gnome.Mutter.RemoteDesktop"
WHEELS = {ecodes.REL_WHEEL: 0, ecodes.REL_HWHEEL: 1}


class RemoteControl:
    """Session that can press keys and move the mouse until it is closed."""

    def __init__(self, bus_address):
        self.bus = Gio.DBusConnection.new_for_address_sync(
            bus_address,
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
        )
        self.session = "/org/gnome/Mutter/RemoteDesktop"
        self.interface = BUS_NAME
        self.session = self.call("CreateSession")[0]
        self.interface = f"{BUS_NAME}.Session"
        self.call("Start")

    def call(self, method, signature="()", *arguments):
        return self.bus.call_sync(
            BUS_NAME,
            self.session,
            self.interface,
            method,
            GLib.Variant(signature, arguments),
            None,
            Gio.DBusCallFlags.NONE,
            5000,
        ).unpack()

    def key(self, name, pressed):
        self.call("NotifyKeyboardKeysym", "(ub)", Gdk.keyval_from_name(name), pressed)

    def move_by(self, x, y):
        self.call("NotifyPointerMotionRelative", "(dd)", x, y)

    def move_to(self, x, y):
        # Only relative movements work without sharing the screen, so start in the
        # corner.
        self.move_by(-10000, -10000)
        self.move_by(x, y)

    def close(self):
        self.bus.close_sync()


class GnomeMouse(RemoteControl):
    """Mouse with the same interface as evdev's UInput."""

    def __init__(self, *_, **__):
        super().__init__(os.environ["DBUS_SESSION_BUS_ADDRESS"])
        self.position = {}
        self.distance = {}

    def write(self, event_type, code, value):
        if event_type == ecodes.EV_ABS:
            self.position[code] = value
        elif event_type == ecodes.EV_KEY:
            self.call("NotifyPointerButton", "(ib)", code, bool(value))
        elif not value:
            # A real mouse doesn't report these, and GNOME refuses them.
            pass
        elif code in WHEELS:
            self.call("NotifyPointerAxisDiscrete", "(ui)", WHEELS[code], -value)
        else:
            self.distance[code] = value

    def syn(self):
        if self.position:
            self.move_to(self.position[ecodes.ABS_X], self.position[ecodes.ABS_Y])
        if self.distance:
            self.move_by(
                self.distance.get(ecodes.REL_X, 0), self.distance.get(ecodes.REL_Y, 0)
            )
        self.position, self.distance = {}, {}
