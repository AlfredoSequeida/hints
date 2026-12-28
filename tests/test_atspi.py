"""Tests for the positions that applications report through AT-SPI."""

from types import SimpleNamespace

import pytest

from hints.backends.atspi import Atspi, AtspiBackend
from hints.window_systems.window_system_type import WindowSystemType


class Element:
    """Stand-in for an accessible element at a position relative to its window."""

    def __init__(self, x, y, width, height, toolkit="", children=(), is_shown=True):
        self.extents = SimpleNamespace(x=x, y=y, width=width, height=height)
        self.is_shown = is_shown
        self.toolkit = toolkit
        self.children = children

    def get_extents(self, _):
        return self.extents

    def get_state_set(self):
        return SimpleNamespace(
            contains=lambda state: self.is_shown and state == Atspi.StateType.SHOWING
        )

    def get_child_count(self):
        return len(self.children)

    def get_child_at_index(self, index):
        return self.children[index]

    def get_application(self):
        return SimpleNamespace(
            get_toolkit_name=lambda: self.toolkit, get_toolkit_version=lambda: "3"
        )


@pytest.mark.parametrize(
    "desktop, toolkit, window, title_bar, button",
    [
        # No shadow
        ("sway", "Gecko", (0, 0, 800, 600), (0, 0, 800, 40), (100, 50)),
        ("sway", "gtk", (0, 0, 800, 600), (0, 0, 800, 40), (100, 50)),
        # GTK 3 without a title bar, so nothing is in the corner
        ("sway", "gtk", (0, 0, 800, 600), (30, 30, 700, 40), (100, 50)),
        # Firefox reports the visible window, and GTK 3 the one with its shadow.
        ("sway", "Gecko", (23, 15, 800, 600), (23, 15, 800, 40), (123, 65)),
        ("sway", "gtk", (0, 0, 846, 646), (23, 15, 800, 40), (123, 65)),
        # The window that GNOME reports starts at the shadow too.
        ("gnome", "Gecko", (23, 15, 754, 554), (23, 15, 754, 40), (100, 50)),
        ("gnome", "gtk", (0, 0, 800, 600), (23, 15, 754, 40), (100, 50)),
    ],
)
def test_positions_start_at_the_window(
    config, monkeypatch, desktop, toolkit, window, title_bar, button
):
    target = Element(*button, 20, 10)
    # GTK 3 reports hidden elements like this.
    hidden = Element(-(2**31), -(2**31), 1, 1, is_shown=False)
    root = Element(*window, toolkit, [hidden, Element(*title_bar), target])
    backend = AtspiBackend(
        config,
        SimpleNamespace(
            window_system_name=desktop,
            window_system_type=WindowSystemType.WAYLAND,
            focused_window_extents=(1000, 500, 800, 600),
            focused_applicaiton_name="app",
        ),
    )
    monkeypatch.setattr(backend, "get_atspi_active_window", lambda: root)
    monkeypatch.setattr(
        backend,
        "get_children_of_interest",
        lambda _, found: found.append(
            backend.get_relative_and_absolute_extents(target)
        ),
    )

    [(absolute, relative, _)] = backend.get_children()

    assert relative == (100, 50)
    assert absolute == (1100, 550)
