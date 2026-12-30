"""A window that writes every input event it receives to a JSONL file: probe.py LOG [APP_ID]"""
import json
import sys
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

log = open(sys.argv[1], "a", buffering=1)
app_id = sys.argv[2] if len(sys.argv) > 2 else "test.osbridge.Probe"


def emit(kind, **data):
    log.write(json.dumps({"t": time.monotonic(), "ev": kind, **data}, ensure_ascii=False) + "\n")


def activate(app):
    win = Gtk.ApplicationWindow(application=app, title="Probe Window", default_width=600, default_height=400, decorated=False)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    button = Gtk.Button(label="Press Me")
    button.connect("clicked", lambda b: emit("button-clicked"))
    entry = Gtk.Entry()
    entry.update_property([Gtk.AccessibleProperty.LABEL], ["Name field"])
    entry.connect("changed", lambda e: emit("text", text=e.get_text()))
    area = Gtk.DrawingArea(vexpand=True, hexpand=True, focusable=True)

    for w in (button, entry, area):
        box.append(w)
    win.set_child(box)

    mods = lambda state: int(state & (Gdk.ModifierType.SHIFT_MASK | Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SUPER_MASK))
    at = lambda x, y: dict(zip("xy", (round(v, 1) for v in area.translate_coordinates(win, x, y))))

    motion = Gtk.EventControllerMotion()
    motion.connect("motion", lambda c, x, y: emit("motion", **at(x, y)))
    area.add_controller(motion)
    click = Gtk.GestureClick(button=0)
    click.connect("pressed", lambda g, n, x, y: emit("press", n=n, button=g.get_current_button(), mods=mods(g.get_current_event_state()), **at(x, y)))
    click.connect("released", lambda g, n, x, y: emit("release", n=n, button=g.get_current_button(), **at(x, y)))
    area.add_controller(click)
    scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.BOTH_AXES)
    scroll.connect("scroll", lambda c, dx, dy: emit("scroll", dx=dx, dy=dy) or True)
    area.add_controller(scroll)
    keys = Gtk.EventControllerKey()
    keys.connect("key-pressed", lambda c, val, code, state: emit("key", name=Gdk.keyval_name(val), code=code - 8, mods=mods(state)) or False)
    area.add_controller(keys)

    win.present()
    area.grab_focus()
    GLib.timeout_add(300, lambda: emit("ready"))


app = Gtk.Application(application_id=app_id)
app.connect("activate", activate)
app.run()
