"""Tests for the daemon's mouse: devices, monitor layouts and speed."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from evdev import ecodes

from hints import service
from hints.mouse_enums import MouseButton, MouseMode
from hints.window_systems.window_system_type import WindowSystemType


@pytest.fixture
def set_monitors(monkeypatch):
    """Set the monitors as (x, y, width, height)."""

    def _set_monitors(*monitors, session=WindowSystemType.WAYLAND):
        geometries = [
            SimpleNamespace(x=x, y=y, width=width, height=height)
            for x, y, width, height in monitors
        ]
        display = SimpleNamespace(
            get_n_monitors=lambda: len(geometries),
            get_monitor=lambda index: SimpleNamespace(
                get_geometry=lambda: geometries[index]
            ),
        )
        monkeypatch.setattr(
            service,
            "Gdk",
            SimpleNamespace(Display=SimpleNamespace(get_default=lambda: display)),
        )
        monkeypatch.setattr(service, "get_window_system_type", lambda: session)

    return _set_monitors


@pytest.mark.parametrize(
    "monitors, expected",
    [
        ([(0, 0, 1920, 1080)], (0, 0, 1920, 1080)),
        ([(0, 0, 1920, 1080), (1920, 0, 1280, 720)], (0, 0, 3200, 1080)),
        # a monitor above the main one (#48)
        ([(0, 0, 2560, 1440), (0, -1440, 2560, 1440)], (0, -1440, 2560, 1440)),
        # the monitor at 0,0 is turned off (#61)
        ([(1440, 480, 1920, 1080)], (1440, 480, 3360, 1560)),
        ([], (0, 0, 0, 0)),
    ],
)
def test_the_desktop_covers_all_monitors(set_monitors, monitors, expected):
    set_monitors(*monitors)

    assert service._virtual_screen_rect() == expected


def test_the_x11_desktop_always_starts_at_zero(set_monitors):
    set_monitors((1440, 480, 1920, 1080), session=WindowSystemType.X11)

    assert service._virtual_screen_rect() == (0, 0, 3360, 1560)


@pytest.fixture
def devices(monkeypatch):
    """Replace the virtual input devices, so no real mouse is created."""
    created = []

    def create(capabilities, name):
        device = Mock(capabilities=capabilities)
        created.append(device)
        return device

    monkeypatch.setattr(service, "UInput", create)
    return created


def test_the_absolute_mouse_covers_the_desktop(devices):
    service.Mouse(-1920, -100, 2560, 1440)

    axes = dict(devices[1].capabilities[ecodes.EV_ABS])
    assert (axes[ecodes.ABS_X].min, axes[ecodes.ABS_X].max) == (-1920, 2560)
    assert (axes[ecodes.ABS_Y].min, axes[ecodes.ABS_Y].max) == (-100, 1440)


def test_the_mouse_is_replaced_only_when_the_layout_changes(devices, set_monitors):
    set_monitors((0, 0, 1920, 1080), (1920, 0, 1280, 720))
    rect = service._virtual_screen_rect()
    daemon = SimpleNamespace(
        mouse=service.Mouse(*rect), _mouse_adapter=Mock(), _virtual_screen_rect=rect
    )
    old_mouse = daemon.mouse

    service.HintsService.on_size_changed(daemon, None)
    assert daemon.mouse is old_mouse

    # the left monitor moves, but the right and bottom edges stay the same
    set_monitors((100, 0, 1820, 1080), (1920, 0, 1280, 720))
    service.HintsService.on_size_changed(daemon, None)
    assert daemon.mouse is not old_mouse
    assert daemon._mouse_adapter._mouse is daemon.mouse
    assert old_mouse.absolute_mouse is None


@pytest.fixture
def hold(config, monkeypatch):
    """Hold a key and return how far the mouse moves or scrolls each time."""

    def _hold(mode, key, times, **options):
        monkeypatch.setattr(service, "config", {**config, **options})
        steps = []
        mouse = SimpleNamespace(
            move=lambda x, y, absolute: steps.append((x, y)),
            scroll=lambda x, y, absolute: steps.append((x, y)),
        )
        state = {}
        for time in times:
            monkeypatch.setattr(service, "time", lambda time=time: time)
            state = service.Mouse.do_mouse_action(mouse, state, key, mode.value)
        return steps

    return _hold


@pytest.mark.parametrize(
    "mode, key, step",
    [
        (MouseMode.MOVE, "h", (-10, 0)),
        (MouseMode.MOVE, "j", (0, 10)),
        (MouseMode.MOVE, "k", (0, -10)),
        (MouseMode.MOVE, "l", (10, 0)),
        (MouseMode.SCROLL, "h", (-5, 0)),
        (MouseMode.SCROLL, "j", (0, -5)),
        (MouseMode.SCROLL, "k", (0, 5)),
        (MouseMode.SCROLL, "l", (5, 0)),
    ],
)
def test_directions(hold, mode, key, step):
    assert hold(mode, key, [0]) == [step]


def test_other_keys_do_nothing(hold):
    assert hold(MouseMode.MOVE, "x", [0]) == []


@pytest.mark.parametrize(
    "mode, name", [(MouseMode.MOVE, "move"), (MouseMode.SCROLL, "scroll")]
)
def test_holding_a_key_speeds_up_after_the_rampup_time(hold, mode, name):
    options = {
        f"mouse_{name}_pixel": 2,
        f"mouse_{name}_pixel_sensitivity": 7,
        f"mouse_{name}_rampup_time": 1,
    }

    steps = hold(mode, "l", [0, 0.5, 0.9, 1, 1.1, 1.2], **options)

    assert [x for x, _ in steps] == [2, 2, 2, 9, 16, 23]


def test_a_hint_is_clicked_after_the_overlay_is_gone(monkeypatch):
    calls = []
    display = SimpleNamespace(sync=lambda: calls.append("overlay is gone"))
    monkeypatch.setattr(
        service,
        "Gdk",
        SimpleNamespace(Display=SimpleNamespace(get_default=lambda: display)),
    )
    daemon = SimpleNamespace(
        mouse=SimpleNamespace(click=lambda *_, **__: calls.append("click"))
    )
    action = {
        "action": "click",
        "x": 1,
        "y": 2,
        "repeat": 1,
        "button": MouseButton.LEFT,
    }

    service.HintsService._perform_mouse_action(daemon, action, None)

    assert calls == ["overlay is gone", "click"]
