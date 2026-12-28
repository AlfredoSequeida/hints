"""Linux window manger."""

from typing import NamedTuple

from gi import require_version

require_version("Wnck", "3.0")

from gi.repository import Wnck

from hints.window_systems.window_system import WindowSystem


class ActiveWindow(NamedTuple):
    """What hints needs to know about the focused window."""

    extents: tuple[int, int, int, int]
    pid: int
    name: str


def get_visible_extents(window: Wnck.Window) -> tuple[int, int, int, int]:
    """Get the extents of a window without its shadow or the window manager's frame.

    Apps that draw their own title bar can have an invisible shadow, which is part of
    their window. GTK 4 reports the positions of elements without it.

    :param window: The window.
    :return: Extents (x, y, width, height).
    """
    x, y, width, height = window.get_client_window_geometry()
    # Larger than the window if it has a frame, and smaller if it has a shadow.
    frame_x, frame_y, frame_width, frame_height = window.get_geometry()

    left, top = max(x, frame_x), max(y, frame_y)
    right = min(x + width, frame_x + frame_width)
    bottom = min(y + height, frame_y + frame_height)
    return (left, top, right - left, bottom - top)


class X11(WindowSystem):
    """Linux window manager class."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.screen = Wnck.Screen.get_default()
        self.screen.force_update()
        window = self.screen.get_active_window()
        # Don't keep the window itself. Before version 43.2, libwnck crashes when a
        # window is released after the last window of its app was closed.
        self.active_window = window and ActiveWindow(
            extents=get_visible_extents(window),
            pid=window.get_pid(),
            name=window.get_class_instance_name(),
        )

    @property
    def window_system_name(self) -> str:
        """Get the name of the window syste.

        This is useful for performing logic specific to a window system.

        :return: The window system name
        """
        return "x11"

    @property
    def focused_window_extents(self) -> tuple[int, int, int, int]:
        """Get active window extents.

        :return: Active window extents (x, y, width, height).
        """
        return self.active_window.extents

    @property
    def focused_window_pid(self) -> int:
        """Get Process ID corresponding to the focused widnow.

        :return: Process ID of focused window.
        """
        return self.active_window.pid

    @property
    def focused_applicaiton_name(self) -> str:
        """Get focused application name.

        This name is the name used to identify applications for per-
        application rules.

        :return: Focused application name.
        """
        return self.active_window.name
