"""Tests that use hints like a person does, on virtual screens.

They run on X11 (i3 and GNOME) and on Wayland (Sway, niri, Hyprland, mango, KDE and
GNOME), with a normal and a maximized window. A desktop is skipped if the programs it
needs are missing. HINTS_REQUIRE_DESKTOPS has the desktops that fail instead, such as
"I3 Sway", so CI never skips one by accident.
"""

import json
import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path
from shutil import rmtree, which
from signal import SIGUSR1, SIGUSR2
from subprocess import DEVNULL, PIPE, CalledProcessError, Popen, run
from tempfile import mkdtemp
from time import monotonic, sleep

import pytest
from PIL import Image, ImageGrab

sys.path.append(str(Path(__file__).parent / "desktop"))
from gnome import RemoteControl
from kde import FakeInput
from keyboard import FakeKeyboardKeys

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
        self.script = script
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

    has_bar = False
    backends = ("atspi", "opencv")
    # Why dropping doesn't work if hints can't read the keyboards, if it doesn't
    cannot_drop = None
    app_env = {}

    def __init__(self, folder):
        self.folder = folder
        self.processes = []
        home = folder / "home"
        # Not in the folder, because the paths of sockets can't be long.
        self.runtime = Path(mkdtemp(prefix="hints-"))
        self.config_file = home / ".config/hints/config.json"
        self.config_file.parent.mkdir(parents=True)
        self.keyboard = FakeKeyboardKeys(self.runtime)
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

        if self.has_bar:
            bar = Process("bar.py", self.env, self.folder)
            self.processes.append(bar.process)
            bar.wait_for_event("bar")

        self.start_app()
        self.configure()
        # Overwrite memory as soon as it's freed. Using it afterwards then always
        # crashes hintsd, and not only sometimes.
        env = {**self.env, "MALLOC_PERTURB_": "165"}
        self.daemon = Process("daemon.py", env, self.folder)
        self.processes.append(self.daemon.process)
        socket = self.runtime / "hints.socket"
        wait_for(socket.exists, "hintsd did not start")

    def start_app(self, script="app.py", **app_env):
        """Start a test app.

        :param script: The app.
        :param app_env: Environment variables for the app.
        """
        env = {**self.env, **self.app_env, **app_env}
        self.app = Process(script, env, self.folder)
        self.processes.append(self.app.process)
        self.app.wait_for_event("ready")
        self.maximized = type(self).maximized

    def restart_app(self, script="app.py", **app_env):
        """Close the app and start one, while hintsd keeps running."""
        self.app.process.terminate()
        self.app.process.wait(TIMEOUT)
        self.processes.remove(self.app.process)
        sleep(0.3)
        self.start_app(script, **app_env)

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
        rmtree(self.runtime, ignore_errors=True)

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
        try:
            return run(
                command,
                env=self.env,
                check=True,
                capture_output=True,
                text=True,
                timeout=60,
            )
        except CalledProcessError as error:
            raise RuntimeError(f"{command[0]} failed: {error.stderr}") from error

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
    cannot_drop = "apps like Firefox need the keyboard to drag something"
    # Get input the older way, like Firefox. Only then GTK takes the keyboard for drags.
    app_env = {"GDK_CORE_DEVICE_EVENTS": "1"}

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
        # Some versions of Xvfb tell i3 that the screen is taller than it is.
        config.write_text("font pango:monospace 8\nfake-outputs 1280x800+0+0\n")
        self.processes.append(
            Popen(["i3", "-c", config], env=self.env, stdout=DEVNULL, stderr=DEVNULL)
        )

    def maximize(self, maximized):
        floating = "disable" if maximized else "enable"
        self.run("i3-msg", f'[title="hints-test-app"] floating {floating}')


class WaylandTools(Desktop):
    """What compositors that support the wlroots protocols have in common."""

    # The compositors don't repeat keys: wtype sends all of them with a timestamp of 0, so
    # hints can't tell that the key that closed it is repeated when it opens again.
    has_bar = True
    cannot_drop = "drags are refused, because hints takes the keyboard after the click"

    def find_socket(self, pattern):
        return wait_for(
            lambda: [p for p in self.runtime.glob(pattern) if p.is_socket()],
            f"No {pattern}",
        )[0]

    def keep_keyboard(self):
        # Windows only get the focus while there is a keyboard, so keep one
        # connected. It doesn't type anything.
        self.processes.append(Popen(["wtype", "-s", "3600000"], env=self.env))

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
        code = (
            "from evdev import ecodes as e; from virtual_pointer import VirtualPointer;"
            "from evdev import AbsInfo as A; a = A(0, 0, 1280, 0, 0, 0);"
            "b = A(0, 0, 800, 0, 0, 0);"
            "p = VirtualPointer({e.EV_ABS: [(e.ABS_X, a), (e.ABS_Y, b)]});"
            f"p.write(e.EV_ABS, e.ABS_X, {round(x)});"
            f"p.write(e.EV_ABS, e.ABS_Y, {round(y)}); p.syn();"
            "import time; time.sleep(0.1)"
        )
        run([sys.executable, "-c", code], env=self.env, cwd=SCRIPTS, check=True)


class Sway(WaylandTools):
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
            "input * repeat_rate 0\n"
            "default_border pixel 20\ndefault_floating_border pixel 20\n"
            f"output HEADLESS-1 resolution 1920x1200 scale {self.scale}\n"
            "bar {\n  position top\n  status_command echo test\n}\n"
        )
        self.processes.append(
            Popen(["sway", "-c", config], env=self.env, stdout=DEVNULL, stderr=DEVNULL)
        )

        self.env["SWAYSOCK"] = str(self.find_socket("sway-ipc.*.sock"))
        self.env["WAYLAND_DISPLAY"] = self.find_socket("wayland-*").name
        self.keep_keyboard()

    def window_position(self):
        def find_app(node):
            if node.get("name") == "hints-test-app":
                # window_rect is inside of the border.
                return tuple(node["rect"][i] + node["window_rect"][i] for i in "xy")
            for child in node["nodes"] + node["floating_nodes"]:
                if position := find_app(child):
                    return position
            return None

        return find_app(json.loads(self.run("swaymsg", "-t", "get_tree").stdout))

    def maximize(self, maximized):
        floating = "disable" if maximized else "enable"
        self.run("swaymsg", f'[title="hints-test-app"] floating {floating}')

    def move_mouse(self, x, y):
        self.run("swaymsg", f"seat - cursor set {x} {y}")


class ScaledSway(Sway):
    """Sway on a scaled screen, where screenshots are larger than windows."""

    scale = 1.5


class Niri(WaylandTools):
    """niri in a window on a virtual X11 screen, so it doesn't need a graphics card."""

    programs = ("Xvfb", "niri", "wtype", "grim", "dbus-daemon")
    session = {
        "XDG_SESSION_TYPE": "wayland",
        "XDG_CURRENT_DESKTOP": "niri",
        "GDK_BACKEND": "wayland",
    }
    window_system = "niri"
    maximized = True

    # Up to version 26.04, niri doesn't tell where tiled windows are, so a bar would move
    # them away from where hints clicks.
    has_bar = False

    def start_screen(self):
        self.env.pop("WAYLAND_DISPLAY", None)
        config = self.folder / "niri.kdl"
        config.write_text(
            "hotkey-overlay { skip-at-startup; }\n"
            # Inside another desktop this is Alt, which hints uses to drag.
            'input { mod-key-nested "Super"; keyboard { repeat-rate 0; }; }\n'
            "layout {\n  gaps 0\n  default-column-width { proportion 1.0; }\n"
            "  focus-ring { off; }\n  border { off; }\n}\n"
        )
        display = self.start_program(
            *("Xvfb", "-displayfd", "1", "-screen", "0", "1280x800x24")
        )
        with open(self.folder / "niri.err", "w") as errors:
            self.processes.append(
                Popen(
                    ["niri", "-c", config],
                    env={**self.env, "DISPLAY": f":{display}"},
                    stdout=errors,
                    stderr=errors,
                )
            )
        self.env.pop("DISPLAY", None)
        self.env["NIRI_SOCKET"] = str(self.find_socket("niri.*.sock"))
        self.env["WAYLAND_DISPLAY"] = self.find_socket("wayland-*").name
        self.keep_keyboard()

    def window(self):
        windows = json.loads(self.run("niri", "msg", "-j", "windows").stdout)
        return next(w for w in windows if w["title"] == "hints-test-app")

    def window_position(self):
        layout = self.window()["layout"]
        # Tiled windows fill the area below the bar.
        tile = layout["tile_pos_in_workspace_view"] or (0, 40 if self.has_bar else 0)
        offset = layout["window_offset_in_tile"]
        return tile[0] + offset[0], tile[1] + offset[1]

    def maximize(self, maximized):
        layout = "tiling" if maximized else "floating"
        window = ("--id", str(self.window()["id"]))
        action = ("niri", "msg", "action")
        self.run(*action, f"move-window-to-{layout}", *window)
        if not maximized:
            # Floating windows keep the size they had.
            self.run(*action, "set-window-width", *window, "580")
            self.run(*action, "set-window-height", *window, "340")


class NiriWithBar(Niri):
    """niri with a bar at the top, only to test where hints are drawn."""

    has_bar = True


class FakeCard(Desktop):
    """Compositor that needs a graphics card, but accepts the one of the vkms module."""

    @staticmethod
    def find_card():
        for card in Path("/sys/class/drm").glob("card?"):
            if "vkms" in str(card.resolve()):
                return f"/dev/dri/{card.name}"
        return None

    @classmethod
    def is_supported(cls):
        # The README explains how to add the card and start seatd.
        return cls.find_card() and Path("/run/seatd.sock").exists()

    def start_screen(self):
        self.env["LIBSEAT_BACKEND"] = "seatd"
        self.env["AQ_DRM_DEVICES"] = self.env["WLR_DRM_DEVICES"] = self.find_card()


class Hyprland(FakeCard, WaylandTools):
    """Hyprland on a fake graphics card."""

    programs = ("Hyprland", "hyprctl", "seatd", "wtype", "grim", "dbus-daemon")
    session = {
        "XDG_SESSION_TYPE": "wayland",
        "XDG_CURRENT_DESKTOP": "Hyprland",
        "GDK_BACKEND": "wayland",
    }
    window_system = "hyprland"
    maximized = True
    cannot_drop = "Escape cancels drags"

    def start_screen(self):
        super().start_screen()
        self.env.pop("WAYLAND_DISPLAY", None)
        self.env.pop("DISPLAY", None)
        config = self.folder / "hyprland.lua"
        config.write_text(
            'hl.monitor({ output = "", mode = "1280x800", position = "0x0", scale = 1 })\n'
            "hl.config({ misc = { disable_hyprland_logo = true }, "
            "animations = { enabled = false }, input = { repeat_rate = 0 }, "
            "ecosystem = { no_update_news = true, no_donation_nag = true } })\n"
        )
        with open(self.folder / "hyprland.err", "w") as errors:
            self.processes.append(
                Popen(
                    ["Hyprland", "--i-am-really-stupid", "-c", config],
                    env=self.env,
                    stdout=errors,
                    stderr=errors,
                )
            )
        self.env["WAYLAND_DISPLAY"] = self.find_socket("wayland-*").name
        instance = self.find_socket("hypr/*/.socket.sock").parent.name
        self.env["HYPRLAND_INSTANCE_SIGNATURE"] = instance
        self.keep_keyboard()

    def window_position(self):
        clients = json.loads(self.run("hyprctl", "clients", "-j").stdout)
        return next(c["at"] for c in clients if c["title"] == "hints-test-app")

    def maximize(self, maximized):
        action = "off" if maximized else "on"
        self.run(
            "hyprctl", "dispatch", f'hl.dsp.window.float({{ action = "{action}" }})'
        )


class Mango(FakeCard, WaylandTools):
    """mango on a fake graphics card."""

    programs = ("mango", "mmsg", "seatd", "wtype", "grim", "dbus-daemon")
    session = {
        "XDG_SESSION_TYPE": "wayland",
        "XDG_CURRENT_DESKTOP": "mango",
        "GDK_BACKEND": "wayland",
        "WLR_BACKENDS": "drm",
        "WLR_LIBINPUT_NO_DEVICES": "1",
        "WLR_RENDERER_ALLOW_SOFTWARE": "1",
    }
    window_system = "mango"
    maximized = True

    def start_screen(self):
        super().start_screen()
        self.env.pop("WAYLAND_DISPLAY", None)
        self.env.pop("DISPLAY", None)
        config = self.folder / "mango.conf"
        # mango counts the border as part of the window, so hints would be off by it.
        config.write_text(
            "animations=0\nlayer_animations=0\nborder_px=0\nrepeat_rate=0\n"
        )
        with open(self.folder / "mango.err", "w") as errors:
            self.processes.append(
                Popen(
                    ["mango", "-c", config],
                    env=self.env,
                    stdout=errors,
                    stderr=errors,
                )
            )
        self.env["MANGO_INSTANCE_SIGNATURE"] = str(self.find_socket("mango*.sock"))
        self.env["WAYLAND_DISPLAY"] = self.find_socket("wayland-*").name
        self.keep_keyboard()

    def window_position(self):
        window = json.loads(self.run("mmsg", "get", "focusing-client").stdout)
        return window["x"], window["y"]

    def maximize(self, maximized):
        self.run("mmsg", "dispatch", "togglefloating")


class RemoteInput(Desktop):
    """Keyboard and mouse through a session that stays connected."""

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


class Kde(RemoteInput):
    """KWin on a virtual Wayland screen."""

    # hints reads the active window from the journal, so KWin has to log there.
    programs = ("kwin_wayland", "systemd-cat", "journalctl", "gdbus", "dbus-daemon")
    session = {
        "XDG_SESSION_TYPE": "wayland",
        "XDG_CURRENT_DESKTOP": "KDE",
        "GDK_BACKEND": "wayland",
        "KWIN_WAYLAND_NO_PERMISSION_CHECKS": "1",
        "KWIN_SCREENSHOT_NO_PERMISSION_CHECKS": "1",
    }
    window_system = "plasmashell"

    has_bar = True
    cannot_drop = "drags are refused, because hints takes the keyboard after the click"
    # KDE asks for permission to take screenshots.
    backends = ("atspi",)

    def start_screen(self):
        self.env.pop("DISPLAY", None)
        self.env["WAYLAND_DISPLAY"] = "wayland-hints"
        size = ("--width", "1280", "--height", "800")
        command = ("systemd-cat", "kwin_wayland", "--virtual", "--no-lockscreen")
        self.processes.append(
            Popen([*command, *size, "--socket", "wayland-hints"], env=self.env)
        )
        wait_for((self.runtime / "wayland-hints").is_socket, "KWin did not start")
        with pytest.MonkeyPatch.context() as patch:
            for name in ("XDG_RUNTIME_DIR", "WAYLAND_DISPLAY"):
                patch.setenv(name, self.env[name])
            self.input = FakeInput()
        self.press("Shift_L")
        self.move_mouse(0, 0)

    def kwin(self, path, method, *arguments):
        call = ("gdbus", "call", "--session", "-d", "org.kde.KWin", "-o", path)
        return self.run(*call, "-m", method, *arguments).stdout

    def run_script(self, code):
        """Run a script in KWin, where "app" is the window of the app."""
        script = self.folder / "script.js"
        find_app = 'w => w.caption == "hints-test-app"'
        script.write_text(
            f"const app = workspace.windowList().find({find_app});\n{code}\n"
        )
        load = "org.kde.kwin.Scripting.loadScript"
        number = re.search(r"\d+", self.kwin("/Scripting", load, str(script)))[0]
        self.kwin(f"/Scripting/Script{number}", "org.kde.kwin.Script.run")
        self.kwin("/Scripting", "org.kde.kwin.Scripting.unloadScript", str(script))

    def window_position(self):
        # Without the title bar, because the app doesn't know about it. The number
        # tells the answers in the journal apart.
        marker = f"hints-test-{monotonic()}"
        position = "app.clientGeometry.x, app.clientGeometry.y"
        self.run_script(f'print("{marker}", {position});')
        journal = ("journalctl", "_COMM=kwin_wayland", "--output=cat", "--since=-1min")
        answer = wait_for(
            lambda: re.search(
                rf"{marker} ([-0-9.]+) ([-0-9.]+)", self.run(*journal).stdout
            ),
            "KWin did not tell where the window is",
        )
        return float(answer[1]), float(answer[2])

    def maximize(self, maximized):
        both = "true, true" if maximized else "false, false"
        self.run_script(f"app.setMaximize({both});")

    def screenshot(self):
        file = self.folder / "screenshot.png"
        self.run(sys.executable, str(SCRIPTS / "kde.py"), str(file))
        return Image.open(file)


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

    def window_position(self):
        # Without the shadow, which the app leaves out too
        return self.with_window("const r = w.get_frame_rect(); [r.x, r.y]")

    def maximize(self, maximized):
        both = "imports.gi.Meta.MaximizeFlags.BOTH"
        self.with_window(f"w.{'' if maximized else 'un'}maximize({both}); true")


class GnomeWayland(RemoteInput, Gnome):
    """GNOME on a virtual Wayland screen."""

    programs = ("gnome-shell", "gsettings", "gdbus", "dbus-daemon")
    session = {
        "XDG_SESSION_TYPE": "wayland",
        "XDG_CURRENT_DESKTOP": "GNOME",
        "GDK_BACKEND": "wayland",
        "GSETTINGS_BACKEND": "keyfile",
    }
    window_system = "gnome-shell"
    cannot_drop = "GNOME takes the keyboard while something is dragged"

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

    def screenshot(self):
        file = self.folder / "screenshot.png"
        self.run(
            *("gdbus", "call", "--session", "-d", "org.gnome.Shell.Screenshot"),
            *("-o", "/org/gnome/Shell/Screenshot"),
            *("-m", "org.gnome.Shell.Screenshot.Screenshot"),
            *("false", "false", str(file)),
        )
        return Image.open(file)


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

    def window_position(self):
        # Unlike GTK 3, GTK 4 doesn't tell apps where their window is.
        is_gtk4 = self.app.script == "app_gtk4.py"
        return super().window_position() if is_gtk4 else (0, 0)


@contextmanager
def started(desktop):
    try:
        try:
            desktop.start()
        except Exception:
            for log in desktop.folder.glob("*.err"):
                print(f"{log.name}:\n{log.read_text(errors='replace')[-3000:]}")
            raise
        yield desktop
    finally:
        desktop.stop()


@pytest.fixture(
    scope="module",
    params=[I3, Sway, ScaledSway, Niri, Hyprland, Mango, Kde, GnomeX11, GnomeWayland],
)
def running_desktop(request, tmp_path_factory):
    # The desktops that must not be skipped, such as "I3 Sway".
    required = os.getenv("HINTS_REQUIRE_DESKTOPS", "").split()
    if request.param.__name__ not in required:
        missing = [program for program in request.param.programs if not which(program)]
        if missing:
            pytest.skip(f"needs {', '.join(missing)}")
        if not request.param.is_supported():
            pytest.skip("not supported here")

    with started(request.param(tmp_path_factory.mktemp("desktop"))) as desktop:
        yield desktop


@pytest.fixture(params=["normal", "maximized"])
def desktop(running_desktop, request):
    running_desktop.configure()
    running_desktop.set_maximized(request.param == "maximized")
    return running_desktop


def test_hints_are_drawn_on_their_buttons(running_desktop):
    check_drawn_hints(running_desktop)


def test_hints_are_drawn_on_their_buttons_below_a_bar(running_desktop, tmp_path):
    if not isinstance(running_desktop, Niri):
        pytest.skip("the other desktops already have a bar, or don't need one")
    with started(NiriWithBar(tmp_path)) as desktop:
        check_drawn_hints(desktop)


def check_drawn_hints(desktop, sizes=(False, True, False)):
    desktop.configure()
    # hintsd uses the same overlay every time, so a maximized window can affect the
    # hints of the next one.
    for maximized in sizes:
        desktop.set_maximized(maximized)
        check_hints_on_buttons(desktop, f"maximized: {maximized}")


def check_hints_on_buttons(desktop, window):
    desktop.open_hints()
    try:
        for name in desktop.buttons:
            wait_for(
                lambda name=name: desktop.shows_hint_on(name),
                f"No hint is drawn on {name} ({window})",
                timeout=5,
            )
    finally:
        # Open hints would break the next tests too.
        desktop.press("Escape")
    wait_for(lambda: not desktop.shows_hint_on("Alpha"), "The hints stay open")


def test_hints_are_drawn_in_a_window_with_its_own_title_bar(running_desktop):
    """Such windows have a shadow, and GTK 3 reports their closed menus far outside."""
    running_desktop.restart_app(TITLE_BAR="1")
    # Up to version 26.04, niri doesn't tell where tiled windows are. hints expects them
    # to fill the screen, so it misses the shadow of narrower ones. A new window fills
    # the screen, but one that was floating before stays narrow.
    is_niri = isinstance(running_desktop, Niri)
    sizes = (True, False) if is_niri else (False, True, False)
    try:
        check_drawn_hints(running_desktop, sizes)
    finally:
        running_desktop.restart_app()


def test_hints_are_drawn_on_their_buttons_in_gtk4(running_desktop):
    if not isinstance(running_desktop, Gnome):
        pytest.skip("only GNOME always has GTK 4")
    running_desktop.restart_app("app_gtk4.py")
    try:
        check_drawn_hints(running_desktop)
    finally:
        running_desktop.restart_app()


def test_hints_open_after_the_last_window_of_an_app_was_closed(running_desktop):
    running_desktop.configure()
    running_desktop.open_hints()
    running_desktop.press("Escape")
    process = running_desktop.daemon.process

    running_desktop.restart_app()

    assert running_desktop.open_hints()
    running_desktop.press("Escape")
    assert process.poll() is None


def test_hints_are_drawn_on_a_window_taller_than_the_screen(running_desktop):
    """The shadow of a window counts too, so windows can be taller than the screen."""
    desktop = running_desktop
    if not isinstance(desktop, GnomeWayland):
        pytest.skip("only GNOME treats the overlay like a normal window")

    def move(*rectangle):
        reports = len(desktop.app.events("ready"))
        rectangle = ", ".join(map(str, rectangle))
        desktop.with_window(f"w.move_resize_frame(true, {rectangle}); true")
        desktop.app.wait_for_event("ready", after=reports)
        sleep(0.3)

    desktop.configure()
    desktop.set_maximized(False)
    normal = desktop.with_window(
        "const r = w.get_frame_rect(); [r.x, r.y, r.width, r.height]"
    )
    # In the corner, because GNOME would open a new window next to it.
    move(0, 32, 640, 808)
    try:
        check_hints_on_buttons(desktop, "taller than the screen")
    finally:
        move(*normal)


@pytest.mark.parametrize("backend", ["atspi", "opencv"])
def test_picking_a_hint_clicks_its_button(desktop, backend):
    if backend not in desktop.backends:
        pytest.skip(f"{backend} is not supported here")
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

    def app_has_keyboard(expected):
        return desktop.app.events("focus")[-1]["has"] == expected

    wait_for(lambda: app_has_keyboard(True), "The app has no keyboard")
    hints = desktop.hints("-m", "scroll")
    if desktop.session["XDG_SESSION_TYPE"] == "wayland":
        # wtype can use the code of the Escape key for other keys, which closes hints
        # if it gets the key while it's still opening.
        wait_for(lambda: app_has_keyboard(False), "hints has no keyboard")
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


@pytest.fixture
def things_to_drag(desktop):
    def show_page(signal):
        reports = len(desktop.app.events("ready"))
        desktop.app.process.send_signal(signal)
        desktop.app.wait_for_event("ready", after=reports)

    show_page(SIGUSR1)
    yield desktop
    show_page(SIGUSR2)


class Drag:
    """Drags with the keys from the keyboard itself, or from the compositor."""

    def __init__(self, desktop, read_keyboards):
        self.desktop = desktop
        self.read_keyboards = read_keyboards

    def start(self, name):
        desktop = self.desktop
        presses = len(desktop.app.events("press"))
        hint = desktop.hint_for(name)
        if self.read_keyboards:
            for key in ("leftalt", hint):
                desktop.keyboard.key(key, True)
        desktop.press_with_alt(hint)
        if self.read_keyboards:
            sleep(0.2)
            assert len(desktop.app.events("press")) == presses, "keys are still held"
            for key in (hint, "leftalt"):
                desktop.keyboard.key(key, False)
            # The compositor has to notice a release too, which it does before that.
            desktop.press("Shift_L")
        assert desktop.app.wait_for_event("press", after=presses)["name"] == name
        # hints needs a moment to take the keyboard
        sleep(0.5)

    def press(self, key):
        if self.read_keyboards:
            self.desktop.keyboard.key(key, True)
            sleep(0.03)
            self.desktop.keyboard.key(key, False)
        else:
            self.desktop.press(key)

    def finish(self):
        if self.read_keyboards:
            self.press("esc")
        else:
            self.desktop.press("Escape")


@pytest.fixture(params=["window", "keyboards"])
def drag(request, things_to_drag):
    return Drag(things_to_drag, read_keyboards=request.param == "keyboards")


def test_dragging_a_slider(drag):
    desktop = drag.desktop
    drag.start("Slider")
    changes = len(desktop.app.events("slider"))
    for _ in range(4):
        drag.press("l")
        sleep(0.05)
    # It is 200 pixels wide and starts in the middle.
    wait_for(
        lambda: [e for e in desktop.app.events("slider")[changes:] if e["at"] > 60],
        "The slider did not move",
    )

    drag.finish()
    sleep(0.3)
    end = desktop.app.events("slider")[-1]["at"]
    # The slider was let go, so it doesn't follow the mouse anymore.
    x, y, _, _ = desktop.buttons["Slider"]
    desktop.move_mouse(x + 20, y + 40)
    sleep(0.3)
    assert desktop.app.events("slider")[-1]["at"] == end


def test_dragging_over_text_selects_it(drag):
    desktop = drag.desktop
    drag.start("Text")
    selections = len(desktop.app.events("selection"))
    for _ in range(6):
        drag.press("l")
        sleep(0.05)
    drag.finish()

    desktop.app.wait_for_event("selection", after=selections)
    sleep(0.3)
    selected = desktop.app.events("selection")[-1]["text"]
    assert len(selected) > 3


def test_dragging_and_dropping(drag):
    desktop = drag.desktop
    if desktop.cannot_drop and not drag.read_keyboards:
        pytest.skip(desktop.cannot_drop)

    drops = len(desktop.app.events("drop"))
    drag.start("Item")
    # The target is 260 pixels to the right.
    for _ in range(26):
        drag.press("l")
        sleep(0.03)
    sleep(0.3)
    drag.finish()

    drop = desktop.app.wait_for_event("drop", after=drops)
    assert drop["what"] == "Item"
