"""Tests for holding the keys that move the mouse and scroll."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from gi.repository import Gdk

from hints.huds import interceptor
from hints.huds.interceptor import InterceptorWindow, needs_keyboard_before_press
from hints.mouse_enums import MouseMode
from hints.window_systems.gnome import Gnome
from hints.window_systems.hyprland import Hyprland
from hints.window_systems.sway import Sway
from hints.window_systems.x11 import X11


class FakeGLib:
    """GLib timers that only run when the test moves the time forward."""

    SOURCE_CONTINUE = True
    SOURCE_REMOVE = False

    def __init__(self):
        self.now = 0
        self.timers = {}
        self.last_id = 0

    def timeout_add(self, interval, callback):
        self.last_id += 1
        self.timers[self.last_id] = [self.now + interval, interval, callback]
        return self.last_id

    def source_remove(self, timer_id):
        del self.timers[timer_id]

    def advance(self, milliseconds):
        end = self.now + milliseconds
        while due := [i for i, timer in self.timers.items() if timer[0] <= end]:
            timer_id = min(due, key=lambda i: self.timers[i][0])
            timer = self.timers[timer_id]
            self.now = timer[0]
            timer[0] += timer[1]
            if not timer[2]():
                self.timers.pop(timer_id, None)
        self.now = end


class FakeInterceptor:
    """Interceptor with the real key handling, but without a window."""

    on_key_press = InterceptorWindow.on_key_press
    on_key_release = InterceptorWindow.on_key_release
    finish = InterceptorWindow.finish
    _on_destroy = InterceptorWindow._on_destroy
    _on_focus = InterceptorWindow._on_focus
    _start_repeating = InterceptorWindow._start_repeating
    _on_repeat_delay = InterceptorWindow._on_repeat_delay
    _perform_held_key = InterceptorWindow._perform_held_key
    _stop_repeating = InterceptorWindow._stop_repeating

    def __init__(self, config, mode):
        self.config = {**config, "match_keys_in_any_layout": False}
        self.mouse_mode = mode
        self.key_press_state = {}
        self.first_move = False
        self.on_complete = Mock()
        self.on_keyboard = None
        self.destroy = self._on_destroy
        self._held_keycode = self._repeat_timer = None
        self._mouse = Mock()
        self._mouse.do_mouse_action.side_effect = self.record
        self.steps = []

    def record(self, state, key, mode):
        assert mode == self.mouse_mode
        self.steps.append(key)
        return {"steps": state.get("steps", 0) + 1}

    def press(self, key):
        keyval = key if isinstance(key, int) else ord(key)
        event = SimpleNamespace(keyval=keyval, hardware_keycode=keyval)
        self.on_key_press(None, event)

    def release(self, key):
        self.on_key_release(None, SimpleNamespace(hardware_keycode=ord(key)))


@pytest.fixture
def clock(monkeypatch):
    fake = FakeGLib()
    monkeypatch.setattr(interceptor, "GLib", fake)
    return fake


@pytest.fixture(params=[MouseMode.MOVE, MouseMode.SCROLL])
def window(request, config, clock):
    config.update({"mouse_repeat_delay": 0.15, "mouse_repeat_interval": 0.04})
    return FakeInterceptor(config, request.param)


def test_a_tap_is_one_step(window, clock):
    window.press("j")
    clock.advance(140)
    window.release("j")
    clock.advance(1000)

    assert window.steps == ["j"]


def test_holding_a_key_repeats_it_until_it_is_released(window, clock):
    window.press("j")
    clock.advance(150)
    assert len(window.steps) == 2

    clock.advance(400)
    assert len(window.steps) == 12

    window.release("j")
    clock.advance(1000)
    assert len(window.steps) == 12
    assert not clock.timers


def test_repeats_from_the_system_are_ignored(window, clock):
    for _ in range(5):
        window.press("j")

    assert window.steps == ["j"]
    assert len(clock.timers) == 1


def test_the_speed_starts_over_for_every_key_press(window, clock):
    window.press("j")
    clock.advance(500)
    window.release("j")
    window.press("j")

    assert window.key_press_state == {"steps": 1}


def test_the_last_key_pressed_wins(window, clock):
    window.press("j")
    clock.advance(200)
    window.press("l")
    window.release("j")
    window.steps.clear()
    clock.advance(200)

    assert set(window.steps) == {"l"}
    window.release("l")
    assert not clock.timers


def test_other_keys_do_not_repeat(window, clock):
    window.press("x")

    assert window.steps == []
    assert not clock.timers


def test_closing_while_a_key_is_held_stops_it(window, clock):
    window.press("j")
    clock.advance(200)
    window.press(Gdk.KEY_Escape)
    window.steps.clear()
    clock.advance(1000)

    assert window.on_complete.called
    assert window.steps == []
    assert not clock.timers


def test_losing_the_keyboard_stops_it(window, clock):
    window.press("j")
    window._stop_repeating(None, None)  # connected to focus-out-event
    clock.advance(1000)

    assert window.steps == ["j"]


def test_the_exit_key_closes_without_the_daemon(window):
    window._mouse.click.side_effect = ConnectionRefusedError

    with pytest.raises(ConnectionRefusedError):
        window.press(Gdk.KEY_Escape)

    assert window.on_complete.called


def test_getting_the_keyboard_is_reported_once(config):
    window = FakeInterceptor(config, MouseMode.MOVE)
    window._on_focus()
    window.on_keyboard = report = Mock()

    window._on_focus()
    window._on_focus()

    report.assert_called_once_with()


@pytest.mark.parametrize(
    ("window_system", "expected"),
    [(Hyprland, True), (Sway, False), (Gnome, False), (X11, False)],
)
def test_only_hyprland_presses_after_the_keyboard(window_system, expected):
    window_system = window_system.__new__(window_system)

    assert needs_keyboard_before_press(window_system) == expected
