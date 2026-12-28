"""App like app.py that uses GTK 4 and only has the four buttons.

GTK 4 reports positions differently than GTK 3: without the shadow of the window.
"""

import json

from gi import require_version

require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

SIDES = (Gtk.Align.START, Gtk.Align.END)


def report_positions():
    positions = {}
    for name, button in buttons.items():
        _, bounds = button.compute_bounds(window)
        positions[name] = (
            bounds.get_x(),
            bounds.get_y(),
            bounds.get_width(),
            bounds.get_height(),
        )
    print(json.dumps({"event": "ready", "buttons": positions}), flush=True)


def on_layout(*_):
    # The widgets move after this event.
    GLib.timeout_add(100, report_positions)


page = Gtk.Grid(row_spacing=60, column_spacing=60)
names = ("Alpha", "Bravo", "Charlie", "Delta")
buttons = {name: Gtk.Button(label=name) for name in names}
for index, button in enumerate(buttons.values()):
    button.set_size_request(200, 80)
    button.set_hexpand(True)
    button.set_vexpand(True)
    button.set_halign(SIDES[index % 2])
    button.set_valign(SIDES[index // 2])
    page.attach(button, index % 2, index // 2, 1, 1)

loop = GLib.MainLoop()
window = Gtk.Window(title="hints-test-app", child=page)
window.set_titlebar(Gtk.HeaderBar())
window.connect("close-request", lambda _: loop.quit())
window.present()
window.get_surface().connect("layout", on_layout)
on_layout()
loop.run()
