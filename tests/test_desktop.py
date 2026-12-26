"""Tests that use hints like a person does, on virtual screens.

They run on X11 (i3 and GNOME) and on Wayland (Sway and GNOME), with a normal and a
maximized window. A desktop is skipped if the programs it needs are missing. Set HINTS_REQUIRE_DESKTOP_TESTS to fail instead, so CI never
skips one by accident.
"""

import json
import os
import sys
from pathlib import Path
from shutil import which
from subprocess import DEVNULL, PIPE, Popen, run
from time import monotonic, sleep

import pytest
from PIL import Image, ImageGrab

sys.path.append(str(Path(__file__).parent / "desktop"))
from gnome import RemoteControl

SCRIPTS = Path(__file__).parent / "desktop"
EXTENSION = (
    Path(__file__).parents[1] / "hints/extensions/gnome/hints@realh.co.uk"
).resolve()
TIMEOUT = 15


def wait_for(condition, message, timeout=TIMEOUT):
    end = monotonic() + timeout
    while monotonic() < end:
        if result := condition():
            return result
        sleep(0.02)
    raise TimeoutError(message)


class Process:
    """Program that reports events as lines of JSON."""

    def __init__(self, script, env, folder):
        self.output = folder / f"{script}.out"
        self.errors = folder / f"{script}.err"
        with open(self.output, "w") as output, open(self.errors, "w") as errors:
            self.process = Popen(
                [sys.executable, SCRIPTS / script],
                env=env,
                stdout=output,
                stderr=errors,
            )

    def events(self, name=None):
        lines = self.output.read_text().split("\n")[:-1]
        events = [json.loads(line) for line in lines]
        return [event for event in events if name in (None, event["event"])]

    def wait_for_event(self, name, after=0, timeout=TIMEOUT):
        """Wait for more than a number of events, and return the next one."""
        return wait_for(
            lambda: self.events(name)[after : after + 1],
            f"No '{name}' from {self.output.name}: {self.errors.read_text()[-2000:]}",
            timeout,
        )[0]


class Desktop:
    """Virtual screen with a window manager, the test app and hintsd."""

    programs: tuple[str, ...] = ()
    session: dict[str, str] = {}
    window_system = ""
    scale = 1.0
    # Whether the window fills the screen when it opens
    maximized = False

    def __init__(self, folder):
        self.folder = folder
        self.processes = []
        home, self.runtime = folder / "home", folder / "run"
        self.config_file = home / ".config/hints/config.json"
        self.config_file.parent.mkdir(parents=True)
        self.runtime.mkdir(mode=0o700)
        self.env = {
            **os.environ,
            **self.session,
            "HOME": str(home),
            "XDG_RUNTIME_DIR": str(self.runtime),
            "HINTS_DEBUG": "1",
            "PYTHONPATH": os.pathsep.join(filter(None, sys.path)),
        }
        for variable in ("DBUS_SESSION_BUS_ADDRESS", "SWAYSOCK", "I3SOCK"):
            self.env.pop(variable, None)

    @staticmethod
    def is_supported():
        """Whether the installed programs can run this desktop."""
        return True

    def start_screen(self):
        """Start the virtual screen and the window manager."""
        raise NotImplementedError()

    def window_position(self):
        """Position to add to the positions that the app reports."""
        return 0, 0

    def maximize(self, maximized):
        """Make the window fill the screen, or give it its normal size."""
        raise NotImplementedError()

    def screenshot(self):
        raise NotImplementedError()

    def press(self, key):
        """Press and release a key."""
        raise NotImplementedError()

    def press_with_alt(self, key):
        raise NotImplementedError()

    def hold(self, key, seconds):
        raise NotImplementedError()

    def move_mouse(self, x, y):
        raise NotImplementedError()

    def start(self):
        self.start_dbus()
        self.start_screen()

        self.app = Process("app.py", self.env, self.folder)
        self.processes.append(self.app.process)
        self.app.wait_for_event("ready")

        self.configure()
        self.daemon = Process("daemon.py", self.env, self.folder)
        self.processes.append(self.daemon.process)
        socket = self.runtime / "hints.socket"
        wait_for(socket.exists, "hintsd did not start")

    def start_dbus(self):
        self.env["DBUS_SESSION_BUS_ADDRESS"] = self.start_program(
            "dbus-daemon", "--session", "--nofork", "--print-address"
        )

    def start_program(self, *command):
        """Start a program and return the first line it prints."""
        process = Popen(command, env=self.env, stdout=PIPE, stderr=DEVNULL, text=True)
        self.processes.append(process)
        return process.stdout.readline().strip()

    def stop(self):
        for process in reversed(self.processes):
            process.terminate()
            try:
                process.wait(5)
            except Exception:  # pylint: disable=broad-except
                process.kill()

    def configure(self, backend="atspi"):
        config = {
            "backends": {"enable": [backend]},
            "window_system": self.window_system,
        }
        self.config_file.write_text(json.dumps(config))

    def set_maximized(self, maximized):
        if maximized == self.maximized:
            return
        reports = len(self.app.events("ready"))
        self.maximize(maximized)
        self.app.wait_for_event("ready", after=reports)
        self.maximized = maximized
        # The window can be moved and resized separately.
        sleep(0.3)

    def run(self, *command):
        return run(command, env=self.env, check=True, capture_output=True, text=True)

    def hints(self, *arguments):
        """Start the hints command."""
        process = Popen(
            [sys.executable, "-m", "hints.cli", *arguments],
            env=self.env,
            stdout=DEVNULL,
            stderr=DEVNULL,
        )
        self.processes.append(process)
        return process

    @property
    def buttons(self):
        """The buttons of the app as (x, y, width, height) on the screen."""
        window_x, window_y = self.window_position()
        return {
            name: (window_x + x, window_y + y, width, height)
            for name, (x, y, width, height) in self.app.events("ready")[-1][
                "buttons"
            ].items()
        }

    def open_hints(self):
        """Open hints and return the hint for each button."""
        shown = len(self.daemon.events("hints"))
        # The app needs a moment to be accessible, so hints may find nothing yet.
        for _ in range(5):
            self.hints().wait(TIMEOUT)
            try:
                event = self.daemon.wait_for_event("hints", after=shown, timeout=2)
                break
            except TimeoutError:
                continue
        else:
            raise TimeoutError(f"No hints: {self.daemon.errors.read_text()[-2000:]}")

        return event["hints"]

    def hint_for(self, name):
        """Open hints and return the one that is drawn on a button."""
        hints = self.open_hints()
        x, y, width, height = self.buttons[name]
        found = [
            hint
            for hint, (hint_x, hint_y) in hints.items()
            if x < hint_x < x + width and y < hint_y < y + height
        ]
        assert found, f"No hint on {self.buttons[name]}: {hints}"
        return found[0]

    def pick(self, name, uppercase=False):
        """Pick the hint on a button and return the press of a mouse button."""
        presses = len(self.app.events("press"))
        releases = len(self.app.events("release"))
        for character in self.hint_for(name):
            self.press(character.upper() if uppercase else character)
        press = self.app.wait_for_event("press", after=presses)
        # Changing the window before the release would lose it.
        self.app.wait_for_event("release", after=releases)
        return press["name"], press["button"]

    def shows_hint_on(self, name):
        """Check on a screenshot if a hint is drawn in the middle of a button."""
        x, y, width, height = self.buttons[name]
        middle = [(x + width / 2) * self.scale, (y + height / 2) * self.scale]
        box = [round(position + side) for side in (-12, 12) for position in middle]
        colors = self.screenshot().convert("RGB").crop(box).get_flattened_data()
        # Hints are the only thing that is yellow.
        yellow = [c for c in colors if min(c[:2]) > 150 and c[2] < 0.75 * min(c[:2])]
        return len(yellow) > len(colors) / 4


class X11(Desktop):
    """Virtual X11 screen."""

    session = {"XDG_SESSION_TYPE": "x11", "GDK_BACKEND": "x11"}
    window_system = "x11"

    def start_window_manager(self):
        raise NotImplementedError()

    def start_dbus(self):
        # Programs started by D-Bus need the screen, so that has to exist first.
        pass

    def start_screen(self):
        screen = ["-screen", "0", "1280x800x24", "-nolisten", "tcp"]
        display = self.start_program("Xvfb", "-displayfd", "1", *screen)
        self.env["DISPLAY"] = f":{display}"
        super().start_dbus()
        self.start_window_manager()

    def screenshot(self):
        return ImageGrab.grab(xdisplay=self.env["DISPLAY"])

    def press(self, key):
        self.run("xdotool", "key", key)

    def press_with_alt(self, key):
        self.run("xdotool", "keydown", "alt", "key", key, "keyup", "alt")

    def hold(self, key, seconds):
        self.run("xdotool", "keydown", key, "sleep", str(seconds), "keyup", key)

    def move_mouse(self, x, y):
        self.run("xdotool", "mousemove", str(x), str(y))


class I3(X11):
    """i3, where a tiled window fills the screen and a floating one doesn't."""

    programs = ("Xvfb", "i3", "i3-msg", "xdotool", "dbus-daemon")
    maximized = True

    def start_window_manager(self):
        config = self.folder / "i3.conf"
        config.write_text("font pango:monospace 8\n")
        self.processes.append(
            Popen(["i3", "-c", config], env=self.env, stdout=DEVNULL, stderr=DEVNULL)
        )

    def maximize(self, maximized):
        floating = "disable" if maximized else "enable"
        self.run("i3-msg", f'[title="hints-test-app"] floating {floating}')


class Sway(Desktop):
    """Sway on a virtual Wayland screen, with a bar at the top."""

    programs = ("sway", "swaymsg", "swaybar", "wtype", "grim", "jq", "dbus-daemon")
    session = {
        "XDG_SESSION_TYPE": "wayland",
        "XDG_CURRENT_DESKTOP": "sway",
        "GDK_BACKEND": "wayland",
        "WLR_BACKENDS": "headless",
        "WLR_LIBINPUT_NO_DEVICES": "1",
        "WLR_RENDERER": "pixman",
    }
    window_system = "sway"
    maximized = True

    def start_screen(self):
        config = self.folder / "sway.conf"
        config.write_text(
            "xwayland disable\n"
            "default_border none\n"
            f"output HEADLESS-1 resolution 1920x1200 scale {self.scale}\n"
            "bar {\n  position top\n  status_command echo test\n}\n"
        )
        self.processes.append(
            Popen(["sway", "-c", config], env=self.env, stdout=DEVNULL, stderr=DEVNULL)
        )

        def find(pattern):
            return wait_for(
                lambda: [p for p in self.runtime.glob(pattern) if p.is_socket()],
                "Sway did not start",
            )[0]

        self.env["SWAYSOCK"] = str(find("sway-ipc.*.sock"))
        self.env["WAYLAND_DISPLAY"] = find("wayland-*").name
        # Windows only get the focus while there is a keyboard, so keep one
        # connected. It doesn't type anything.
        self.processes.append(Popen(["wtype", "-s", "3600000"], env=self.env))

    def window_position(self):
        def find_app(node):
            if node.get("name") == "hints-test-app":
                return node["rect"]["x"], node["rect"]["y"]
            for child in node["nodes"] + node["floating_nodes"]:
                if position := find_app(child):
                    return position
            return None

        return find_app(json.loads(self.run("swaymsg", "-t", "get_tree").stdout))

    def maximize(self, maximized):
        floating = "disable" if maximized else "enable"
        self.run("swaymsg", f'[title="hints-test-app"] floating {floating}')

    def screenshot(self):
        file = self.folder / "screenshot.png"
        self.run("grim", str(file))
        return Image.open(file)

    def press(self, key):
        # As a key name, "S" would be typed as "s".
        self.run("wtype", *([key] if len(key) == 1 else ["-k", key]))

    def press_with_alt(self, key):
        self.run("wtype", "-M", "alt", "-k", key, "-m", "alt")

    def hold(self, key, seconds):
        self.run("wtype", "-P", key, "-s", str(round(seconds * 1000)), "-p", key)

    def move_mouse(self, x, y):
        self.run("swaymsg", f"seat - cursor set {x} {y}")


class ScaledSway(Sway):
    """Sway on a scaled screen, where screenshots are larger than windows."""

    scale = 1.5


class Gnome(Desktop):
    """What GNOME needs on both X11 and Wayland."""

    def start_gnome(self, *arguments):
        extensions = self.folder / "home/.local/share/gnome-shell/extensions"
        extensions.mkdir(parents=True)
        (extensions / EXTENSION.name).symlink_to(EXTENSION)
        for setting in (
            ("org.gnome.shell", "enabled-extensions", f"['{EXTENSION.name}']"),
            ("org.gnome.shell", "welcome-dialog-last-shown-version", "999"),
            ("org.gnome.desktop.interface", "enable-hot-corners", "false"),
            ("org.gnome.desktop.interface", "enable-animations", "false"),
        ):
            self.run("gsettings", "set", *setting)

        log = self.folder / "gnome-shell.err"
        with open(log, "w") as errors:
            # Without the unsafe mode, GNOME doesn't let the tests control windows.
            command = ["gnome-shell", "--unsafe-mode", *arguments]
            self.processes.append(
                Popen(command, env=self.env, stdout=DEVNULL, stderr=errors)
            )
        # GNOME opens the overview when it has started, and that gets all the keys.
        close_overview = "Main.overview.hide(); !Main.overview.visible"
        try:
            wait_for(
                lambda: self.javascript("!Main.layoutManager._startingUp")
                and self.javascript(close_overview),
                "GNOME did not start",
                timeout=60,
            )
        except TimeoutError as error:
            raise TimeoutError(f"{error}: {log.read_text()[-2000:]}") from None

    def javascript(self, code):
        """Run code in GNOME Shell and return its result, or None if it failed."""
        shell = ["org.gnome.Shell", "/org/gnome/Shell", "org.gnome.Shell.Eval"]
        result = run(
            ["gdbus", "call", "--session", "-d", shell[0], "-o", shell[1]]
            + ["-m", shell[2], code],
            env=self.env,
            capture_output=True,
            text=True,
        )
        if not result.stdout.startswith("(true, '"):
            return None
        return json.loads(result.stdout.strip()[len("(true, '") : -len("')")] or "null")

    def with_window(self, code):
        return self.javascript(
            "const w = global.get_window_actors().map(a => a.meta_window)"
            f".find(w => w.title === 'hints-test-app'); {code}"
        )

    def maximize(self, maximized):
        both = "imports.gi.Meta.MaximizeFlags.BOTH"
        self.with_window(f"w.{'' if maximized else 'un'}maximize({both}); true")


class GnomeWayland(Gnome):
    """GNOME on a virtual Wayland screen."""

    programs = ("gnome-shell", "gsettings", "gdbus", "dbus-daemon")
    session = {
        "XDG_SESSION_TYPE": "wayland",
        "XDG_CURRENT_DESKTOP": "GNOME",
        "GDK_BACKEND": "wayland",
        "GSETTINGS_BACKEND": "keyfile",
    }
    window_system = "gnome-shell"

    def start_screen(self):
        self.env.pop("DISPLAY", None)
        self.env["WAYLAND_DISPLAY"] = "wayland-hints"
        self.start_gnome(
            *("--headless", "--wayland", "--no-x11"),
            *("--wayland-display", "wayland-hints", "--virtual-monitor", "1280x800"),
        )
        self.input = RemoteControl(self.env["DBUS_SESSION_BUS_ADDRESS"])
        # GNOME adds the keyboard and the mouse when they are first used. The app needs
        # both from the start: its window only becomes active with a keyboard, and it
        # would miss the first press of a new mouse.
        self.press("Shift_L")
        self.move_mouse(0, 0)

    def window_position(self):
        return self.with_window("const r = w.get_buffer_rect(); [r.x, r.y]")

    def screenshot(self):
        file = self.folder / "screenshot.png"
        self.run(
            *("gdbus", "call", "--session", "-d", "org.gnome.Shell.Screenshot"),
            *("-o", "/org/gnome/Shell/Screenshot"),
            *("-m", "org.gnome.Shell.Screenshot.Screenshot"),
            *("false", "false", str(file)),
        )
        return Image.open(file)

    def press(self, key):
        self.hold(key, 0.02)

    def press_with_alt(self, key):
        self.input.key("Alt_L", True)
        self.press(key)
        self.input.key("Alt_L", False)

    def hold(self, key, seconds):
        self.input.key(key, True)
        sleep(seconds)
        self.input.key(key, False)

    def move_mouse(self, x, y):
        self.input.move_to(x, y)


class GnomeX11(Gnome, X11):
    """GNOME on a virtual X11 screen."""

    programs = ("Xvfb", "xdotool", *GnomeWayland.programs)
    session = {
        **X11.session,
        "XDG_CURRENT_DESKTOP": "GNOME",
        "GSETTINGS_BACKEND": "keyfile",
    }

    @staticmethod
    def is_supported():
        # Newer versions of GNOME only support Wayland.
        command = ["gnome-shell", "--help"]
        return "--x11" in run(command, capture_output=True, text=True).stdout

    def start_window_manager(self):
        self.start_gnome("--x11")


@pytest.fixture(scope="module", params=[I3, Sway, ScaledSway, GnomeX11, GnomeWayland])
def running_desktop(request, tmp_path_factory):
    missing = [program for program in request.param.programs if not which(program)]
    if missing and not os.getenv("HINTS_REQUIRE_DESKTOP_TESTS"):
        pytest.skip(f"needs {', '.join(missing)}")

    if not missing and not request.param.is_supported():
        pytest.skip("not supported by the installed version")

    desktop = request.param(tmp_path_factory.mktemp("desktop"))
    try:
        desktop.start()
        yield desktop
    finally:
        desktop.stop()


@pytest.fixture(params=["normal", "maximized"])
def desktop(running_desktop, request):
    running_desktop.configure()
    running_desktop.set_maximized(request.param == "maximized")
    return running_desktop


def test_hints_are_drawn_on_their_buttons(running_desktop):
    desktop = running_desktop
    desktop.configure()
    # hintsd uses the same overlay every time, so a maximized window can affect the
    # hints of the next one.
    for maximized in (False, True, False):
        desktop.set_maximized(maximized)
        desktop.open_hints()
        for name in desktop.buttons:
            wait_for(
                lambda name=name: desktop.shows_hint_on(name),
                f"No hint is drawn on {name} (maximized: {maximized})",
                timeout=5,
            )
        desktop.press("Escape")
        wait_for(lambda: not desktop.shows_hint_on("Alpha"), "The hints stay open")


@pytest.mark.parametrize("backend", ["atspi", "opencv"])
def test_picking_a_hint_clicks_its_button(desktop, backend):
    desktop.configure(backend)

    for name in desktop.buttons:
        assert desktop.pick(name) == (name, 1)


def test_an_uppercase_hint_right_clicks(desktop):
    assert desktop.pick("Bravo", uppercase=True) == ("Bravo", 3)


def test_escape_gives_the_keyboard_back(desktop):
    clicks = len(desktop.app.events("press"))
    keys = len(desktop.app.events("key"))

    desktop.open_hints()
    desktop.press("Escape")
    sleep(0.2)
    desktop.press("b")

    assert desktop.app.wait_for_event("key", after=keys)["name"] == "b"
    assert len(desktop.app.events("press")) == clicks


def wait_for_movement(desktop, event, key):
    """Press a key until it moves something, because hints needs time to start.

    :return: The number of events this caused.
    """
    before = len(desktop.app.events(event))

    def press():
        desktop.press(key)
        sleep(0.3)
        return len(desktop.app.events(event)) - before

    return wait_for(press, f"'{key}' caused no '{event}'")


def test_dragging_until_escape(desktop):
    presses = len(desktop.app.events("press"))
    releases = len(desktop.app.events("release"))
    drags = len(desktop.app.events("drag"))

    desktop.press_with_alt(desktop.hint_for("Alpha"))
    assert desktop.app.wait_for_event("press", after=presses)["name"] == "Alpha"
    drags += wait_for_movement(desktop, "drag", "l")
    desktop.hold("l", seconds=1)
    assert len(desktop.app.events("release")) == releases
    desktop.press("Escape")

    desktop.app.wait_for_event("release", after=releases)
    positions = [event["x"] for event in desktop.app.events("drag")[drags:]]
    # Without repeating it would be a single movement of 10 pixels.
    assert positions[-1] - positions[0] > 30


def test_scrolling_stops_with_the_key(desktop):
    x, y, width, height = desktop.buttons["Alpha"]
    desktop.move_mouse(x + width // 2, y + height // 2)
    scrolls = len(desktop.app.events("scroll"))

    hints = desktop.hints("-m", "scroll")
    scrolls += wait_for_movement(desktop, "scroll", "j")
    desktop.hold("j", seconds=1)
    sleep(0.3)
    events = desktop.app.events("scroll")[scrolls:]
    assert all(event["steps"] > 0 for event in events)
    # Without repeating it would be a single movement of 5 steps.
    assert sum(event["steps"] for event in events) > 20

    sleep(0.3)
    assert len(desktop.app.events("scroll")) == scrolls + len(events)

    desktop.press("Escape")
    assert hints.wait(TIMEOUT) == 0
