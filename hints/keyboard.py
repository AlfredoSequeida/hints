"""Keys read from the keyboards themselves instead of from the compositor or X11.

Wayland compositors decide who gets the keys. While something is dragged, many of them
give the keys to nobody, or refuse the drag if a key was used after the click. On X11,
only one program can take the keyboard, and some apps need it to drag something. Reading
the keyboards avoids all of that.
"""

from __future__ import annotations

import logging
from contextlib import closing
from pathlib import Path
from signal import ITIMER_REAL, SIG_DFL, SIGALRM, setitimer, signal
from typing import Callable

from evdev import InputDevice, ecodes
from gi.repository import GLib

logger = logging.getLogger(__name__)

# The keycodes of X11 and Wayland are the ones of the kernel plus 8.
KEYCODE_OFFSET = 8

INPUT_DEVICES = Path("/sys/class/input")
# Keys that tell a keyboard from a mouse, a power button or a remote control
KEYBOARD_KEYS = (ecodes.KEY_ESC, ecodes.KEY_A, ecodes.KEY_ENTER)

# How long hints can hang before it is stopped, to give the keyboards back
MAX_HANG_S = 5


def open_keyboards() -> list[InputDevice]:
    """Open the keyboards that the user has access to."""
    keyboards = []
    for capabilities in INPUT_DEVICES.glob("event*/device/capabilities/key"):
        try:
            # The last word has the lowest keycodes. Opening and
            # closing every device to ask for its keys would take much longer.
            keys = int(capabilities.read_text(encoding="ascii").split()[-1], 16)
            if all(keys >> key & 1 for key in KEYBOARD_KEYS):
                name = capabilities.relative_to(INPUT_DEVICES).parts[0]
                keyboards.append(InputDevice(f"/dev/input/{name}"))
        except OSError:
            logger.debug("Can't read %s", capabilities, exc_info=True)
    return keyboards


def is_any_key_held() -> bool:
    """Whether a key is held on a keyboard that hints can read.

    While a key is used, this tells whether it can be read here. It can't if the user
    has no access to the keyboards, or if it comes from somewhere else, such as an
    on-screen keyboard or a remote desktop.
    """
    held = False
    for keyboard in open_keyboards():
        with closing(keyboard):
            held = held or bool(keyboard.active_keys())
    return held


class Keyboards:
    """All keyboards, blocked for other programs until they are closed."""

    def __init__(
        self,
        on_ready: Callable[[], None],
        on_press: Callable[[int], None],
        on_release: Callable[[int], None],
        on_lost: Callable[[], None],
    ):
        """Block the keyboards as soon as no key is held.

        :param on_ready: Called once the keyboards are blocked.
        :param on_press: Called with the hardware keycode of a pressed key.
        :param on_release: Called with the hardware keycode of a released key.
        :param on_lost: Called when there is no keyboard to read (anymore).
        """
        self._on_ready = on_ready
        self._on_press = on_press
        self._on_release = on_release
        self._on_lost = on_lost
        self._blocked = False
        self._watchdog: int | None = None
        self._devices = {device.fd: device for device in open_keyboards()}
        self._sources = {
            fd: GLib.io_add_watch(
                fd, GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR, self._on_events
            )
            for fd in self._devices
        }
        GLib.idle_add(self._block_when_released)

    def _block_when_released(self) -> bool:
        """Block the keyboards for others, once no key is held.

        The compositor would otherwise not notice that a key is released, and treat it
        as held from then on.
        """
        if self._blocked or any(d.active_keys() for d in self._devices.values()):
            return GLib.SOURCE_REMOVE

        for fd, device in list(self._devices.items()):
            try:
                device.grab()
            except OSError:
                # Used by a program that remaps keys, which has a keyboard of its own.
                self._forget(fd)

        self._blocked = True
        if self._devices:
            # Nothing else would give the keyboards back if hints hangs.
            signal(SIGALRM, SIG_DFL)
            self._postpone_alarm()
            self._watchdog = GLib.timeout_add_seconds(1, self._postpone_alarm)
            self._on_ready()
        else:
            self._on_lost()
        return GLib.SOURCE_REMOVE

    def _postpone_alarm(self) -> bool:
        """Show that hints isn't hanging."""
        setitimer(ITIMER_REAL, MAX_HANG_S)
        return GLib.SOURCE_CONTINUE

    def _on_events(self, fd: int, _condition) -> bool:
        """Report the keys that were pressed and released on a keyboard."""
        try:
            events = list(self._devices[fd].read())
        except BlockingIOError:
            return GLib.SOURCE_CONTINUE
        except OSError:
            # Unplugged
            del self._sources[fd]
            self._forget(fd)
            if not self._devices:
                self._on_lost()
            return GLib.SOURCE_REMOVE

        if not self._blocked:
            # These still go to the compositor.
            self._block_when_released()
            return GLib.SOURCE_CONTINUE

        for event in events:
            if event.type == ecodes.EV_KEY and event.value in (0, 1):
                handler = self._on_press if event.value else self._on_release
                handler(event.code + KEYCODE_OFFSET)
                if fd not in self._devices:
                    # Closed by the handler
                    return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def _forget(self, fd: int):
        """Stop using a keyboard. Closing it gives it back to the others."""
        if fd in self._sources:
            GLib.source_remove(self._sources.pop(fd))
        self._devices.pop(fd).close()

    def close(self):
        """Give all keyboards back."""
        if self._watchdog is not None:
            GLib.source_remove(self._watchdog)
            setitimer(ITIMER_REAL, 0)
        self._watchdog = None
        for fd in list(self._devices):
            self._forget(fd)
