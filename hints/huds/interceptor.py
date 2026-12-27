"""Popup window to intercept keyboard events.

This is a way to work around applications that listen for keyboard
events, which interfere with the keyboard events to perform mouse
movements.

By creting a small window (like 1x1 pixel) over the corner of the taget
application, we can grab keyboard focus thus preventing the target
application from grabbing focus and interfering with the events we are
listening for.
"""

from __future__ import annotations

from typing import Any, Callable, NamedTuple

from gi import require_foreign, require_version

from hints import mouse as default_mouse_client
from hints.keyboard import Keyboards
from hints.mouse_enums import MouseButton, MouseButtonState, MouseMode
from hints.utils import HintsConfig, keyval_in_any_layout

require_version("Gdk", "3.0")
require_version("Gtk", "3.0")
require_foreign("cairo")

from gi.repository import Gdk, GLib, Gtk


def needs_keyboard_before_press(window_system) -> bool:
    """Whether a drag has to start after the interceptor has the keyboard.

    Hyprland releases all mouse buttons when a window like the interceptor takes the
    keyboard. Elsewhere the button is pressed first: on GNOME, the press would take the
    keyboard away from the interceptor.

    :param window_system: The current window system.
    """
    return window_system is not None and window_system.window_system_name == "Hyprland"


class MouseKeys:
    """Moves the mouse or scrolls with the direction keys, until the exit key."""

    def __init__(self, config: HintsConfig, mouse_mode: MouseMode, mouse=None):
        """Mouse keys constructor.

        :param config: Hints config.
        :param mouse_mode: Whether to move the mouse or to scroll.
        :param mouse: Object exposing the hints.mouse client interface
            (click/move/do_mouse_action taking enums). Defaults to the
            socket client. The daemon injects an in-process adapter so the
            interceptor does not deadlock talking to the daemon's own socket.
        """
        self.config = config
        self.mouse_mode = mouse_mode
        self.mouse_direction_keys = "".join(
            config[f"mouse_{mode}_{direction}"]
            for mode in ("move", "scroll")
            for direction in ("left", "right", "up", "down")
        )
        self.key_press_state: dict[str, Any] = {}

        # The direction key being held, and the timer that repeats it.
        self._held_key = ""
        self._held_keycode: int | None = None
        self._repeat_timer: int | None = None
        self.first_move = True
        self._mouse = mouse if mouse is not None else default_mouse_client

    def finish(self):
        """Give the keyboard back."""
        raise NotImplementedError()

    def _start_repeating(self, key: str, keycode: int):
        """Perform the action for a direction key until the key is released.

        The system also repeats keys, but it waits long enough before the first
        repeat to make the movement stutter.

        :param key: The direction key.
        :param keycode: Hardware keycode of the key.
        """
        self._stop_repeating()
        self._held_key = key
        self._held_keycode = keycode
        self._perform_held_key()
        self._repeat_timer = GLib.timeout_add(
            round(self.config["mouse_repeat_delay"] * 1000), self._on_repeat_delay
        )

    def _on_repeat_delay(self) -> bool:
        """Start repeating at the regular interval."""
        self._repeat_timer = GLib.timeout_add(
            round(self.config["mouse_repeat_interval"] * 1000), self._perform_held_key
        )
        self._perform_held_key()
        return GLib.SOURCE_REMOVE

    def _perform_held_key(self) -> bool:
        """Move or scroll one step in the direction of the held key."""
        self.key_press_state = self._mouse.do_mouse_action(
            self.key_press_state, self._held_key, self.mouse_mode
        )
        return GLib.SOURCE_CONTINUE

    def _stop_repeating(self, *_):
        """Stop moving or scrolling."""
        if self._repeat_timer is not None:
            GLib.source_remove(self._repeat_timer)
        self._repeat_timer = None
        self._held_keycode = None
        self.key_press_state = {}

    def on_key_release(self, _, event):
        """Handle key releases :param event: Event object."""
        if event.hardware_keycode == self._held_keycode:
            self._stop_repeating()

    def on_key_press(self, _, event):
        """Handle key presses :param event: Event object."""
        if event.hardware_keycode == self._held_keycode:
            # Repeated by the system
            return

        resolved_keyval = (
            keyval_in_any_layout(
                event, self.mouse_direction_keys, (self.config["exit_key"],)
            )
            if self.config["match_keys_in_any_layout"]
            else event.keyval
        )
        keyval_lower = Gdk.keyval_to_lower(resolved_keyval)

        if keyval_lower == self.config["exit_key"]:
            try:
                self._mouse.click(
                    0, 0, MouseButton.LEFT, (MouseButtonState.UP,), absolute=False
                )
            finally:
                # Always give the keyboard back, even if hintsd is not running.
                self.finish()
            return

        if self.first_move:
            # Some window system like Hyprland require mouse movemovement to
            # focus the window being interacted with. So we do a very small move to
            # refocus the window
            self._mouse.move(0, 1, absolute=False)
            self._mouse.move(0, -1, absolute=False)
            self.first_move = False

        mode = "move" if self.mouse_mode == MouseMode.MOVE else "scroll"
        for direction in ("left", "right", "up", "down"):
            if self.config[f"mouse_{mode}_{direction}"] == chr(keyval_lower):
                self._start_repeating(chr(keyval_lower), event.hardware_keycode)
                break


class InterceptorWindow(MouseKeys, Gtk.Window):
    """Composite widget to overlay hints over a window."""

    def __init__(
        self,
        x_pos: float,
        y_pos: float,
        width: float,
        height: float,
        mouse_action: dict[str, Any],
        config: HintsConfig,
        is_wayland=False,
        mouse=None,
        on_complete: Callable[[], None] | None = None,
        on_keyboard: Callable[[], None] | None = None,
    ):
        """Hint overlay constructor.

        :param x_pos: X window position.
        :param y_pos: Y window position.
        :param width: Window width.
        :param height: Window height.
        :param mouse_action: Mouse action information.
        :param config: Hints config.
        :param mouse: See :class:`MouseKeys`.
        :param on_complete: Called once the interceptor is done. When
            omitted, the window quits the GTK main loop (standalone).
        :param on_keyboard: Called once the interceptor has the keyboard.
        """
        Gtk.Window.__init__(self, Gtk.WindowType.POPUP)
        MouseKeys.__init__(
            self,
            config,
            MouseMode.MOVE if mouse_action["action"] == "grab" else MouseMode.SCROLL,
            mouse,
        )

        self.width = width
        self.height = height
        self.mouse_action = mouse_action
        self.is_wayland = is_wayland
        self.on_complete = on_complete
        self.on_keyboard = on_keyboard

        # composite setup
        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        self.set_visual(visual)

        # window setup
        self.set_app_paintable(True)
        self.set_decorated(False)
        self.set_accept_focus(True)
        self.set_sensitive(True)
        self.set_default_size(self.width, self.height)
        self.move(x_pos, y_pos)

        self.connect("destroy", self._on_destroy)
        self.connect("key-press-event", self.on_key_press)
        self.connect("key-release-event", self.on_key_release)
        # The key release goes elsewhere once the keyboard is lost.
        self.connect("focus-out-event", self._stop_repeating)
        self.connect("grab-broken-event", self._stop_repeating)
        self.connect("show", self.on_grab)
        self.connect("focus-in-event", self._on_focus)

    def finish(self):
        """Close the window, which gives the keyboard back."""
        self.destroy()

    def _on_destroy(self, *_):
        """Handle window teardown.

        Invokes the completion callback when one was provided (daemon
        mode), otherwise quits the GTK main loop (standalone mode).
        """
        self._stop_repeating()
        if self.on_complete is not None:
            self.on_complete()
        else:
            Gtk.main_quit()

    def _on_focus(self, *_):
        """Report the first time that the window gets the keyboard."""
        if self.on_keyboard is not None:
            self.on_keyboard()
        self.on_keyboard = None

    def on_grab(self, window):
        """Force keyboard grab to listen for keybaord events.

        :param window: Window object.
        """
        if not self.is_wayland:
            seat = Gdk.Display.get_default().get_default_seat()
            seat.grab(
                window.get_window(),
                Gdk.SeatCapabilities.KEYBOARD,
                False,
                None,
                None,
                None,
            )


class KeyEvent(NamedTuple):
    """The part of a GDK key event that is needed to move the mouse."""

    keyval: int
    hardware_keycode: int
    state: Gdk.ModifierType = Gdk.ModifierType(0)


class KeyboardDrag(MouseKeys):
    """A drag that reads the keyboards, instead of opening a window for the keys.

    A window that takes the keyboard makes many Wayland compositors refuse or cancel
    drags between apps, such as moving files or browser tabs. During those drags it also
    wouldn't notice when a key is released, and keep moving the mouse. On X11, some apps
    such as Firefox can only start those drags if they can take the keyboard themselves.
    """

    def __init__(
        self,
        config: HintsConfig,
        layout: int,
        press: Callable[[], None],
        on_complete: Callable[[], None],
        on_unavailable: Callable[[], None],
        mouse=None,
    ):
        """Start a drag once all keys are released.

        :param config: Hints config.
        :param layout: Index of the current keyboard layout.
        :param press: Presses the mouse button where the drag starts.
        :param on_complete: Called at the end of the drag.
        :param on_unavailable: Called instead of starting if no keyboard can be read.
        :param mouse: See :class:`MouseKeys`.
        """
        super().__init__(config, MouseMode.MOVE, mouse)
        self._layout = layout
        self._press = press
        self._on_complete = on_complete
        self._on_unavailable = on_unavailable
        self._started = False
        self._keyboards = Keyboards(
            on_ready=self._start,
            on_press=self._on_keycode_press,
            on_release=self._on_keycode_release,
            on_lost=self._on_lost,
        )

    def _start(self):
        """Start to drag. Key events after the click would make it invalid."""
        self._started = True
        try:
            self._press()
        except Exception:
            self.finish()
            raise

    def _keyval(self, keycode: int) -> int:
        """Get what a key types in the current keyboard layout.

        :param keycode: Hardware keycode of the key.
        """
        keymap = Gdk.Keymap.get_for_display(Gdk.Display.get_default())
        return keymap.translate_keyboard_state(
            keycode, Gdk.ModifierType(0), self._layout
        )[1]

    def _on_keycode_press(self, keycode: int):
        """Handle a pressed key.

        :param keycode: Hardware keycode of the key.
        """
        try:
            self.on_key_press(None, KeyEvent(self._keyval(keycode), keycode))
        except Exception:
            self.finish()
            raise

    def _on_keycode_release(self, keycode: int):
        """Handle a released key.

        :param keycode: Hardware keycode of the key.
        """
        self.on_key_release(None, KeyEvent(0, keycode))

    def _on_lost(self):
        """Stop when the last keyboard is unplugged."""
        if not self._started:
            self._on_unavailable()
            return
        try:
            self._mouse.click(
                0, 0, MouseButton.LEFT, (MouseButtonState.UP,), absolute=False
            )
        finally:
            self.finish()

    def finish(self):
        """Give the keyboards back."""
        self._stop_repeating()
        self._keyboards.close()
        self._on_complete()
