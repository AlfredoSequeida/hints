"""IPC constants shared between hints clients and the hintsd daemon.

This module is intentionally free of GTK/AT-SPI imports so that
lightweight clients (such as the hint trigger) can import it without
paying the cost of loading those libraries.
"""

from os import getenv, path

# Keep the socket in a directory that only the user can access.
UNIX_DOMAIN_SOCKET_FILE = path.join(
    getenv("XDG_RUNTIME_DIR") or path.join(path.expanduser("~"), ".cache/hints"),
    "hints.socket",
)
SOCKET_MESSAGE_SIZE = 1024
