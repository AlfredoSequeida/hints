"""Run the real hintsd on a virtual screen.

Three things differ from normal use:

- A virtual screen doesn't read input devices, so the mouse is a virtual pointer
  on Wayland, uses remote control on GNOME, and is moved with xdotool on X11.
- The keyboard that is read during drags is a fake one, for the same reason, and to
  not block the real ones.
- The hints are printed when they are shown, so the tests know what to type.
"""

import json
import os
from subprocess import run

from evdev import ecodes
from gnome import GnomeMouse
from kde import KdeMouse
from keyboard import FakeKeyboard
from virtual_pointer import VirtualPointer

from hints import keyboard as hints_keyboard
from hints import service
from hints.huds.interceptor import KeyboardDrag
from hints.huds.overlay import OverlayWindow

# Buttons as X11 numbers them. The wheel also has buttons, one for each direction
# (positive, negative).
BUTTONS = {ecodes.BTN_LEFT: 1, ecodes.BTN_RIGHT: 3}
FAKE_KEYS = {ecodes.KEY_L: ord("l"), ecodes.KEY_ESC: service.Gdk.KEY_Escape}
WHEELS = {ecodes.REL_WHEEL: (4, 5), ecodes.REL_HWHEEL: (7, 6)}


class XdotoolMouse:
    """Mouse with the same interface as evdev's UInput."""

    def __init__(self, *_, **__):
        self.position = {}
        self.distance = {}
        self.command = []

    def write(self, event_type, code, value):
        if event_type == ecodes.EV_ABS:
            self.position[code] = value
        elif event_type == ecodes.EV_KEY:
            self.command += ["mousedown" if value else "mouseup", BUTTONS[code]]
        elif code in WHEELS:
            button = WHEELS[code][0 if value > 0 else 1]
            # "click" is slower, because it waits after every click
            self.command += ["mousedown", button, "mouseup", button] * abs(value)
        else:
            self.distance[code] = value

    def syn(self):
        if self.position:
            x, y = self.position[ecodes.ABS_X], self.position[ecodes.ABS_Y]
            self.command += ["mousemove", x, y]
        if self.distance:
            x, y = self.distance[ecodes.REL_X], self.distance[ecodes.REL_Y]
            self.command += ["mousemove_relative", "--", x, y]
        if self.command:
            run(["xdotool", *map(str, self.command)], check=True)
        self.position, self.distance, self.command = {}, {}, []

    def close(self):
        pass


on_show = OverlayWindow.on_show


def report_hints(self, *_):
    hints = {
        hint: (
            child.absolute_position[0] + child.width / 2,
            child.absolute_position[1] + child.height / 2,
        )
        for hint, child in self.hints.items()
    }
    print(json.dumps({"event": "hints", "hints": hints}), flush=True)


def report_when_ready(self, window):
    """Report the hints as soon as the overlay has the keyboard."""
    on_show(self, window)
    if not self.is_wayland:
        report_hints(self)
        return

    def on_focus(*_):
        self.disconnect(handler)
        report_hints(self)

    handler = self.connect("focus-in-event", on_focus)


OverlayWindow.on_show = report_when_ready
# The keyboard layout can be the one of wtype, which only has the keys it types.
KeyboardDrag._keyval = lambda _, keycode: FAKE_KEYS[keycode - 8]
hints_keyboard.open_keyboards = lambda: [FakeKeyboard(os.environ["XDG_RUNTIME_DIR"])]
if not os.getenv("WAYLAND_DISPLAY"):
    service.UInput = XdotoolMouse
elif os.getenv("XDG_CURRENT_DESKTOP") == "GNOME":
    service.UInput = GnomeMouse
elif os.getenv("XDG_CURRENT_DESKTOP") == "KDE":
    service.UInput = KdeMouse
else:
    service.UInput = VirtualPointer
service.main()
