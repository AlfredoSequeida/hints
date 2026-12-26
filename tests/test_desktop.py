"""Tests that use hints like a person does, on a virtual screen.

They need the programs below and at-spi, and are skipped without the programs. Set
HINTS_REQUIRE_DESKTOP_TESTS to fail instead, so CI never skips them by accident.
"""

import json
import os
import sys
from pathlib import Path
from shutil import which
from subprocess import DEVNULL, PIPE, Popen, run
from time import monotonic, sleep

import pytest

PROGRAMS = ("Xvfb", "i3", "xdotool", "dbus-daemon")
MISSING = [program for program in PROGRAMS if not which(program)]
SCRIPTS = Path(__file__).parent / "desktop"
TIMEOUT = 15

pytestmark = pytest.mark.skipif(
    bool(MISSING) and not os.getenv("HINTS_REQUIRE_DESKTOP_TESTS"),
    reason=f"needs {', '.join(MISSING)}",
)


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

    def __init__(self, folder):
        self.folder = folder
        self.processes = []
        home, runtime = folder / "home", folder / "run"
        self.config_file = home / ".config/hints/config.json"
        self.config_file.parent.mkdir(parents=True)
        runtime.mkdir(mode=0o700)
        self.env = {
            **os.environ,
            "HOME": str(home),
            "XDG_RUNTIME_DIR": str(runtime),
            "XDG_SESSION_TYPE": "x11",
            "GDK_BACKEND": "x11",
            "HINTS_DEBUG": "1",
            "PYTHONPATH": os.pathsep.join(filter(None, sys.path)),
        }
        self.env.pop("DBUS_SESSION_BUS_ADDRESS", None)

    def start(self):
        screen = ["-screen", "0", "1280x800x24", "-nolisten", "tcp"]
        display = self.start_program("Xvfb", "-displayfd", "1", *screen)
        self.env["DISPLAY"] = f":{display}"
        self.env["DBUS_SESSION_BUS_ADDRESS"] = self.start_program(
            "dbus-daemon", "--session", "--nofork", "--print-address"
        )
        i3_config = self.folder / "i3.conf"
        i3_config.write_text("font pango:monospace 8\n")
        i3 = Popen(["i3", "-c", i3_config], env=self.env, stdout=DEVNULL, stderr=PIPE)
        self.processes.append(i3)

        self.app = Process("app.py", self.env, self.folder)
        self.processes.append(self.app.process)
        self.buttons = self.app.wait_for_event("ready")["buttons"]

        self.daemon = Process("daemon.py", self.env, self.folder)
        self.processes.append(self.daemon.process)
        socket = self.folder / "run/hints.socket"
        wait_for(socket.exists, "hintsd did not start")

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

    def configure(self, **config):
        self.config_file.write_text(json.dumps(config))

    def xdotool(self, *arguments):
        run(["xdotool", *arguments], env=self.env, check=True)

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

        hints = {}
        for name, (x, y, width, height) in self.buttons.items():
            for hint, (hint_x, hint_y) in event["hints"].items():
                if x < hint_x < x + width and y < hint_y < y + height:
                    hints[name] = hint
        assert hints.keys() == self.buttons.keys(), event
        return hints

    def type(self, hint):
        for character in hint:
            self.xdotool("key", character)


@pytest.fixture(scope="module")
def running_desktop(tmp_path_factory):
    desktop = Desktop(tmp_path_factory.mktemp("desktop"))
    try:
        desktop.start()
        yield desktop
    finally:
        desktop.stop()


@pytest.fixture(params=["atspi", "opencv"])
def backend(request):
    return request.param


@pytest.fixture
def desktop(running_desktop):
    running_desktop.configure(backends={"enable": ["atspi"]})
    return running_desktop


def test_picking_a_hint_clicks_its_button(desktop, backend):
    desktop.configure(backends={"enable": [backend]})

    for name in desktop.buttons:
        clicks = len(desktop.app.events("press"))
        desktop.type(desktop.open_hints()[name])

        press = desktop.app.wait_for_event("press", after=clicks)
        assert (press["name"], press["button"]) == (name, 1)


def test_an_uppercase_hint_right_clicks(desktop):
    clicks = len(desktop.app.events("press"))
    desktop.type(desktop.open_hints()["Bravo"].upper())

    press = desktop.app.wait_for_event("press", after=clicks)
    assert (press["name"], press["button"]) == ("Bravo", 3)


def test_escape_gives_the_keyboard_back(desktop):
    clicks = len(desktop.app.events("press"))
    keys = len(desktop.app.events("key"))

    desktop.open_hints()
    desktop.xdotool("key", "Escape")
    sleep(0.2)
    desktop.xdotool("key", "b")

    assert desktop.app.wait_for_event("key", after=keys)["name"] == "b"
    assert len(desktop.app.events("press")) == clicks


def test_dragging_until_escape(desktop):
    presses = len(desktop.app.events("press"))
    releases = len(desktop.app.events("release"))
    drags = len(desktop.app.events("drag"))

    hint = desktop.open_hints()["Alpha"]
    desktop.xdotool("keydown", "alt", "key", hint, "keyup", "alt")
    assert desktop.app.wait_for_event("press", after=presses)["name"] == "Alpha"
    sleep(0.3)
    desktop.xdotool("keydown", "l", "sleep", "0.5", "keyup", "l")
    assert len(desktop.app.events("release")) == releases
    desktop.xdotool("key", "Escape")

    desktop.app.wait_for_event("release", after=releases)
    positions = [event["x"] for event in desktop.app.events("drag")[drags:]]
    assert positions[-1] - positions[0] > 50


def test_scrolling_stops_with_the_key(desktop):
    # Move the mouse over the app
    x, y, width, height = desktop.buttons["Alpha"]
    desktop.xdotool("mousemove", str(x + width // 2), str(y + height // 2))
    scrolls = len(desktop.app.events("scroll"))

    hints = desktop.hints("-m", "scroll")
    sleep(1)
    desktop.xdotool("keydown", "j", "sleep", "0.5", "keyup", "j")
    sleep(0.2)
    events = desktop.app.events("scroll")[scrolls:]
    assert len(events) > 20
    assert {event["direction"] for event in events} == {"down"}

    sleep(0.3)
    assert len(desktop.app.events("scroll")) == scrolls + len(events)

    desktop.xdotool("key", "Escape")
    assert hints.wait(TIMEOUT) == 0
