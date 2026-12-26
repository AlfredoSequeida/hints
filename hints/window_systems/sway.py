"""Sway window system."""

from json import loads
from subprocess import PIPE, Popen

from hints.window_systems.window_system import WindowSystem


class Sway(WindowSystem):
    """Sway Window system class."""

    def __init__(self):
        super().__init__()
        self.focused_window = self._get_focused_window_from_sway_tree()

    def _get_focused_window_from_sway_tree(self):
        swaytree = Popen(["swaymsg", "-t", "get_tree"], stdout=PIPE)
        focused = Popen(
            ["jq", ".. | select(.type?) | select(.focused==true)"],
            stdin=swaytree.stdout,
            stdout=PIPE,
        )

        return loads(focused.communicate()[0].decode("utf-8"))

    @property
    def window_system_name(self) -> str:
        """Get the name of the window syste.

        This is useful for performing logic specific to a window system.

        :return: The window system name
        """
        return "sway"

    @property
    def focused_window_extents(self) -> tuple[int, int, int, int]:
        """Get active window extents.

        :return: Active window extents (x, y, width, height).
        """
        # Includes the borders of the window, unlike window_rect, which is relative
        # to it.
        container = self.focused_window["rect"]
        window = self.focused_window["window_rect"]
        return (
            container["x"] + window["x"],
            container["y"] + window["y"],
            window["width"],
            window["height"],
        )

    @property
    def focused_window_pid(self) -> int:
        """Get Process ID corresponding to the focused widnow.

        :return: Process ID of focused window.
        """
        return self.focused_window["pid"]

    @property
    def focused_applicaiton_name(self) -> str:
        """Get focused application name.

        This name is the name used to identify applications for per-
        application rules.

        :return: Focused application name.
        """
        return self.focused_window["app_id"]
