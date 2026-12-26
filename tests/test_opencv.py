"""Tests for finding elements in a screenshot."""

from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from hints.backends import opencv
from hints.backends.opencv import OpenCV

BUTTONS = [(40, 40, 120, 40), (220, 40, 120, 40), (40, 180, 60, 30), (260, 220, 90, 40)]


def find_buttons(config, scale=1, size=(400, 300), name="Hyprland", bar_height=0):
    """Find the buttons in a window at 1000,500."""
    image = Image.new("RGB", [round(side * scale) for side in size], "white")
    draw = ImageDraw.Draw(image)
    for x, y, width, height in BUTTONS:
        corners = (x, y, x + width, y + height)
        draw.rectangle([corner * scale for corner in corners], fill="black")
    window_system = SimpleNamespace(
        window_system_name=name,
        focused_window_extents=(1000, 500, *size),
        focused_applicaiton_name="app",
        bar_height=bar_height,
    )
    backend = OpenCV(config, window_system)
    backend.screenshot = lambda *_, **__: image
    return backend.get_children()


@pytest.mark.parametrize(
    "options",
    [
        {"scale": 1},
        {"scale": 1.6},
        {"scale": 2},
        # KDE Plasma reports fractional window sizes when a monitor is scaled
        {"scale": 1.5, "size": (399.6, 300.4)},
    ],
)
def test_hints_are_centered_on_the_buttons(config, options):
    children = find_buttons(config, **options)

    def matches(child, button):
        x, y, width, height = button
        child_x, child_y = child.relative_position
        return (
            abs(child_x + child.width / 2 - (x + width / 2)) <= 4
            and abs(child_y + child.height / 2 - (y + height / 2)) <= 4
        )

    for button in BUTTONS:
        assert any(matches(child, button) for child in children)
    for child in children:
        assert any(matches(child, button) for button in BUTTONS)
        x, y = child.relative_position
        assert child.absolute_position == (1000 + x, 500 + y)


@pytest.mark.parametrize("scale", [1, 1.5, 2])
def test_the_window_is_cropped_from_a_screenshot_of_the_desktop(monkeypatch, scale):
    """GNOME and KDE Plasma only provide screenshots of the whole desktop."""
    # the desktop starts at -200,-100 and is 1000x700
    monitors = [(-200, -100, 200, 100), (0, 0, 800, 600)]
    display = SimpleNamespace(
        get_n_monitors=lambda: len(monitors),
        get_monitor=lambda index: SimpleNamespace(
            get_geometry=lambda: SimpleNamespace(
                **dict(zip(("x", "y", "width", "height"), monitors[index]))
            )
        ),
    )
    monkeypatch.setattr(
        opencv,
        "Gdk",
        SimpleNamespace(Display=SimpleNamespace(get_default=lambda: display)),
    )
    desktop = Image.new("RGB", (round(1000 * scale), round(700 * scale)), "white")
    window = Image.new("RGB", (round(300 * scale), round(200 * scale)), "red")
    desktop.paste(window, (round(250 * scale), round(140 * scale)))

    # the window is at 50,40
    cropped = OpenCV._crop_desktop(desktop, (50, 40, 350, 240))

    assert cropped.size == window.size
    assert cropped.getcolors() == [(window.width * window.height, (255, 0, 0))]
