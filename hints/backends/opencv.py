from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pyscreenshot as ImageGrab
from cv2 import (CHAIN_APPROX_SIMPLE, COLOR_BGR2GRAY, INTER_AREA, RETR_LIST,
                 Canny, boundingRect, cvtColor, dilate, findContours, resize)
from gi import require_version
from numpy import array, ones, uint8

require_version("Gdk", "3.0")
from gi.repository import Gdk

from hints.backends.backend import HintsBackend
from hints.backends.exceptions import AccessibleChildrenNotFoundError
from hints.child import Child

if TYPE_CHECKING:
    from PIL.Image import Image

logger = logging.getLogger(__name__)


class OpenCV(HintsBackend):
    """OpenCV Hints Backend."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.backend_name = "opencv"

    def screenshot(
        self,
        window_extents: tuple[int, int, int, int],
        window_extents_offsets: tuple[int, int, int, int] = (0, 0, 0, 0),
    ) -> Image:
        """Take a screenshot of a window specified by its extents.

        :param window_extents: The extents of a window to screenshot
            (x,y,width,height).
        :param window_extents_offsets: Any offsets for the screenshot
            area (window) (x,y,width,height).
        :return: Screeshot image.
        """
        x, y, w, h = window_extents
        region = (
            x + window_extents_offsets[0],
            y + window_extents_offsets[1],
            x + w + window_extents_offsets[2],
            y + h + window_extents_offsets[3],
        )

        if self.window_system.window_system_name in ("gnome", "plasmashell"):
            return self._crop_desktop(ImageGrab.grab(), region)

        return ImageGrab.grab(region)

    @staticmethod
    def _crop_desktop(image: Image, region: tuple[float, float, float, float]) -> Image:
        """Crop a screenshot of the whole desktop to a region.

        GNOME and KDE Plasma only provide screenshots of the whole desktop. When
        a monitor is scaled, they are larger than the desktop's logical size,
        which is what the region uses.

        :param image: Screenshot of the whole desktop.
        :param region: Region to crop in logical pixels (left, top, right,
            bottom).
        :return: Cropped image.
        """
        display = Gdk.Display.get_default()
        monitors = [
            display.get_monitor(index).get_geometry()
            for index in range(display.get_n_monitors())
        ]
        desktop_x = min(monitor.x for monitor in monitors)
        desktop_y = min(monitor.y for monitor in monitors)
        desktop_right = max(monitor.x + monitor.width for monitor in monitors)
        scale = image.width / (desktop_right - desktop_x)

        left, top, right, bottom = region
        return image.crop(
            (
                round((left - desktop_x) * scale),
                round((top - desktop_y) * scale),
                round((right - desktop_x) * scale),
                round((bottom - desktop_y) * scale),
            )
        )

    def get_children(self) -> list[Child]:
        """Get children.

        :return: Children.
        """
        children: list[Child] = []
        application_rules = self.get_application_rules()
        window_extents_offsets = (0, 0, 0, 0)

        match self.window_system.window_system_name:
            case "sway":
                # in sway, we need to exclude the top bar from the screenshot region
                window_extents_offsets = (0, self.window_system.bar_height, 0, 0)

        image = array(
            self.screenshot(
                self.window_system.focused_window_extents,
                window_extents_offsets=window_extents_offsets,
            )
        )

        # Screenshots of scaled monitors are larger than the window's logical size,
        # so resize them to position the hints correctly.
        window_size = tuple(
            round(size) for size in self.window_system.focused_window_extents[2:4]
        )
        if image.shape[1::-1] != window_size:
            image = resize(image, window_size, interpolation=INTER_AREA)

        gray_image = cvtColor(
            image,
            COLOR_BGR2GRAY,
        )

        edges = Canny(
            gray_image,
            application_rules["canny_min_val"],
            application_rules["canny_max_val"],
        )

        kernel = ones(
            (application_rules["kernel_size"], application_rules["kernel_size"]), uint8
        )

        dilated_edges = dilate(edges, kernel)

        contours, _ = findContours(dilated_edges, RETR_LIST, CHAIN_APPROX_SIMPLE)

        for contour in contours:
            x, y, w, h = boundingRect(contour)
            children.append(
                Child(
                    absolute_position=(
                        x + self.window_system.focused_window_extents[0],
                        y + self.window_system.focused_window_extents[1],
                    ),
                    relative_position=(x, y),
                    width=w,
                    height=h,
                )
            )

        logger.debug(
            "Finished gathering hints for '%s'",
            self.window_system.focused_applicaiton_name,
        )

        if not children:
            raise AccessibleChildrenNotFoundError(
                self.window_system.focused_applicaiton_name
            )

        return children
