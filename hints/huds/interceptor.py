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

from typing import Any, Callable

from gi import require_foreign, require_version

from hints import mouse as default_mouse_client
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


class InterceptorWindow(Gtk.Window):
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
        :param mouse: Object exposing the hints.mouse client interface
            (click/move/do_mouse_action taking enums). Defaults to the
            socket client. The daemon injects an in-process adapter so the
            interceptor does not deadlock talking to the daemon's own socket.
        :param on_complete: Called once the interceptor is done. When
            omitted, the window quits the GTK main loop (standalone).
        :param on_keyboard: Called once the interceptor has the keyboard.
        """
        super().__init__(Gtk.WindowType.POPUP)

        self.width = width
        self.height = height
        self.mouse_action = mouse_action
        self.config = config
        self.mouse_direction_keys = "".join(
            config[f"mouse_{mode}_{direction}"]
            for mode in ("move", "scroll")
            for direction in ("left", "right", "up", "down")
        )
        self.mouse_mode = (
            MouseMode.MOVE if mouse_action["action"] == "grab" else MouseMode.SCROLL
        )
        self.key_press_state: dict[str, Any] = {}

        # The direction key being held, and the timer that repeats it.
        self._held_key = ""
        self._held_keycode: int | None = None
        self._repeat_timer: int | None = None
        self.is_wayland = is_wayland
        self.first_move = True
        self._mouse = mouse if mouse is not None else default_mouse_client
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
                self.destroy()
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
