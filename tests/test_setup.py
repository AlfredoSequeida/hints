"""Tests for the guided setup."""

import subprocess

import pytest

from hints import setup


@pytest.fixture
def commands(monkeypatch, tmp_path):
    """Commands that the setup runs. Those for the service file are really run."""
    commands = []

    def run(command, **options):
        commands.append(command)
        if command[:2] == ["sudo", "-u"]:
            subprocess.run(command[3:], **options)

    monkeypatch.setattr(setup, "run", run)
    monkeypatch.setattr(setup, "USER", "someone")
    monkeypatch.setattr(
        setup, "HINTSD_SERVICE_FILE", tmp_path / "systemd/user/hintsd.service"
    )
    monkeypatch.setattr(setup, "argv", [str(tmp_path / "bin/hints"), "--setup"])
    (tmp_path / "bin").mkdir()
    return commands


def test_the_service_starts_the_hintsd_next_to_hints(commands, tmp_path):
    hintsd = tmp_path / "bin/hintsd"
    hintsd.touch()

    setup.setup_hintsd()

    service = setup.HINTSD_SERVICE_FILE.read_text().splitlines()
    assert f"ExecStart={hintsd}" in service
    assert [command[-2:] for command in commands[-2:]] == [
        ["enable", "hintsd"],
        ["start", "hintsd"],
    ]


def test_the_service_file_is_written_as_the_user(commands, tmp_path):
    (tmp_path / "bin/hintsd").touch()

    setup.setup_hintsd()

    writing = [command for command in commands if "systemctl" not in command]
    assert writing
    assert all(command[:3] == ["sudo", "-u", "someone"] for command in writing)


def test_the_setup_stops_without_hintsd(commands, monkeypatch):
    monkeypatch.setattr(setup, "which", lambda _: None)

    with pytest.raises(FileNotFoundError):
        setup.setup_hintsd()
    assert not setup.HINTSD_SERVICE_FILE.exists()
