"""Keyboard for the tests, so that hintsd doesn't block the real ones.

Virtual screens don't read keyboards, so its keys only reach hintsd.
"""

import os
from contextlib import suppress
from pathlib import Path

from evdev import InputEvent, ecodes


class FakeKeyboard:
    """What hints uses of evdev's InputDevice."""

    def __init__(self, folder):
        self.held = Path(folder) / "held-keys"
        # Reading and writing, because it would be at its end without a writer.
        self.fd = os.open(Path(folder) / "keyboard", os.O_RDWR | os.O_NONBLOCK)

    def active_keys(self):
        return [int(key) for key in self.held.read_text().split()]

    def grab(self):
        pass

    def read(self):
        for line in os.read(self.fd, 4096).decode().splitlines():
            code, value = map(int, line.split())
            yield InputEvent(0, 0, ecodes.EV_KEY, code, value)

    def close(self):
        os.close(self.fd)


class FakeKeyboardKeys:
    """Presses the keys of a FakeKeyboard."""

    def __init__(self, folder):
        self.held = Path(folder) / "held-keys"
        self.events = Path(folder) / "keyboard"
        self.keys = set()
        self.held.write_text("")
        os.mkfifo(self.events)

    def key(self, name, pressed):
        code = ecodes.ecodes[f"KEY_{name.upper()}"]
        (self.keys.add if pressed else self.keys.discard)(code)
        # Replaced as a whole, so that hintsd never reads half of it
        new = self.held.with_suffix(".new")
        new.write_text(" ".join(map(str, self.keys)))
        new.replace(self.held)
        # Nobody receives it if hintsd isn't reading the keyboard.
        with suppress(OSError):
            pipe = os.open(self.events, os.O_WRONLY | os.O_NONBLOCK)
            os.write(pipe, f"{code} {int(pressed)}\n".encode())
            os.close(pipe)
