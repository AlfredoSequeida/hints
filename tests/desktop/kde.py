"""Keyboard, mouse and screenshots for KDE, which has its own interfaces for them.

Running this file saves a screenshot to the given file.
"""

import os
import sys
from struct import pack
from threading import Thread

from evdev import ecodes
from virtual_pointer import MANAGER_ID, WaylandClient


def fixed(number):
    return round(number * 256)


class FakeInput(WaylandClient):
    def __init__(self):
        super().__init__(b"org_kde_kwin_fake_input", 4)
        text = pack("=I", 6) + b"tests\0\0\0"
        self.send(MANAGER_ID, 0, text + text)

    def key(self, name, pressed):
        if len(name) == 1 and name.isupper():
            self.key("Shift_L", pressed)
        code = {"Shift_L": "LEFTSHIFT", "Alt_L": "LEFTALT", "Escape": "ESC"}.get(name)
        code = getattr(ecodes, f"KEY_{code or name.upper()}")
        self.send(MANAGER_ID, 10, pack("=II", code, pressed))

    def move_to(self, x, y):
        self.send(MANAGER_ID, 9, pack("=ii", fixed(x), fixed(y)))


class KdeMouse(FakeInput):
    """Mouse with the same interface as evdev's UInput."""

    def __init__(self, *_, **__):
        super().__init__()
        self.position = {}
        self.distance = {}

    def write(self, event_type, code, value):
        if event_type == ecodes.EV_ABS:
            self.position[code] = value
        elif event_type == ecodes.EV_KEY:
            self.send(MANAGER_ID, 2, pack("=II", code, value))
        elif code in (ecodes.REL_WHEEL, ecodes.REL_HWHEEL):
            axis = 0 if code == ecodes.REL_WHEEL else 1
            if value:
                self.send(MANAGER_ID, 3, pack("=Ii", axis, fixed(-value * 15)))
        else:
            self.distance[code] = value

    def syn(self):
        if self.position:
            self.move_to(self.position[ecodes.ABS_X], self.position[ecodes.ABS_Y])
        if self.distance:
            x, y = (self.distance.get(c, 0) for c in (ecodes.REL_X, ecodes.REL_Y))
            self.send(MANAGER_ID, 1, pack("=ii", fixed(x), fixed(y)))
        self.position, self.distance = {}, {}


def save_screenshot(file):
    # pylint: disable=import-outside-toplevel
    import dbus
    from PIL import Image

    pipe, kwins_end = os.pipe()
    received = []

    def receive():
        with os.fdopen(pipe, "rb") as image:
            received.append(image.read())

    # As a daemon, so it doesn't wait forever if KWin sends nothing.
    reader = Thread(target=receive, daemon=True)
    reader.start()
    descriptor = dbus.types.UnixFd(kwins_end)
    os.close(kwins_end)
    screenshots = dbus.SessionBus().get_object(
        "org.kde.KWin", "/org/kde/KWin/ScreenShot2"
    )
    info = screenshots.CaptureWorkspace(
        {}, descriptor, dbus_interface="org.kde.KWin.ScreenShot2"
    )
    # The image ends when nobody has the pipe open for writing.
    del descriptor
    reader.join(5)

    # See QImage::Format
    order = "RGBX" if int(info["format"]) in (16, 17, 18) else "BGRX"
    size = (int(info["width"]), int(info["height"]))
    Image.frombytes(
        "RGB", size, received[0], "raw", order, int(info["stride"]), 1
    ).save(file)


if __name__ == "__main__":
    save_screenshot(sys.argv[1])
