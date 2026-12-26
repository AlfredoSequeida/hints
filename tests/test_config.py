"""Tests for loading the config."""

import json

import pytest

from hints import utils


@pytest.fixture
def write_config(tmp_path, monkeypatch):
    config_file = tmp_path / "config.json"
    monkeypatch.setattr(utils, "CONFIG_PATH", str(config_file))
    return lambda content: config_file.write_text(json.dumps(content))


def test_defaults_are_used_without_a_config_file(tmp_path, monkeypatch, config):
    monkeypatch.setattr(utils, "CONFIG_PATH", str(tmp_path / "missing.json"))

    assert utils.load_config() == config


def test_only_the_options_in_the_file_change(write_config, config):
    write_config({"alphabet": "abc", "hints": {"hint_height": 99}})

    config["alphabet"] = "abc"
    config["hints"]["hint_height"] = 99
    assert utils.load_config() == config


def test_application_rules_are_added_to_the_default_rule(write_config, config):
    rule = {"kernel_size": 2}
    write_config({"backends": {"opencv": {"application_rules": {"app": rule}}}})

    rules = utils.load_config()["backends"]["opencv"]["application_rules"]

    default = config["backends"]["opencv"]["application_rules"]["default"]
    assert rules == {"default": default, "app": rule}


def test_removed_options_go_back_to_their_default(write_config, config):
    write_config({"exit_key": 113, "hints": {"hint_height": 99}})
    utils.load_config()
    write_config({})

    assert utils.load_config() == config
