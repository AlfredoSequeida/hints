"""Tests that use hints like a person does, on virtual screens.

They run on X11 (i3) and on Wayland (Sway). A desktop is skipped if the programs
it needs are missing. Set HINTS_REQUIRE_DESKTOP_TESTS to fail instead, so CI never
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

SCRIPTS = Path(__file__).parent / "desktop"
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

    def start_screen(self):
        """Start the virtual screen and the window manager."""
        raise NotImplementedError()

    def window_position(self):
        """Position to add to the positions that the app reports."""
        return 0, 0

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


class I3(Desktop):
    """i3 on a virtual X11 screen."""

    programs = ("Xvfb", "i3", "xdotool", "dbus-daemon")
    session = {"XDG_SESSION_TYPE": "x11", "GDK_BACKEND": "x11"}
    window_system = "x11"

    def start_dbus(self):
        # Programs started by D-Bus need the screen, so that has to exist first.
        pass

    def start_screen(self):
        screen = ["-screen", "0", "1280x800x24", "-nolisten", "tcp"]
        display = self.start_program("Xvfb", "-displayfd", "1", *screen)
        self.env["DISPLAY"] = f":{display}"
        super().start_dbus()
        config = self.folder / "i3.conf"
        config.write_text("font pango:monospace 8\n")
        self.processes.append(
            Popen(["i3", "-c", config], env=self.env, stdout=DEVNULL, stderr=DEVNULL)
        )

    def press(self, key):
        self.run("xdotool", "key", key)

    def press_with_alt(self, key):
        self.run("xdotool", "keydown", "alt", "key", key, "keyup", "alt")

    def hold(self, key, seconds):
        self.run("xdotool", "keydown", key, "sleep", str(seconds), "keyup", key)

    def move_mouse(self, x, y):
        self.run("xdotool", "mousemove", str(x), str(y))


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
    scale = 1.0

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
            for child in node["nodes"]:
                if position := find_app(child):
                    return position
            return None

        return find_app(json.loads(self.run("swaymsg", "-t", "get_tree").stdout))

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


@pytest.fixture(scope="module", params=[I3, Sway, ScaledSway])
def running_desktop(request, tmp_path_factory):
    missing = [program for program in request.param.programs if not which(program)]
    if missing and not os.getenv("HINTS_REQUIRE_DESKTOP_TESTS"):
        pytest.skip(f"needs {', '.join(missing)}")

    desktop = request.param(tmp_path_factory.mktemp("desktop"))
    try:
        desktop.start()
        yield desktop
    finally:
        desktop.stop()


@pytest.fixture
def desktop(running_desktop):
    running_desktop.configure()
    return running_desktop


@pytest.mark.parametrize("backend", ["atspi", "opencv"])
def test_picking_a_hint_clicks_its_button(desktop, backend):
    desktop.configure(backend)

    for name in desktop.buttons:
        clicks = len(desktop.app.events("press"))
        for character in desktop.hint_for(name):
            desktop.press(character)

        press = desktop.app.wait_for_event("press", after=clicks)
        assert (press["name"], press["button"]) == (name, 1)


def test_an_uppercase_hint_right_clicks(desktop):
    clicks = len(desktop.app.events("press"))
    desktop.press(desktop.hint_for("Bravo").upper())

    press = desktop.app.wait_for_event("press", after=clicks)
    assert (press["name"], press["button"]) == ("Bravo", 3)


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
