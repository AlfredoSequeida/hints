"""hintsd: the long-running hints daemon.

This service runs in the background and hints clients talk to it over a
Unix Domain Socket. It is responsible for:

- Performing mouse actions (click/move/scroll) by writing to custom uinput
  devices, which works on both X11 and Wayland.
- Gathering hints and displaying the hint overlay for the focused window
  (the ``show_hints`` request), so the per-press cost of importing
  GTK/AT-SPI/Wnck is paid once at startup rather than on every invocation.

Keeping this work in a warm, always-running process is what makes summoning
hints fast.
"""

from __future__ import annotations

import logging
import socket
from json import dumps, loads
from os import getenv, makedirs, path, remove
from signal import SIGINT, SIGTERM, signal
from time import sleep, time
from typing import Any, Callable, Iterable

from evdev import AbsInfo, UInput, ecodes
from gi import require_version

from hints.constants import SOCKET_MESSAGE_SIZE, UNIX_DOMAIN_SOCKET_FILE
from hints.mouse_enums import MouseButton, MouseButtonState, MouseMode
from hints.utils import load_config

require_version("Gdk", "3.0")
require_version("Gtk", "3.0")
require_version("Atspi", "2.0")
from gi.repository import Atspi, Gdk, GLib, Gtk

from hints.backends.atspi import is_atspi_bus_available
from hints.hints import create_gtk_window, gather_hints, get_window_system, load_backend
from hints.huds.interceptor import (
    InterceptorWindow,
    KeyboardDrag,
    needs_keyboard_before_press,
)
from hints.huds.overlay import OverlayWindow
from hints.window_systems.window_system_type import (
    WindowSystemType,
    get_window_system_type,
)

logger = logging.getLogger(__name__)


class _DaemonMouse:
    """In-process adapter exposing the hints.mouse client interface.

    ``InterceptorWindow`` normally drives the mouse over the socket. When it
    runs inside the daemon that would deadlock (the daemon would block waiting
    on its own loop to service the request), so this forwards calls to the
    daemon's ``Mouse`` device directly, converting enums to the raw values
    ``Mouse`` expects.
    """

    def __init__(self, mouse: "Mouse"):
        self._mouse = mouse

    def click(self, x, y, button, button_states, repeat=1, absolute=True):
        self._mouse.click(
            x,
            y,
            button.value,
            [state.value for state in button_states],
            repeat=repeat,
            absolute=absolute,
        )

    def move(self, x, y, absolute=True):
        self._mouse.move(x, y, absolute=absolute)

    def do_mouse_action(self, key_press_state, key, mode):
        return self._mouse.do_mouse_action(key_press_state, key, mode.value)


SERVICE_LOOP_MS_INTERVAL = 10
ATSPI_RETRY_INTERVAL_S = 5
config = load_config()


def _virtual_screen_rect() -> tuple[int, int, int, int]:
    """Edges of the full virtual desktop (bounding box of all monitors).

    Used to bound the absolute uinput device so absolute positions map across
    all monitors. The desktop does not always start at 0,0: compositors such as
    Hyprland allow monitors at any position, including negative ones. X11 is the
    exception: the device covers the whole X screen, which starts at 0,0 even if
    no monitor is there.

    :return: The edges of the desktop (min_x, min_y, max_x, max_y).
    """
    display = Gdk.Display.get_default()
    geometries = [
        display.get_monitor(index).get_geometry()
        for index in range(display.get_n_monitors())
    ]
    if not geometries:
        return 0, 0, 0, 0
    is_x11 = get_window_system_type() == WindowSystemType.X11
    return (
        0 if is_x11 else min(geometry.x for geometry in geometries),
        0 if is_x11 else min(geometry.y for geometry in geometries),
        max(geometry.x + geometry.width for geometry in geometries),
        max(geometry.y + geometry.height for geometry in geometries),
    )


class Mouse:
    """Mouse class for performing mouse actions (click, hover, move, etc).

    This uses uinput to support both X11 and Wayland.
    """

    def __init__(
        self,
        abs_min_x=0,
        abs_min_y=0,
        abs_max_x=10000,
        abs_max_y=10000,
        write_pause=0.03,
    ):

        keys = [button.value for button in MouseButton]
        self.write_pause = write_pause

        self.relative_mouse = UInput(
            {
                ecodes.EV_KEY: keys,
                ecodes.EV_REL: [
                    ecodes.REL_X,
                    ecodes.REL_Y,
                    ecodes.REL_HWHEEL,
                    ecodes.REL_WHEEL,
                ],
            },
            name="Hints relative mouse",
        )

        try:
            self.absolute_mouse = UInput(
                {
                    ecodes.EV_KEY: keys,
                    ecodes.EV_ABS: [
                        (
                            ecodes.ABS_X,
                            AbsInfo(
                                value=0,
                                min=abs_min_x,
                                max=abs_max_x,
                                fuzz=0,
                                flat=0,
                                resolution=0,
                            ),
                        ),
                        (
                            ecodes.ABS_Y,
                            AbsInfo(
                                value=0,
                                min=abs_min_y,
                                max=abs_max_y,
                                fuzz=0,
                                flat=0,
                                resolution=0,
                            ),
                        ),
                    ],
                },
                name="Hints absolute mouse",
            )
        except Exception:
            self.relative_mouse.close()
            self.relative_mouse = None
            raise

    def close(self):
        """Close the virtual uinput devices so they do not leak on reload."""
        for dev_attr in ("relative_mouse", "absolute_mouse"):
            dev = getattr(self, dev_attr, None)
            if dev is not None:
                try:
                    dev.close()
                except Exception:
                    pass
                setattr(self, dev_attr, None)

    def scroll(self, x: int, y: int, *_args, **_kwargs):
        """Scroll event.

        :param x: X scroll direction.
        :param y: Y scroll direction. :param *_args: Extra args to use
            the same interface as move. :param **_kwargs: Extra kwargs
            to use the same interface as move.
        """
        self.relative_mouse.write(ecodes.EV_REL, ecodes.REL_HWHEEL, int(x))
        self.relative_mouse.write(ecodes.EV_REL, ecodes.REL_WHEEL, int(y))
        self.relative_mouse.syn()

    def move(self, x: int, y: int, absolute: bool = True):
        """Move event.

        :param X: X move direction.
        :param y: Y move direction.
        :param absolute: Whether to move the mouse using an absolute
            position.
        """

        if absolute:
            self.absolute_mouse.write(ecodes.EV_ABS, ecodes.ABS_X, int(x))
            self.absolute_mouse.write(ecodes.EV_ABS, ecodes.ABS_Y, int(y))
            self.absolute_mouse.syn()

        else:
            self.relative_mouse.write(ecodes.EV_REL, ecodes.REL_X, int(x))
            self.relative_mouse.write(ecodes.EV_REL, ecodes.REL_Y, int(y))
            self.relative_mouse.syn()

        sleep(self.write_pause)

    def click(
        self,
        x: int,
        y: int,
        button: MouseButton,
        button_states: Iterable[MouseButtonState],
        repeat: int = 1,
        absolute: bool = True,
    ):
        """Click event.

        :param x: X position to click.
        :param y: Y position to click.
        :param button: Button to use for click.
        :param actions: Actions to use for the click button (button down
            / button up).
        :param repeat: Times to repeat a click.
        :param absolute: Whether the click position is absolute.
        """
        self.move(x, y, absolute=absolute)

        for _ in range(repeat):
            for button_state in button_states:
                self.relative_mouse.write(ecodes.EV_KEY, button, button_state)
                self.relative_mouse.syn()
                sleep(self.write_pause)

        if absolute:
            # small move to clear previous write incase the previous move wants
            # to be repeated
            self.move(x + 1, y, absolute=True)
            self.move(x - 1, y, absolute=True)

    def do_mouse_action(
        self,
        key_press_state: dict[str, Any],
        key: str,
        mode: MouseMode,
    ):
        """Perform mouse action.

        :param key_press_state: State containing key press event data
            used for ramping up speeds.
        :param key: The key to perform a mouse action for.
        :param mode: The mouse mode.
        """
        key_press_state.setdefault("start_time", time())

        pixels = 1
        sensitivity = 1
        rampup_time = 1
        mouse_navigation_action = self.move
        left = "h"
        right = "l"
        up = "k"
        down = "j"

        if mode == MouseMode.MOVE.value:
            pixels = config["mouse_move_pixel"]
            sensitivity = config["mouse_move_pixel_sensitivity"]
            rampup_time = config["mouse_move_rampup_time"]
            left = config["mouse_move_left"]
            right = config["mouse_move_right"]

            # up and down are intentionally switched to keep the logic the same
            # as scrol
            up = config["mouse_move_down"]
            down = config["mouse_move_up"]

            mouse_navigation_action = self.move

        elif mode == MouseMode.SCROLL.value:
            pixels = config["mouse_scroll_pixel"]
            sensitivity = config["mouse_scroll_pixel_sensitivity"]
            rampup_time = config["mouse_scroll_rampup_time"]
            left = config["mouse_scroll_left"]
            right = config["mouse_scroll_right"]
            up = config["mouse_scroll_up"]
            down = config["mouse_scroll_down"]
            mouse_navigation_action = self.scroll

        key_press_state.setdefault("pixels", pixels)

        if time() - key_press_state["start_time"] >= rampup_time:
            key_press_state["pixels"] += sensitivity

        if key == left:
            mouse_navigation_action(-key_press_state["pixels"], 0, absolute=False)
        if key == right:
            mouse_navigation_action(key_press_state["pixels"], 0, absolute=False)
        if key == up:
            mouse_navigation_action(0, key_press_state["pixels"], absolute=False)
        if key == down:
            mouse_navigation_action(0, -key_press_state["pixels"], absolute=False)

        return key_press_state


class HintsService:
    """Hints daemon.

    Runs the background service that clients talk to over the Unix Domain
    Socket: performs mouse actions, gathers hints, and displays the hint
    overlay. Also detects events requiring the mouse devices to reload / be
    updated.
    """

    def __init__(self):
        """Hints service constructor."""
        Gtk.init()

        self.screen = Gdk.Screen.get_default()
        self._virtual_screen_rect = _virtual_screen_rect()
        self.mouse = Mouse(*self._virtual_screen_rect)

        # Hint overlay state. Only one overlay may be active at a time.
        self._overlay_active = False
        self._mouse_action: dict[str, Any] = {}
        self._overlay_window: OverlayWindow | None = None
        self._interceptor_window: InterceptorWindow | None = None
        self._keyboard_drag: KeyboardDrag | None = None
        self._window_system = None
        self._window_extents: tuple[int, int, int, int] | None = None
        self._config: dict[str, Any] | None = None
        # In-process mouse interface for the interceptor (avoids socket deadlock).
        self._mouse_adapter = _DaemonMouse(self.mouse)

        # Warm the AT-SPI connection and register a window:activate listener so
        # the active accessible is always cached before a hint trigger arrives.
        # This avoids the need to search the AT-SPI tree on every invocation.
        self._atspi_active_accessible: Atspi.Accessible | None = None
        self._atspi_listener: Atspi.EventListener | None = None
        if self._register_atspi_listener() == GLib.SOURCE_CONTINUE:
            logger.warning(
                "AT-SPI bus is unreachable; retrying every %d seconds",
                ATSPI_RETRY_INTERVAL_S,
            )
            GLib.timeout_add_seconds(
                ATSPI_RETRY_INTERVAL_S, self._register_atspi_listener
            )

        # Warm the Cairo font stack so the first hint render doesn't pay the
        # Freetype/Fontconfig cold-start cost. cairo.ImageSurface is in-memory
        # (no window needed) and its font cache is process-global.
        try:
            import cairo as _cairo

            _surf = _cairo.ImageSurface(_cairo.FORMAT_ARGB32, 1, 1)
            _cr = _cairo.Context(_surf)
            _cr.select_font_face(
                config.get("hints", {}).get("hint_font_face", "monospace"),
                _cairo.FONT_SLANT_NORMAL,
                _cairo.FONT_WEIGHT_BOLD,
            )
            _cr.set_font_size(config.get("hints", {}).get("hint_font_size", 12))
            _cr.text_extents("ab")
        except Exception:  # pylint: disable=broad-except
            logger.debug("Cairo font pre-warm failed", exc_info=True)

        # Optionally preload the opencv fallback backend so the first
        # opencv-backed hint does not pay the heavy cv2/numpy/pyscreenshot
        # import. Off by default: opencv is a fallback many users never
        # trigger, and the imports are large to keep resident in a long-lived
        # service. Opt in (config: backends.opencv.preload) for setups where
        # opencv is the primary backend.
        if (
            "opencv" in config["backends"]["enable"]
            and config["backends"]["opencv"]["preload"]
        ):
            try:
                load_backend("opencv")
                logger.debug("Preloaded opencv backend")
            except Exception:  # pylint: disable=broad-except
                logger.debug("opencv preload failed", exc_info=True)

        makedirs(path.dirname(UNIX_DOMAIN_SOCKET_FILE), mode=0o700, exist_ok=True)
        if path.exists(UNIX_DOMAIN_SOCKET_FILE):
            remove(UNIX_DOMAIN_SOCKET_FILE)

        self.socket = socket.socket(
            socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_NONBLOCK
        )
        self.socket.bind(UNIX_DOMAIN_SOCKET_FILE)
        self.socket.listen(1)
        GLib.timeout_add(SERVICE_LOOP_MS_INTERVAL, self.socket_connection)

        self.screen.connect("size-changed", self.on_size_changed)
        # A monitor can move without changing the size of the desktop.
        self.screen.connect("monitors-changed", self.on_size_changed)
        signal(SIGINT, self.on_interrupt)
        signal(SIGTERM, self.on_interrupt)

    def _register_atspi_listener(self) -> bool:
        """Warm the AT-SPI connection and register the window:activate listener.

        The bus may come up after the daemon does, so this doubles as a GLib
        timeout callback that repeats until the bus is reachable.

        :return: GLib.SOURCE_CONTINUE if the bus is unreachable and
            registration should be retried, otherwise GLib.SOURCE_REMOVE.
        """
        if not is_atspi_bus_available():
            return GLib.SOURCE_CONTINUE

        try:
            Atspi.get_desktop(0)
            listener = Atspi.EventListener.new(self._on_window_activate)
            listener.register("window:activate")
            self._atspi_listener = listener
            logger.debug("Registered AT-SPI window:activate listener")
        except Exception:  # pylint: disable=broad-except
            logger.debug("AT-SPI warm-up failed", exc_info=True)

        return GLib.SOURCE_REMOVE

    def _on_window_activate(self, event: Atspi.Event):
        """Cache the accessible window that just became active."""
        self._atspi_active_accessible = event.source

    def on_interrupt(self, *_):
        """Interrupt handler to clean up."""
        self.mouse.close()
        self.socket.close()
        Gtk.main_quit()

    def on_size_changed(self, screen: Gdk.Screen):
        """Screen size change event handler to update the mouse device min/max
        values for correct absolute position movement.

        :param screen: The screen object for the event.
        """
        new_rect = _virtual_screen_rect()
        if new_rect == self._virtual_screen_rect:
            return
        try:
            new_mouse = Mouse(*new_rect)
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                "Failed to recreate uinput mouse devices for screen %s; keeping existing devices",
                new_rect,
                exc_info=True,
            )
            return
        old_mouse = self.mouse
        self.mouse = new_mouse
        self._mouse_adapter._mouse = new_mouse
        self._virtual_screen_rect = new_rect
        old_mouse.close()

    def socket_connection(self):
        """Handle socket connection events.

        This is how hints clients and the hintsd service communicate.
        """
        try:
            connection, _ = self.socket.accept()
            payload = loads(connection.recv(SOCKET_MESSAGE_SIZE))
            method = payload.get("method", "")
            args = payload.get("args", ())
            kwargs = payload.get("kwargs", {})
            connection.send(
                dumps(
                    {
                        "click": self.mouse.click,
                        "move": self.mouse.move,
                        "scroll": self.mouse.scroll,
                        "do_mouse_action": self.mouse.do_mouse_action,
                        "show_hints": self.show_hints,
                    }[method](*args, **kwargs)
                ).encode()
            )
        except BlockingIOError:
            pass
        except Exception:  # pylint: disable=broad-except
            # An error here would remove the GLib timeout, and the daemon would
            # stop listening.
            logger.warning("Failed to handle a message", exc_info=True)

        return GLib.SOURCE_CONTINUE

    def show_hints(self, mode: str = "hint", verbose: int = 0) -> dict[str, Any]:
        """Gather and display hints over the focused window.

        Runs inside the daemon's existing GTK main loop: the overlay is
        shown (not blocking) and key handling plus the resulting mouse
        action are driven by signal handlers / the completion callback.

        :param mode: Hint mode (currently only "hint").
        :param verbose: Client verbosity level (reserved; daemon logs to
            its own handler).
        :return: Status payload sent back to the triggering client.
        """
        if self._overlay_active:
            return {"status": "busy"}

        launch_time = time()

        try:
            # Reload config each trigger so user edits apply without
            # restarting the daemon.
            current_config = load_config()
            window_system = get_window_system(current_config["window_system"])()
            hints, window_extents = gather_hints(
                current_config, window_system, self._atspi_active_accessible
            )
        except Exception:  # pylint: disable=broad-except
            logger.debug("Failed to gather hints", exc_info=True)
            return {"status": "error"}

        if not (window_extents and hints):
            return {"status": "no_hints"}

        x, y, width, height = window_extents
        is_wayland = window_system.window_system_type == WindowSystemType.WAYLAND
        self._overlay_active = True
        self._mouse_action = {}
        self._window_system = window_system
        self._window_extents = window_extents
        self._config = current_config

        window_x = x + current_config["overlay_x_offset"]
        window_y = y + current_config["overlay_y_offset"]

        try:
            if self._overlay_window is None:
                self._overlay_window = create_gtk_window(
                    window_system,
                    OverlayWindow,
                    x,
                    y,
                    width,
                    height,
                    gkt_window_args=(current_config, hints, self._mouse_action),
                    gtk_window_kwargs={
                        "is_wayland": is_wayland,
                        "launch_time": launch_time,
                        "on_complete": self._on_hints_complete,
                    },
                    overlay_x_offset=current_config["overlay_x_offset"],
                    overlay_y_offset=current_config["overlay_y_offset"],
                )
            else:
                self._overlay_window.reset(
                    window_x,
                    window_y,
                    width,
                    height,
                    current_config,
                    hints,
                    self._mouse_action,
                    launch_time=launch_time,
                )
                self._reposition_overlay(window_system, window_x, window_y, is_wayland)
                self._overlay_window.show_all()
        except Exception:  # pylint: disable=broad-except
            # Never leave the guard stuck on if the overlay fails to build or
            # show, otherwise no further hints could be triggered.
            self._overlay_active = False
            self._overlay_window = None
            logger.debug("Failed to display hint overlay", exc_info=True)
            return {"status": "error"}

        return {"status": "ok"}

    def _reposition_overlay(
        self, window_system, window_x: int, window_y: int, is_wayland: bool
    ):
        """Update platform-specific positioning when reusing the overlay window.

        On X11, OverlayWindow.reset() already called move() so nothing to do.
        On Wayland, the layer-shell surface is recreated on each show, so we
        re-apply monitor and margins before show_all(). For GNOME the DBus
        position call updates the extension's placement.

        :param window_system: The window system for the current trigger.
        :param window_x: Absolute X position (including overlay offset).
        :param window_y: Absolute Y position (including overlay offset).
        :param is_wayland: Whether the session is Wayland.
        """
        window = self._overlay_window
        if window_system.window_system_name == "gnome":
            from hints.gnome_overlay import init_overlay_window

            init_overlay_window(window, window_system, window_x, window_y)
        elif is_wayland:
            require_version("GtkLayerShell", "0.1")
            from gi.repository import GtkLayerShell

            expected_monitor = Gdk.Display.get_monitor_at_point(
                Gdk.Display.get_default(), window_x, window_y
            )
            expected_monitor_geometry = expected_monitor.get_geometry()
            GtkLayerShell.set_monitor(window, expected_monitor)
            GtkLayerShell.set_margin(
                window,
                GtkLayerShell.Edge.LEFT,
                window_x - expected_monitor_geometry.x,
            )
            GtkLayerShell.set_margin(
                window,
                GtkLayerShell.Edge.TOP,
                window_y - expected_monitor_geometry.y,
            )
            GtkLayerShell.set_exclusive_zone(
                window, 0 if window_system.overlay_next_to_bars else -1
            )
            # Resizing alone doesn't make layer-shell windows larger again.
            window.set_size_request(window.width, window.height)

    def _on_hints_complete(self):
        """Hide the overlay and schedule the selected mouse action.

        Called from the overlay's _finish() method. The mouse action is NOT
        performed here: doing so synchronously fires the click while the
        overlay surface is still mapped over the target window (on Wayland
        the click then lands on the layer-shell surface, not the app). It is
        instead deferred so it runs after the surface is torn down, mirroring
        the standalone path where the click happens once the overlay is gone.
        """
        mouse_action = self._mouse_action
        window_system = self._window_system
        # Keep self._overlay_window alive for reuse on the next trigger.

        # On X11 the overlay grabbed the keyboard via the seat; release it
        # defensively in case the overlay exited without selecting a hint. On
        # Wayland the grab is owned by GtkLayerShell (KeyboardMode.EXCLUSIVE) and
        # is released when the surface is destroyed, so no explicit ungrab.
        if (
            window_system is not None
            and window_system.window_system_type != WindowSystemType.WAYLAND
        ):
            Gdk.Display.get_default().get_default_seat().ungrab()

        if not mouse_action:
            self._overlay_active = False
            return

        # Defer until the overlay surface has been torn down. The interval
        # matches the socket poll cadence the standalone path effectively waits
        # on. The overlay guard stays set until the action completes so a new
        # trigger can't race an in-flight action.
        GLib.timeout_add(
            SERVICE_LOOP_MS_INTERVAL,
            self._perform_mouse_action,
            mouse_action,
            window_system,
        )

    def _perform_mouse_action(self, mouse_action: dict[str, Any], window_system):
        """Perform a deferred hint mouse action in-process.

        :param mouse_action: The action payload populated by the overlay.
        :param window_system: The window system the overlay ran against.
        :return: GLib.SOURCE_REMOVE so the timeout fires only once.
        """
        try:
            logger.debug("performing '%s'", mouse_action)

            # Wait until the overlay is really gone. On a busy computer that can
            # take longer than the interval, and the click would land on it.
            Gdk.Display.get_default().sync()

            x = mouse_action["x"]
            y = mouse_action["y"]

            match mouse_action["action"]:
                case "click":
                    self.mouse.click(
                        x,
                        y,
                        mouse_action["button"].value,
                        [MouseButtonState.DOWN.value, MouseButtonState.UP.value],
                        repeat=mouse_action["repeat"],
                    )
                case "hover":
                    self.mouse.click(x, y, MouseButton.LEFT.value, [])
                case "grab":
                    # Grab keeps the session alive via the interceptor window;
                    # the guard is released in _on_interceptor_complete.
                    self._start_grab(mouse_action, window_system)
                    return GLib.SOURCE_REMOVE
                case _:
                    logger.debug(
                        "Action '%s' is not yet supported in daemon mode",
                        mouse_action["action"],
                    )
        except Exception:  # pylint: disable=broad-except
            logger.debug("Failed to perform mouse action", exc_info=True)

        self._overlay_active = False
        return GLib.SOURCE_REMOVE

    def _start_grab(self, mouse_action: dict[str, Any], window_system):
        """Begin a drag: press-and-hold, then move the cursor with h/j/k/l.

        The keys are read from the keyboards if the overlay found out that this is
        possible. Otherwise a tiny keyboard-grabbing window receives them. Mouse
        actions run in-process via the adapter (see :class:`_DaemonMouse`) to
        avoid the daemon deadlocking on its own socket. The overlay guard stays
        set until the drag ends (:meth:`_on_interceptor_complete`).
        """

        def press():
            self.mouse.click(
                mouse_action["x"],
                mouse_action["y"],
                MouseButton.LEFT.value,
                [MouseButtonState.DOWN.value],
            )

        if mouse_action.get("read_keyboards"):
            self._keyboard_drag = KeyboardDrag(
                self._config,
                mouse_action["layout"],
                press=press,
                on_complete=self._on_interceptor_complete,
                on_unavailable=lambda: self._open_interceptor(press, window_system),
                mouse=self._mouse_adapter,
            )
        else:
            self._open_interceptor(press, window_system)

    def _open_interceptor(self, press: Callable[[], None], window_system):
        """Drag with the keys from a window that takes the keyboard.

        :param press: Presses the mouse button where the drag starts.
        :param window_system: The window system the overlay ran against.
        """
        press_later = needs_keyboard_before_press(window_system)
        if not press_later:
            press()

        origin_x, origin_y, _w, _h = self._window_extents
        is_wayland = (
            window_system is not None
            and window_system.window_system_type == WindowSystemType.WAYLAND
        )

        self._interceptor_window = create_gtk_window(
            window_system,
            InterceptorWindow,
            origin_x,
            origin_y,
            1,
            1,
            gkt_window_args=({"action": "grab"}, self._config),
            gtk_window_kwargs={
                "is_wayland": is_wayland,
                "mouse": self._mouse_adapter,
                "on_complete": self._on_interceptor_complete,
                "on_keyboard": press if press_later else None,
            },
        )

    def _on_interceptor_complete(self):
        """Release grab state once the drag is done."""
        self._interceptor_window = None
        self._keyboard_drag = None
        self._overlay_active = False

    def run(self):
        """Run the hints daemon."""
        Gtk.main()


def main():
    """hintsd entry point."""
    # Quiet by default; set HINTS_DEBUG=1 to surface hint timing and debug
    # logs in the journal for troubleshooting.
    logging.basicConfig(
        level=logging.DEBUG if getenv("HINTS_DEBUG") else logging.WARNING,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    HintsService().run()


if __name__ == "__main__":
    main()
