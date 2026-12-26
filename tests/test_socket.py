"""Tests for the socket between hints and the daemon."""

import runpy
import socket
from threading import Thread
from unittest.mock import Mock

import pytest
from gi.repository import GLib

from hints import ipc_constants, mouse
from hints.mouse_enums import MouseButton, MouseButtonState, MouseMode
from hints.service import HintsService


def socket_path():
    return runpy.run_path(ipc_constants.__file__)["UNIX_DOMAIN_SOCKET_FILE"]


def test_the_socket_is_in_the_runtime_directory(monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")

    assert socket_path() == "/run/user/1000/hints.socket"


@pytest.mark.parametrize("runtime_dir", [None, ""])
def test_the_socket_falls_back_to_the_cache_directory(monkeypatch, runtime_dir):
    monkeypatch.setenv("HOME", "/home/user")
    if runtime_dir is None:
        monkeypatch.delenv("XDG_RUNTIME_DIR")
    else:
        monkeypatch.setenv("XDG_RUNTIME_DIR", runtime_dir)

    assert socket_path() == "/home/user/.cache/hints/hints.socket"


class FakeDaemon:
    """Daemon that listens on a real socket, but has no mouse or overlay."""

    socket_connection = HintsService.socket_connection

    def __init__(self, path):
        self.path = path
        self.mouse = Mock()
        self.show_hints = Mock(return_value={"status": "ok"})
        self.socket = socket.socket(
            socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_NONBLOCK
        )
        self.socket.bind(path)
        self.socket.listen(1)

    def answer(self, client, *args, **kwargs):
        """Run a client function while the daemon handles its message."""
        result = []
        thread = Thread(
            target=lambda: result.append(client(*args, **kwargs)), daemon=True
        )
        thread.start()
        for _ in range(500):
            assert self.socket_connection() == GLib.SOURCE_CONTINUE
            thread.join(0.01)
            if not thread.is_alive():
                return result[0]
        raise TimeoutError("The daemon did not answer")

    def send_raw(self, data):
        with socket.socket(socket.AF_UNIX) as client:
            client.connect(self.path)
            client.sendall(data)


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    path = str(tmp_path / "hints.socket")
    monkeypatch.setattr(mouse, "UNIX_DOMAIN_SOCKET_FILE", path)
    fake = FakeDaemon(path)
    fake.mouse.click.return_value = None
    yield fake
    fake.socket.close()


def test_click(daemon):
    daemon.answer(
        mouse.click, 10, 20, MouseButton.RIGHT, (MouseButtonState.DOWN,), repeat=2
    )

    args, kwargs = daemon.mouse.click.call_args
    assert args == (10, 20, MouseButton.RIGHT.value, [MouseButtonState.DOWN.value])
    assert kwargs == {"repeat": 2, "absolute": True}


def test_the_key_state_is_sent_back(daemon):
    state = {"start_time": 1.5, "pixels": 20}
    daemon.mouse.do_mouse_action.return_value = state

    assert daemon.answer(mouse.do_mouse_action, {}, "j", MouseMode.SCROLL) == state
    daemon.mouse.do_mouse_action.assert_called_once_with(
        {}, "j", MouseMode.SCROLL.value
    )


@pytest.mark.parametrize("data", [b"", b"not json", b"[]", b'{"method": "unknown"}'])
def test_the_daemon_keeps_listening_after_a_bad_message(daemon, data):
    daemon.send_raw(data)

    assert daemon.socket_connection() == GLib.SOURCE_CONTINUE
    assert daemon.answer(mouse.send_message, "show_hints") == {"status": "ok"}
