"""Virtual mouse for Wayland compositors that support virtual pointers.

It speaks just enough of the Wayland protocol to create one:
https://wayland.app/protocols/wlr-virtual-pointer-unstable-v1
"""

import os
import socket
from struct import pack, unpack_from
from time import monotonic

from evdev import ecodes

MANAGER = b"zwlr_virtual_pointer_manager_v1"

# Object ids: 1 always exists, and the rest are chosen here.
DISPLAY_ID, REGISTRY_ID, MANAGER_ID, POINTER_ID = 1, 2, 3, 4


class VirtualPointer:
    """Mouse with the same interface as evdev's UInput."""

    def __init__(self, capabilities, **_):
        self.axes = dict(capabilities.get(ecodes.EV_ABS, ()))
        self.values = {}

        self.socket = socket.socket(socket.AF_UNIX)
        self.socket.connect(
            os.path.join(os.environ["XDG_RUNTIME_DIR"], os.environ["WAYLAND_DISPLAY"])
        )
        self._send(DISPLAY_ID, 1, pack("=I", REGISTRY_ID))
        interface = pack("=I", len(MANAGER) + 1) + MANAGER + b"\0"
        interface += b"\0" * (-len(interface) % 4)
        self._send(
            REGISTRY_ID,
            0,
            pack("=I", self._find_manager()) + interface + pack("=II", 1, MANAGER_ID),
        )
        self._send(MANAGER_ID, 0, pack("=II", 0, POINTER_ID))

    def _send(self, object_id, request, arguments=b""):
        size = 8 + len(arguments)
        self.socket.sendall(pack("=II", object_id, size << 16 | request) + arguments)

    def _receive(self, size):
        data = b""
        while len(data) < size:
            received = self.socket.recv(size - len(data))
            if not received:
                raise ConnectionError("The compositor closed the connection")
            data += received
        return data

    def _find_manager(self):
        """Read what the compositor supports until the manager comes up."""
        self.socket.settimeout(5)
        while True:
            _, header = unpack_from("=II", self._receive(8))
            message = self._receive((header >> 16) - 8)
            if MANAGER in message:
                return unpack_from("=I", message)[0]

    def write(self, event_type, code, value):
        time = int(monotonic() * 1000) & 0xFFFFFFFF
        if event_type == ecodes.EV_KEY:
            self._send(POINTER_ID, 2, pack("=III", time, code, value))
        elif code in (ecodes.REL_WHEEL, ecodes.REL_HWHEEL) and event_type != (
            ecodes.EV_ABS
        ):
            if value:
                # Wayland scrolls down with positive numbers, unlike evdev.
                axis, steps = (0, -value) if code == ecodes.REL_WHEEL else (1, value)
                self._send(POINTER_ID, 5, pack("=I", 0))
                self._send(
                    POINTER_ID, 7, pack("=IIii", time, axis, steps * 15 * 256, steps)
                )
        else:
            self.values[event_type, code] = value

    def syn(self):
        time = int(monotonic() * 1000) & 0xFFFFFFFF
        if self.axes and self.values:
            # Like a real device, the range covers the whole desktop.
            arguments = []
            for code in (ecodes.ABS_X, ecodes.ABS_Y):
                axis = self.axes[code]
                arguments.append(self.values[ecodes.EV_ABS, code] - axis.min)
            for code in (ecodes.ABS_X, ecodes.ABS_Y):
                arguments.append(self.axes[code].max - self.axes[code].min)
            self._send(POINTER_ID, 1, pack("=IIIII", time, *arguments))
        elif self.values:
            distance = [
                self.values[ecodes.EV_REL, code] * 256
                for code in (ecodes.REL_X, ecodes.REL_Y)
            ]
            self._send(POINTER_ID, 0, pack("=Iii", time, *distance))
        self._send(POINTER_ID, 4)
        self.values = {}

    def close(self):
        self.socket.close()
