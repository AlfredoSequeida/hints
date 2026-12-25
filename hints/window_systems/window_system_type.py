"""Window System Type module."""

from enum import Enum
from os import getenv
from typing import Literal


class WindowSystemType(Enum):
    """Window System types."""

    X11 = "x11"
    WAYLAND = "wayland"


SupportedWindowSystems = Literal["x11", "sway", "hyprland", "niri"]


def get_window_system_type() -> WindowSystemType:
    """Get the type of window system.

    :return: the type of window system.
    """

    # XDG_SESSION_TYPE is not always passed on to systemd user services, unlike
    # WAYLAND_DISPLAY, which hintsd needs to connect to the compositor.
    xdg_session_type = getenv("XDG_SESSION_TYPE") or (
        "wayland" if getenv("WAYLAND_DISPLAY") else ""
    )

    # x11 does not always report as "x11", so if it's not wayland, we assume x11.
    return (
        WindowSystemType.WAYLAND
        if xdg_session_type == "wayland"
        else WindowSystemType.X11
    )
