"""App with four buttons that prints everything that happens to it as JSON."""

import json

from gi import require_version

require_version("Gdk", "3.0")
require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk


def report(event, **details):
    print(json.dumps({"event": event, **details}), flush=True)


def report_positions():
    """Report where the buttons are.

    On X11 this is the position on the screen. Wayland doesn't tell apps where
    their window is, so there it is the position in the window.
    """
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


def on_configure(*_):
    # The buttons move after this event.
    GLib.timeout_add(100, report_positions)
    return False


def on_scroll(_, event):
    # One event can have several steps of the wheel.
    has_steps, _, steps = event.get_scroll_deltas()
    if not has_steps:
        steps = {"down": 1, "up": -1}.get(event.direction.value_nick, 0)
    report("scroll", steps=steps)


window = Gtk.Window(title="hints-test-app")
window.set_decorated(False)
grid = Gtk.Grid(row_spacing=60, column_spacing=60, margin=60)
# The buttons stay the same when the window gets larger
grid.set_halign(Gtk.Align.START)
grid.set_valign(Gtk.Align.START)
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

window.add_events(Gdk.EventMask.SCROLL_MASK | Gdk.EventMask.SMOOTH_SCROLL_MASK)
window.connect("scroll-event", on_scroll)
window.connect(
    "key-press-event",
    lambda _, event: report("key", name=Gdk.keyval_name(event.keyval)),
)
window.connect("configure-event", on_configure)
window.connect("destroy", Gtk.main_quit)
window.show_all()
Gtk.main()
