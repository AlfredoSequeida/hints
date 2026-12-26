"""Run the real hintsd on a virtual screen.

Two things differ from normal use:

- A virtual screen doesn't read input devices, so the mouse is moved with
  xdotool instead of a virtual input device.
- The hints are printed when they are shown, so the tests know what to type.
"""

import json
from subprocess import run

from evdev import ecodes

from hints import service
from hints.huds.overlay import OverlayWindow

BUTTONS = {ecodes.BTN_LEFT: 1, ecodes.BTN_RIGHT: 3}
WHEELS = {ecodes.REL_WHEEL: (4, 5), ecodes.REL_HWHEEL: (7, 6)}


class XdotoolDevice:
    """Input device that performs its events with xdotool."""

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
            positive, negative = WHEELS[code]
            button = positive if value > 0 else negative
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


def report_hints(self, window):
    on_show(self, window)
    hints = {
        hint: (
            child.absolute_position[0] + child.width / 2,
            child.absolute_position[1] + child.height / 2,
        )
        for hint, child in self.hints.items()
    }
    print(json.dumps({"event": "hints", "hints": hints}), flush=True)


OverlayWindow.on_show = report_hints
service.UInput = XdotoolDevice
service.main()
