"""Shared test setup."""

import os
from tempfile import mkdtemp

import pytest

# hints reads its config and picks its socket path when it is imported, so this
# has to run first. It keeps the tests away from the user's config, daemon and
# screen.
os.environ["HOME"] = os.environ["XDG_RUNTIME_DIR"] = mkdtemp(prefix="hints-tests-")
for variable in ("DISPLAY", "WAYLAND_DISPLAY"):
    os.environ.pop(variable, None)

from hints.constants import DEFAULT_CONFIG
from hints.utils import merge_configs


@pytest.fixture
def config():
    """A copy of the default config that is safe to change."""
    return merge_configs(DEFAULT_CONFIG, {})
