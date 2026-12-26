"""App with four buttons that prints everything that happens to it as JSON."""

import json

from gi import require_version

require_version("Gdk", "3.0")
require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk


def report(event, **details):
    print(json.dumps({"event": event, **details}), flush=True)


def report_positions():
    """Report where the buttons are on the screen."""
    _, window_x, window_y = window.get_window().get_origin()
    positions = {}
    for button in grid.get_children():
        x, y = button.translate_coordinates(window, 0, 0)
        size = button.get_allocation()
        positions[button.get_label()] = (
            window_x + x,
            window_y + y,
            size.width,
            size.height,
        )
    report("ready", buttons=positions)


def on_focus(*_):
    # Wait for the window manager to resize the window.
    GLib.timeout_add(300, report_positions)


def on_scroll(_, event):
    report("scroll", direction=event.direction.value_nick)


window = Gtk.Window(title="hints-test-app")
grid = Gtk.Grid(row_spacing=60, column_spacing=60, margin=60)
window.add(grid)

for index, name in enumerate(("Alpha", "Bravo", "Charlie", "Delta")):
    button = Gtk.Button(label=name)
    button.set_size_request(200, 80)
    button.add_events(Gdk.EventMask.BUTTON1_MOTION_MASK)
    button.connect(
        "button-press-event",
        lambda _, event, name=name: report("press", name=name, button=event.button),
    )
    button.connect(
        "button-release-event", lambda _, event, name=name: report("release", name=name)
    )
    button.connect(
        "motion-notify-event", lambda _, event: report("drag", x=event.x_root)
    )
    grid.attach(button, index % 2, index // 2, 1, 1)

window.add_events(Gdk.EventMask.SCROLL_MASK)
window.connect("scroll-event", on_scroll)
window.connect(
    "key-press-event",
    lambda _, event: report("key", name=Gdk.keyval_name(event.keyval)),
)
window.connect("focus-in-event", on_focus)
window.connect("destroy", Gtk.main_quit)
window.show_all()
Gtk.main()
