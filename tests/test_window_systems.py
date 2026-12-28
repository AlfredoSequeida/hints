"""Tests for reading the focused window from each window system."""

import json
from types import SimpleNamespace

import pytest

from hints.window_systems import hyprland, mango, niri, x11
from hints.window_systems.sway import Sway


def output(text):
    """Stand-in for subprocess.run that returns the given output."""
    result = SimpleNamespace(stdout=text.encode(), returncode=0)
    return lambda *_, **__: result


def test_hyprland(monkeypatch):
    window = {"at": [-1920, 40], "size": [800, 600], "pid": 7, "class": "app"}
    monkeypatch.setattr(hyprland, "run", output(json.dumps(window)))

    window_system = hyprland.Hyprland()

    assert window_system.focused_window_extents == (-1920, 40, 800, 600)
    assert window_system.focused_window_pid == 7
    assert window_system.focused_applicaiton_name == "app"


def test_sway(monkeypatch):
    rect = {"x": 10, "y": 30, "width": 800, "height": 600}
    # The window has a border of 5 pixels.
    inside = {"x": 5, "y": 5, "width": 790, "height": 590}
    monkeypatch.setattr(
        Sway,
        "_get_focused_window_from_sway_tree",
        lambda _: {"rect": rect, "window_rect": inside, "pid": 7, "app_id": "app"},
    )

    window_system = Sway()

    assert window_system.focused_window_extents == (15, 35, 790, 590)
    assert window_system.focused_window_pid == 7
    assert window_system.focused_applicaiton_name == "app"


def niri_with_layout(monkeypatch, layout):
    # niri's answers for the focused window and the focused output, in one
    answer = {
        "layout": layout,
        "logical": {"x": 1920, "y": 0, "width": 1280, "height": 720},
    }
    monkeypatch.setattr(niri, "run", output(json.dumps(answer)))
    return niri.Niri()


def test_niri_floating_window(monkeypatch):
    layout = {
        "tile_pos_in_workspace_view": [100.5, 50.0],
        "window_offset_in_tile": [4.0, 4.0],
        "window_size": [400, 300],
    }
    window_system = niri_with_layout(monkeypatch, layout)

    assert window_system.knows_window_position
    assert window_system.focused_window_extents == (2024, 54, 400, 300)


def test_niri_tiled_window_uses_the_whole_output(monkeypatch):
    layout = {"tile_pos_in_workspace_view": None, "window_size": [400, 300]}
    window_system = niri_with_layout(monkeypatch, layout)

    assert not window_system.knows_window_position
    assert window_system.focused_window_extents == (1920, 0, 1280, 720)


def test_mango(monkeypatch):
    window = {"x": -10, "y": 20, "width": 800, "height": 600, "pid": 7, "appid": "app"}
    monkeypatch.setattr(mango, "run", output(json.dumps(window)))

    window_system = mango.Mango()

    assert window_system.focused_window_extents == (-10, 20, 800, 600)
    assert window_system.focused_window_pid == 7
    assert window_system.focused_applicaiton_name == "app"


def test_mango_before_it_used_json(monkeypatch):
    state = "eDP-1 x 10\neDP-1 y 20\neDP-1 width 800\neDP-1 height 600\neDP-1 appid app"
    monkeypatch.setattr(mango, "run", output(state))

    window_system = mango.Mango()

    assert window_system.focused_window_extents == (10, 20, 800, 600)
    assert window_system.focused_applicaiton_name == "app"


class FakeWnckWindow:
    def __init__(self, window, frame):
        self.get_client_window_geometry = lambda: window
        self.get_geometry = lambda: frame
        self.get_pid = lambda: 7
        self.get_class_instance_name = lambda: "app"


def x11_with_window(monkeypatch, window):
    screen = SimpleNamespace(
        force_update=lambda: None, get_active_window=lambda: window
    )
    get_default = lambda: screen
    monkeypatch.setattr(
        x11, "Wnck", SimpleNamespace(Screen=SimpleNamespace(get_default=get_default))
    )
    return x11.X11()


@pytest.mark.parametrize(
    "frame, visible",
    [
        ((100, 50, 800, 600), (100, 50, 800, 600)),
        # The window manager's title bar and borders aren't part of the app.
        ((95, 20, 810, 635), (100, 50, 800, 600)),
        # The app draws its own title bar, with a shadow around the window.
        ((126, 73, 748, 548), (126, 73, 748, 548)),
    ],
)
def test_x11(monkeypatch, frame, visible):
    window = FakeWnckWindow((100, 50, 800, 600), frame)

    window_system = x11_with_window(monkeypatch, window)

    assert window_system.focused_window_extents == visible
    assert window_system.focused_window_pid == 7
    assert window_system.focused_applicaiton_name == "app"


def test_x11_starts_without_a_focused_window(monkeypatch):
    # Scrolling doesn't need one.
    assert x11_with_window(monkeypatch, None).window_system_name == "x11"
