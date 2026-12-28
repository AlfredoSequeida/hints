"""App that prints everything that happens to it as JSON.

It starts with four buttons. SIGUSR1 replaces them with things to drag, and SIGUSR2
brings the buttons back. If TITLE_BAR is set, it draws its own title bar.
"""

import json
import os
import signal

from gi import require_version

require_version("Gdk", "3.0")
require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk


def report(event, **details):
    print(json.dumps({"event": event, **details}), flush=True)


def report_positions():
    """Report where the widgets are.

    On X11 this is the position on the screen. Wayland doesn't tell apps where
    their window is, so there it is the position in the window.
    """
    _, window_x, window_y = window.get_window().get_origin()
    title_bar = window.get_titlebar()
    if title_bar and os.environ["XDG_SESSION_TYPE"] == "wayland":
        # The window includes its shadow here, but not for the compositor.
        x, y = title_bar.translate_coordinates(window, 0, 0)
        window_x, window_y = window_x - x, window_y - y
    positions = {}
    for widget in window.get_child().get_children():
        x, y = widget.translate_coordinates(window, 0, 0)
        size = widget.get_allocation()
        positions[widget.get_name()] = (
            window_x + x,
            window_y + y,
            size.width,
            size.height,
        )
    report("ready", buttons=positions, size=tuple(window.get_size()))


def on_configure(*_):
    # The widgets move after this event.
    GLib.timeout_add(100, report_positions)
    return False


def on_scroll(_, event):
    # One event can have several steps of the wheel.
    has_steps, _, steps = event.get_scroll_deltas()
    if not has_steps:
        steps = {"down": 1, "up": -1}.get(event.direction.value_nick, 0)
    report("scroll", steps=steps)


def create_page(widgets, in_corners=False):
    page = Gtk.Grid(row_spacing=60, column_spacing=60, margin=60)
    if not in_corners:
        # The widgets stay the same when the window gets larger
        page.set_halign(Gtk.Align.START)
        page.set_valign(Gtk.Align.START)
    for index, (name, widget) in enumerate(widgets.items()):
        widget.set_name(name)
        widget.set_size_request(200, 80)
        widget.add_events(Gdk.EventMask.BUTTON1_MOTION_MASK)
        widget.connect(
            "button-press-event",
            lambda _, event, name=name: report("press", name=name, button=event.button),
        )
        widget.connect(
            "button-release-event", lambda *_, name=name: report("release", name=name)
        )
        widget.connect(
            "motion-notify-event", lambda _, event: report("drag", x=event.x_root)
        )
        if in_corners:
            sides = (Gtk.Align.START, Gtk.Align.END)
            widget.set_property("expand", True)
            widget.set_halign(sides[index % 2])
            widget.set_valign(sides[index // 2])
        page.attach(widget, index % 2, index // 2, 1, 1)
    page.show_all()
    return page


def create_slider():
    slider = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
    slider.set_draw_value(False)
    # The hint is in the middle, so that's where the handle has to be.
    slider.set_value(50)
    slider.connect("value-changed", lambda _: report("slider", at=slider.get_value()))
    return slider


def create_text():
    text = Gtk.Entry(text="Some text that is long enough to select a part of it")

    def on_selection(*_):
        if bounds := text.get_selection_bounds():
            report("selection", text=text.get_text()[bounds[0] : bounds[1]])

    text.connect("notify::cursor-position", on_selection)
    text.connect("notify::selection-bound", on_selection)
    return text


def create_item_and_target():
    item, target = Gtk.Button(label="Item"), Gtk.Button(label="Target")
    formats = [Gtk.TargetEntry.new("text/plain", 0, 0)]
    copy = Gdk.DragAction.COPY
    item.drag_source_set(Gdk.ModifierType.BUTTON1_MASK, formats, copy)
    item.connect("drag-data-get", lambda _w, _c, data, *_: data.set_text("Item", -1))
    target.drag_dest_set(Gtk.DestDefaults.ALL, formats, copy)
    target.connect(
        "drag-data-received",
        lambda _w, _c, _x, _y, data, *_: report("drop", what=data.get_text()),
    )
    return item, target


def show_page(create):
    window.remove(window.get_child())
    window.add(create())
    on_configure()


def create_buttons():
    names = ("Alpha", "Bravo", "Charlie", "Delta")
    # In the corners of the window, to notice if a part of it has no hints
    return create_page({name: Gtk.Button(label=name) for name in names}, True)


def create_things_to_drag():
    item, target = create_item_and_target()
    widgets = {"Slider": create_slider(), "Text": create_text()}
    return create_page({**widgets, "Item": item, "Target": target})


def create_title_bar():
    """Create a title bar with a closed menu, which is a hidden part of the window."""
    menu = Gtk.Popover()
    menu.add(Gtk.Label(label="Menu", visible=True))
    title_bar = Gtk.HeaderBar(title="hints-test-app")
    title_bar.pack_start(Gtk.MenuButton(popover=menu))
    return title_bar


window = Gtk.Window(title="hints-test-app")
if os.getenv("TITLE_BAR"):
    window.set_titlebar(create_title_bar())
else:
    window.set_decorated(False)
window.add(create_buttons())
window.add_events(Gdk.EventMask.SCROLL_MASK | Gdk.EventMask.SMOOTH_SCROLL_MASK)
window.connect("scroll-event", on_scroll)
window.connect(
    "key-press-event",
    lambda _, event: report("key", name=Gdk.keyval_name(event.keyval)),
)
window.connect("focus-in-event", lambda *_: report("focus", has=True))
window.connect("focus-out-event", lambda *_: report("focus", has=False))
window.connect("configure-event", on_configure)
window.connect("destroy", Gtk.main_quit)
signal.signal(signal.SIGUSR1, lambda *_: show_page(create_things_to_drag))
signal.signal(signal.SIGUSR2, lambda *_: show_page(create_buttons))
window.show_all()
Gtk.main()
