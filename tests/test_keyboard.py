"""Tests for reading the keyboards during a drag."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from evdev import InputEvent, ecodes
from gi.repository import Gdk

from hints import keyboard
from hints.huds import interceptor
from hints.huds.interceptor import KeyboardDrag
from hints.mouse_enums import MouseButton, MouseButtonState

# Hardware keycodes
H, L, ESCAPE, ALT = (
    code + 8 for code in (ecodes.KEY_H, ecodes.KEY_L, ecodes.KEY_ESC, ecodes.KEY_LEFTALT)
)


class FakeGLib:
    """GLib main loop that the test runs by hand."""

    SOURCE_CONTINUE = True
    SOURCE_REMOVE = False
    IO_IN = IO_HUP = IO_ERR = 0

    def __init__(self):
        self.sources = {}
        self.last_id = 0

    def add(self, callback, *args):
        self.last_id += 1
        self.sources[self.last_id] = (callback, args)
        return self.last_id

    def io_add_watch(self, fd, _condition, callback):
        return self.add(callback, fd, None)

    def timeout_add(self, _interval, callback):
        return self.add(callback)

    timeout_add_seconds = timeout_add

    def idle_add(self, callback):
        callback()

    def source_remove(self, source_id):
        del self.sources[source_id]


class FakeKeyboard:
    """Keyboard that only sends keys to the program that blocked it."""

    def __init__(self, fd, held=(), remapped=False):
        self.fd = fd
        self.held = {key - 8 for key in held}
        self.remapped = remapped
        self.events = []
        self.blocked = False
        self.closed = False
        self.unplugged = False

    def active_keys(self):
        return list(self.held)

    def grab(self):
        if self.remapped:
            raise OSError(16, "Device or resource busy")
        self.blocked = True

    def close(self):
        self.blocked = False
        self.closed = True

    def read(self):
        if self.unplugged:
            raise OSError(19, "No such device")
        events, self.events = self.events, []
        return iter(events)


class Drag:
    """A drag with fake keyboards and a mouse that remembers what it did."""

    def __init__(self, monkeypatch, config, *keyboards):
        self.glib = FakeGLib()
        self.alarm = 0
        self.keyboards = keyboards
        monkeypatch.setattr(keyboard, "GLib", self.glib)
        monkeypatch.setattr(interceptor, "GLib", self.glib)
        monkeypatch.setattr(keyboard, "open_keyboards", lambda: list(keyboards))
        monkeypatch.setattr(keyboard, "signal", Mock())
        monkeypatch.setattr(keyboard, "setitimer", self.set_alarm)
        keymap = SimpleNamespace(translate_keyboard_state=self.translate)
        gdk = Mock(wraps=Gdk)
        gdk.Keymap.get_for_display = lambda _: keymap
        gdk.Display.get_default = lambda: None
        monkeypatch.setattr(interceptor, "Gdk", gdk)

        self.mouse = Mock()
        self.mouse.do_mouse_action.return_value = {}
        self.press_button = Mock()
        self.on_complete = Mock()
        self.on_unavailable = Mock()
        self.drag = KeyboardDrag(
            {**config, "match_keys_in_any_layout": False},
            0,
            press=self.press_button,
            on_complete=self.on_complete,
            on_unavailable=self.on_unavailable,
            mouse=self.mouse,
        )

    def set_alarm(self, _timer, seconds):
        self.alarm = seconds

    def translate(self, keycode, _state, _layout):
        keyval = {H: ord("h"), L: ord("l"), ESCAPE: Gdk.KEY_Escape}
        return True, keyval.get(keycode, 0), 0, 0, 0

    def send(self, key, value, device=None):
        device = device or self.keyboards[0]
        (device.held.add if value else device.held.discard)(key - 8)
        device.events.append(InputEvent(0, 0, ecodes.EV_KEY, key - 8, value))
        self.run(device)

    def run(self, device):
        for source_id, (callback, args) in list(self.glib.sources.items()):
            if args and args[0] == device.fd and not callback(*args):
                self.glib.sources.pop(source_id, None)

    @property
    def steps(self):
        return [call.args[1] for call in self.mouse.do_mouse_action.call_args_list]

    @property
    def released_button(self):
        return any(
            call.args[2:] == (MouseButton.LEFT, (MouseButtonState.UP,))
            for call in self.mouse.click.call_args_list
        )

    def assert_everything_is_given_back(self):
        assert all(device.closed for device in self.keyboards)
        assert not self.glib.sources
        assert self.alarm == 0


@pytest.fixture
def start(monkeypatch, config):
    return lambda *keyboards: Drag(monkeypatch, config, *keyboards)


def test_the_drag_starts_once_all_keys_are_released(start):
    device = FakeKeyboard(3, held=[ALT, L])
    drag = start(device)
    drag.send(L, 0)
    assert not device.blocked
    drag.press_button.assert_not_called()

    drag.send(ALT, 0)

    assert device.blocked
    drag.press_button.assert_called_once()
    assert drag.steps == []


def test_a_direction_key_moves_until_it_is_released(start):
    drag = start(FakeKeyboard(3))
    timers = len(drag.glib.sources)

    drag.send(L, 1)
    assert drag.steps == ["l"]
    assert len(drag.glib.sources) == timers + 1

    # Repeated by the system
    drag.send(L, 2)
    assert drag.steps == ["l"]

    drag.send(L, 0)
    assert len(drag.glib.sources) == timers


def test_the_exit_key_ends_the_drag_while_a_key_is_held(start):
    drag = start(FakeKeyboard(3), FakeKeyboard(4))
    drag.send(L, 1)

    drag.send(ESCAPE, 1, drag.keyboards[1])

    assert drag.released_button
    drag.on_complete.assert_called_once()
    drag.assert_everything_is_given_back()


def test_unplugging_the_last_keyboard_ends_the_drag(start):
    drag = start(FakeKeyboard(3), FakeKeyboard(4))
    drag.send(L, 1)

    for device in drag.keyboards:
        assert not drag.released_button
        device.unplugged = True
        drag.run(device)

    assert drag.released_button
    drag.on_complete.assert_called_once()
    drag.assert_everything_is_given_back()


def test_keyboards_used_by_a_program_that_remaps_keys_are_skipped(start):
    drag = start(FakeKeyboard(3, remapped=True), FakeKeyboard(4))

    drag.send(L, 1, drag.keyboards[1])

    assert drag.keyboards[0].closed
    assert drag.steps == ["l"]


def test_without_a_keyboard_the_drag_does_not_start(start):
    drag = start(FakeKeyboard(3, remapped=True))

    drag.on_unavailable.assert_called_once()
    drag.press_button.assert_not_called()
    drag.on_complete.assert_not_called()


def test_the_keyboards_are_given_back_after_an_error(start):
    drag = start(FakeKeyboard(3))
    drag.mouse.do_mouse_action.side_effect = ConnectionRefusedError

    with pytest.raises(ConnectionRefusedError):
        drag.send(L, 1)

    drag.on_complete.assert_called_once()
    drag.assert_everything_is_given_back()


def test_hints_is_stopped_if_it_hangs_while_the_keyboards_are_blocked(start):
    drag = start(FakeKeyboard(3))

    assert drag.alarm == keyboard.MAX_HANG_S


@pytest.mark.parametrize(
    "capabilities, is_keyboard",
    [
        ("402000000 3803078f800d001 feffffdfffefffff fffffffffffffffe", True),
        ("1f0000 0 0 0 0", False),
        ("10000000000000 0", False),
    ],
)
def test_only_keyboards_are_opened(monkeypatch, tmp_path, capabilities, is_keyboard):
    folder = tmp_path / "event7/device/capabilities"
    folder.mkdir(parents=True)
    (folder / "key").write_text(capabilities + "\n")
    monkeypatch.setattr(keyboard, "INPUT_DEVICES", tmp_path)
    monkeypatch.setattr(keyboard, "InputDevice", lambda path: path)

    assert keyboard.open_keyboards() == ["/dev/input/event7"] * is_keyboard


def test_keyboards_without_access_are_skipped(monkeypatch, tmp_path):
    folder = tmp_path / "event7/device/capabilities"
    folder.mkdir(parents=True)
    (folder / "key").write_text("fffffffffffffffe\n")
    monkeypatch.setattr(keyboard, "INPUT_DEVICES", tmp_path)
    monkeypatch.setattr(keyboard, "InputDevice", Mock(side_effect=PermissionError))

    assert keyboard.open_keyboards() == []
    assert not keyboard.is_any_key_held()
