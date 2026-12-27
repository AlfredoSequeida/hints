"""Tests for the hint overlay: layers of overlapping hints and key presses."""

from random import Random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from gi.repository import Gdk

from hints.child import Child
from hints.huds import overlay
from hints.huds.overlay import OverlayWindow
from hints.mouse_enums import MouseButton

NO_MODIFIER = Gdk.ModifierType(0)


def overlaps(a, b, margin=0):
    (ax, ay, aw, ah), (bx, by, bw, bh) = a, b
    return (
        ax < bx + bw + margin
        and bx < ax + aw + margin
        and ay < by + bh + margin
        and by < ay + ah + margin
    )


def test_hints_that_do_not_overlap_share_a_layer():
    rects = {"a": (0, 0, 20, 10), "b": (30, 0, 20, 10), "c": (0, 50, 20, 10)}

    assert OverlayWindow._color_rects(rects, 0) == ({"a": 0, "b": 0, "c": 0}, 1)


def test_the_margin_counts_as_overlap():
    rects = {"a": (0, 0, 20, 10), "b": (22, 0, 20, 10)}

    assert OverlayWindow._color_rects(rects, 0)[1] == 1
    assert OverlayWindow._color_rects(rects, 5)[1] == 2


@pytest.mark.parametrize("seed", range(5))
def test_overlapping_hints_never_share_a_layer(seed):
    random = Random(seed)
    rects = {
        str(index): (
            random.uniform(-50, 600),
            random.uniform(-50, 400),
            random.uniform(15, 60),
            30,
        )
        for index in range(150)
    }

    layers, num_layers = OverlayWindow._color_rects(rects, 0)

    # Compare with the simple version: the first layer without an overlap.
    expected = {}
    for hint, rect in rects.items():
        taken = {
            layer for other, layer in expected.items() if overlaps(rect, rects[other])
        }
        expected[hint] = next(n for n in range(len(rects)) if n not in taken)
    assert layers == expected
    assert num_layers == max(expected.values()) + 1


class FakeOverlay:
    """Overlay with the real key handling, but without a window.

    Nothing is ever drawn, so this also checks that keys work before that happens.
    """

    on_key_press = OverlayWindow.on_key_press
    on_key_release = OverlayWindow.on_key_release
    _finish_drag = OverlayWindow._finish_drag
    update_hints = OverlayWindow.update_hints
    _finish = OverlayWindow._finish

    def __init__(self, config):
        for option in (
            "alphabet",
            "exit_key",
            "layer_toggle_key",
            "hover_modifier",
            "grab_modifier",
        ):
            setattr(self, option, config[option])
        self.match_keys_in_any_layout = False
        self.is_wayland = True
        self.drawing_area = Mock()
        self.on_complete = Mock()
        self.hide = Mock()
        self.num_layers = 1
        self.active_layer = 0
        self._last_key_time = self._finish_key_time = None
        self._waits_for_release = False
        self.open()

    def open(self, *hints):
        """Show new hints, like the daemon does when it reuses the overlay."""
        self.on_complete.reset_mock()
        self.hint_selector_state = ""
        self.mouse_action = {}
        self.hints = {
            hint: Child((x, 50), (x, 50), 10, 12)
            for hint, x in zip(hints or ("a", "s", "d"), (100, 200, 300))
        }

    def press(self, key, time=1, state=NO_MODIFIER):
        keyval = key if isinstance(key, int) else ord(key)
        event = SimpleNamespace(
            keyval=keyval, time=time, state=state, hardware_keycode=0, group=0
        )
        self.on_key_press(None, event)

    @property
    def closed(self):
        return self.on_complete.called


@pytest.fixture
def window(config, monkeypatch):
    # Shift is used up to type an uppercase letter
    keymap = SimpleNamespace(
        translate_keyboard_state=lambda *_: (True, 0, 0, 0, Gdk.ModifierType.SHIFT_MASK)
    )
    monkeypatch.setattr(
        overlay,
        "Gdk",
        SimpleNamespace(
            Display=Mock(),
            Keymap=SimpleNamespace(get_for_display=lambda _: keymap),
            ModifierType=Gdk.ModifierType,
            keyval_to_lower=Gdk.keyval_to_lower,
        ),
    )
    return FakeOverlay(config)


def test_typing_a_hint_clicks_it(window):
    window.open("aa", "as", "sa")

    window.press("a", time=1)
    assert set(window.hints) == {"aa", "as"}
    assert not window.closed

    window.press("s", time=2)
    assert window.closed
    assert window.mouse_action == {
        "action": "click",
        "x": 205,
        "y": 56,
        "repeat": 1,
        "button": MouseButton.LEFT,
    }


def test_a_hint_has_to_be_typed_completely(window):
    """The first letter can already leave only one hint."""
    window.open("aa", "as", "sa")

    window.press("s", time=1)
    assert set(window.hints) == {"sa"}
    assert not window.closed

    window.press("a", time=2)
    assert window.closed
    assert window.mouse_action["x"] == 305


def test_keys_that_match_no_hint_are_ignored(window):
    window.press("z")

    assert len(window.hints) == 3
    assert not window.closed


def test_uppercase_right_clicks(window):
    window.press("S", state=Gdk.ModifierType.SHIFT_MASK)

    assert window.mouse_action["action"] == "click"
    assert window.mouse_action["button"] == MouseButton.RIGHT


@pytest.mark.parametrize(
    "modifier, action", [("hover_modifier", "hover"), ("grab_modifier", "grab")]
)
def test_modifiers_change_the_action(window, config, modifier, action):
    window.press("s", state=Gdk.ModifierType(config[modifier]))

    assert window.mouse_action["action"] == action


@pytest.mark.parametrize("is_wayland", [True, False])
@pytest.mark.parametrize("held", [True, False])
def test_a_drag_waits_for_the_keys_only_if_they_can_be_read(
    window, config, monkeypatch, held, is_wayland
):
    window.is_wayland = is_wayland
    held_keys = {"alt", "s"} if held else set()
    monkeypatch.setattr(overlay, "is_any_key_held", lambda: bool(held_keys))

    window.press("s", state=Gdk.ModifierType(config["grab_modifier"]))
    assert window.mouse_action["read_keyboards"] == held

    for key in sorted(held_keys):
        window.on_complete.assert_not_called()
        window.press("x")
        held_keys.remove(key)
        window.on_key_release(None, None)
    window.on_complete.assert_called_once()
    assert window.mouse_action["action"] == "grab"


def test_numbers_set_the_amount_of_clicks(window):
    for time, key in enumerate("12s"):
        window.press(key, time=time)

    assert window.mouse_action["repeat"] == 12


def test_the_exit_key_closes_without_an_action(window, config):
    window.press(config["exit_key"])

    assert window.closed
    assert window.mouse_action == {}


def test_repeats_of_the_key_that_closed_the_overlay_are_ignored(window):
    """niri keeps sending the last key to the next overlay (#126)."""
    window.press("s", time=100)
    assert window.closed

    window.open()
    window.press("s", time=100)
    assert not window.closed

    window.press("s", time=200)
    assert window.closed


def test_keys_without_a_timestamp_always_work(window):
    """Virtual keyboards such as wtype send every key with time 0 (#128)."""
    for _ in range(3):
        window.open()
        window.press("s", time=0)
        assert window.closed
