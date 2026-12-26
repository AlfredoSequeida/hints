"""Tests for creating hints and finding the window system."""

from types import SimpleNamespace

import pytest

from hints import hints
from hints.backends.exceptions import AccessibleChildrenNotFoundError
from hints.window_systems.exceptions import WindowSystemNotSupported
from hints.window_systems.window_system_type import (
    WindowSystemType,
    get_window_system_type,
)


@pytest.mark.parametrize(
    "children, length", [(1, 1), (2, 1), (26, 1), (27, 2), (676, 2), (677, 3)]
)
def test_every_child_gets_a_unique_hint(config, children, length):
    result = hints.get_hints(list(range(children)), config["alphabet"])

    assert list(result.values()) == list(range(children))
    assert {len(hint) for hint in result} == {length}


def test_hints_only_use_the_alphabet():
    result = hints.get_hints(list(range(9)), "xyz")

    assert list(result) == ["xx", "xy", "xz", "yx", "yy", "yz", "zx", "zy", "zz"]


def test_no_children_means_no_hints(config):
    assert hints.get_hints([], config["alphabet"]) == {}


def test_the_next_backend_is_used_when_one_finds_nothing(config, monkeypatch):
    class Empty:
        def __init__(self, _config, window_system, **_):
            self.window_system = window_system

        def get_children(self):
            raise AccessibleChildrenNotFoundError("app")

    class Working(Empty):
        def get_children(self):
            return ["child"]

    backends = {"atspi": Empty, "opencv": Working}
    monkeypatch.setattr(hints, "load_backend", backends.get)
    window_system = SimpleNamespace(
        focused_window_extents=(1, 2, 3, 4), knows_window_position=True
    )

    found, extents = hints.gather_hints(config, window_system)

    assert list(found.values()) == ["child"]
    assert extents == (1, 2, 3, 4)


@pytest.mark.parametrize(
    "backend, knows_window_position, next_to_bars",
    [("atspi", True, False), ("atspi", False, True), ("opencv", False, False)],
)
def test_overlay_is_next_to_bars_if_the_window_position_is_unknown(
    config, monkeypatch, backend, knows_window_position, next_to_bars
):
    config["backends"]["enable"] = [backend]
    child = SimpleNamespace(get_children=lambda: ["child"])
    window_system = SimpleNamespace(
        focused_window_extents=(1, 2, 3, 4),
        knows_window_position=knows_window_position,
    )
    child.window_system = window_system
    monkeypatch.setattr(hints, "load_backend", lambda _: lambda *_, **__: child)

    hints.gather_hints(config, window_system)

    assert window_system.overlay_next_to_bars == next_to_bars


@pytest.fixture
def detect(monkeypatch):
    """Detect the window system from a list of running processes."""

    def _detect(*processes, session=WindowSystemType.WAYLAND):
        ps_output = SimpleNamespace(stdout="\n".join(processes))
        monkeypatch.setattr(hints, "run", lambda *_, **__: ps_output)
        monkeypatch.setattr(hints, "get_window_system_type", lambda: session)
        monkeypatch.setattr(hints, "get_window_system_class", lambda name: name)
        return hints.get_window_system()

    return _detect


@pytest.mark.parametrize(
    "process, expected",
    [
        ("sway", "sway"),
        ("Hyprland", "hyprland"),
        ("plasmashell", "plasmashell"),
        ("gnome-shell", "gnome-shell"),
        ("niri", "niri"),
        ("mango", "mango"),
        # NixOS wraps programs, and process names are cut to 15 characters
        (".sway-wrapped", "sway"),
        (".Hyprland-wrapp", "hyprland"),
        (".plasmashell-wr", "plasmashell"),
        (".gnome-shell-wr", "gnome-shell"),
    ],
)
def test_wayland_window_system_is_detected(detect, process, expected):
    assert detect("systemd", process, "bash") == expected


def test_similar_process_names_are_ignored(detect):
    assert detect("swaybg", "swayidle", "niri-session", "Hyprland") == "hyprland"


def test_unknown_wayland_window_system_is_reported(detect):
    with pytest.raises(WindowSystemNotSupported):
        detect("systemd", "bash")


def test_x11_does_not_look_at_processes(detect):
    assert detect("sway", session=WindowSystemType.X11) == "x11"


@pytest.mark.parametrize(
    "session, wayland_display, expected",
    [
        ("wayland", "", WindowSystemType.WAYLAND),
        ("x11", "", WindowSystemType.X11),
        ("tty", "", WindowSystemType.X11),
        ("", "", WindowSystemType.X11),
        # systemd user services don't always get XDG_SESSION_TYPE
        ("", "wayland-1", WindowSystemType.WAYLAND),
    ],
)
def test_session_type(monkeypatch, session, wayland_display, expected):
    monkeypatch.setenv("XDG_SESSION_TYPE", session)
    monkeypatch.setenv("WAYLAND_DISPLAY", wayland_display)

    assert get_window_system_type() == expected
