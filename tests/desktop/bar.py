"""Bar at the top of the screen, like Waybar."""

from gi import require_version

require_version("Gtk", "3.0")
require_version("GtkLayerShell", "0.1")
from gi.repository import Gtk, GtkLayerShell

window = Gtk.Window()
window.set_size_request(-1, 40)
GtkLayerShell.init_for_window(window)
GtkLayerShell.auto_exclusive_zone_enable(window)
for edge in ("TOP", "LEFT", "RIGHT"):
    GtkLayerShell.set_anchor(window, getattr(GtkLayerShell.Edge, edge), True)
window.connect("map-event", lambda *_: print('{"event": "bar"}', flush=True))
window.show_all()
Gtk.main()
