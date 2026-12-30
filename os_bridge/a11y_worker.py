"""Child process of a11y.py: reads one JSON request from stdin, prints one JSON answer."""

import json
import sys
import time

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi, GLib  # noqa: E402

BUDGET = 9.0  # seconds; what was found until then is returned
MAX_CHILDREN = 200  # per node; a spreadsheet has millions
MAX_VISITED = 6000
TEXT_LIMIT = 200

S = Atspi.StateType
SHOWN_STATES = [
    (S.FOCUSED, "focused"), (S.EDITABLE, "editable"), (S.CHECKED, "checked"), (S.PRESSED, "pressed"),
    (S.SELECTED, "selected"), (S.EXPANDED, "expanded"), (S.ACTIVE, "active"), (S.INVALID_ENTRY, "invalid"),
]  # fmt: skip
# Layout boxes that say nothing unless they have a name; their children move up a level
CONTAINERS = {"filler", "panel", "section", "redundant object", "generic", "grouping", "scroll pane", "viewport", "layered pane", "split pane", "unknown", "paragraph", "block quote", "static"}
CLICK_ACTIONS = ("click", "press", "activate", "jump", "toggle", "open", "select")


class Lookup(Exception):
    def __init__(self, message, **details):
        super().__init__(message)
        self.answer = {"error": message, **details}


def safe(fn, default=None):
    """Apps vanish and widgets die in the middle of a query; both surface as GLib errors"""
    try:
        value = fn()
        return default if value is None else value
    except GLib.Error:
        return default


def children(node):
    for i in range(min(safe(node.get_child_count, 0), MAX_CHILDREN)):
        child = safe(lambda: node.get_child_at_index(i))
        if child is not None:
            yield child


def applications(wanted, walker):
    """Apps by window address or accessible name. Many only call themselves "python3" or "electron",
    so the class and title of their windows count as well. Exact matches win."""
    apps = [(safe(a.get_name, "") or "", a) for a in children(Atspi.get_desktop(0))]
    if not wanted:
        return apps
    w = wanted.casefold()

    def owning(windows):
        pids = {x["pid"] for x in windows}
        return [a for a in apps if safe(a[1].get_process_id, 0) in pids]

    walker.only = next((x for x in walker.windows if x["address"] == w), None)
    if walker.only:
        match = owning([walker.only])
    else:
        match = [a for a in apps if a[0].casefold() == w]
        for key in ("class", "title"):
            match = match or owning([x for x in walker.windows if x[key].casefold() == w])
        match = match or [a for a in apps if w in a[0].casefold()]
        for key in ("class", "title"):
            match = match or owning([x for x in walker.windows if w in x[key].casefold()])
    if not match:
        raise Lookup(f"no accessible app matches {wanted}", apps=sorted({n for n, _ in apps if n}))
    return match


class Walker:
    def __init__(self, windows):
        self.windows = windows
        self.only = None  # the one window that was asked for
        self.deadline = time.monotonic() + BUDGET
        self.visited = 0
        self.complete = True

    def spent(self):
        self.visited += 1
        if self.visited > MAX_VISITED or time.monotonic() > self.deadline:
            self.complete = False
            return True
        return False

    def window_of(self, frame):
        pid = safe(frame.get_process_id, 0)
        mine = [w for w in self.windows if w["pid"] == pid]
        title = safe(frame.get_name, "")
        return next((w for w in mine if w["title"] == title), mine[0] if len(mine) == 1 else None)

    def origin(self, frame, window):
        """Wayland tells an app nothing about where its window is, so apps only know positions inside
        the window. Hyprland knows the rest."""
        if not window:
            return [0, 0]
        ext = safe(lambda: frame.get_component_iface() and frame.get_component_iface().get_extents(Atspi.CoordType.WINDOW))
        # Client-side shadows belong to the app's surface but not to Hyprland's window
        pad = [max(0, (e - s) // 2) for e, s in zip((ext.width, ext.height), window["size"])] if ext else [0, 0]
        return [window["at"][0] - pad[0], window["at"][1] - pad[1]]

    def walk(self, node, depth=0, origin=None, keep_all=False, max_depth=None):
        """Yields (node, depth, origin) depth first, without anonymous layout containers"""
        if self.spent():
            return
        role = safe(node.get_role_name, "")
        if origin is None and role in ("frame", "window", "dialog", "alert", "file chooser"):
            window = self.window_of(node)
            if self.only and window and window is not self.only:
                return
            origin = self.origin(node, window)
        plain = role in CONTAINERS and not safe(node.get_name, "") and not safe(node.get_n_actions, 0)
        if keep_all or not plain:
            yield node, depth, origin
            depth += 1
            if max_depth is not None and depth > max_depth:
                return
        for child in children(node):
            yield from self.walk(child, depth, origin, keep_all, max_depth)
            if not self.complete:
                return


def text_of(node, role):
    if role == "password text":
        return ""
    iface = safe(node.get_text_iface)
    if not iface:
        return ""
    count = safe(lambda: Atspi.Text.get_character_count(iface), 0)
    text = safe(lambda: Atspi.Text.get_text(iface, 0, min(count, TEXT_LIMIT)), "") if count > 0 else ""
    text = text.replace("\ufffc", "").strip()  # embedded objects, they are nodes of their own
    return text + "…" if count > TEXT_LIMIT and text else text


def box_of(node, origin):
    component = safe(node.get_component_iface)
    ext = safe(lambda: component.get_extents(Atspi.CoordType.WINDOW)) if component else None
    if not ext or ext.width <= 0 or ext.height <= 0 or min(ext.x, ext.y) < -(2**30):  # GTK3: not laid out
        return None
    dx, dy = origin or (0, 0)
    return [ext.x + dx, ext.y + dy, ext.width, ext.height]


def describe(node, app, origin):
    role = safe(node.get_role_name, "")
    name = safe(node.get_name, "")
    out = {"app": app, "role": role, "name": name}
    text = text_of(node, role)
    if text and text != name:
        out["text"] = text
    flags = safe(node.get_state_set)
    states = []
    if flags:
        states = [label for state, label in SHOWN_STATES if flags.contains(state)]
        if not flags.contains(S.SENSITIVE) and not flags.contains(S.ENABLED):
            states.append("disabled")
        if not flags.contains(S.SHOWING):
            states.append("hidden")
    if states:
        out["states"] = states
    box = box_of(node, origin)
    if box:
        out["box"] = box
    actions = [safe(lambda: node.get_action_name(i), "") for i in range(safe(node.get_n_actions, 0))]
    actions = [a for a in actions if a]
    if actions:
        out["actions"] = actions
    return out


def tree(req, walker):
    nodes, limit = [], req["limit"]
    for app, root in applications(req.get("app"), walker):
        for node, depth, origin in walker.walk(root, max_depth=req["max_depth"]):
            if len(nodes) >= limit:
                walker.complete = False
                break
            nodes.append({"depth": depth, **describe(node, app, origin)})
        if not walker.complete:
            break
    return {"nodes": nodes, "count": len(nodes)}


def matches(query, app, walker):
    """[(rank, node, origin)], best first"""
    q = query.casefold().strip()
    hits = []
    for name, root in applications(app, walker):
        for node, _, origin in walker.walk(root, keep_all=True):
            label = safe(node.get_name, "").casefold()
            role = safe(node.get_role_name, "")
            if label == q:
                rank = 0
            elif label.startswith(q):
                rank = 1
            elif q in label:
                rank = 2
            elif q in safe(node.get_description, "").casefold() or q in text_of(node, role).casefold():
                rank = 3
            elif q == role.casefold():
                rank = 4
            else:
                continue
            flags = safe(node.get_state_set)
            if not flags or not flags.contains(S.SHOWING):
                rank += 10
            hits.append((rank, node, name, origin))
    hits.sort(key=lambda h: h[0])
    return hits


def find(req, walker):
    hits = matches(req["query"], req.get("app"), walker)
    return {"nodes": [describe(n, app, origin) for _, n, app, origin in hits[: req["limit"]]], "count": len(hits)}


def click_index(node):
    names = [safe(lambda: node.get_action_name(i), "").casefold() for i in range(safe(node.get_n_actions, 0))]
    for wanted in CLICK_ACTIONS:
        for i, name in enumerate(names):
            if wanted in name:
                return i
    return 0 if names else None


def capable(node, action):
    if action == "click":
        return click_index(node) is not None
    if action == "set-text":
        flags = safe(node.get_state_set)
        return bool(safe(node.get_editable_text_iface)) and bool(flags and flags.contains(S.EDITABLE))
    component, flags = safe(node.get_component_iface), safe(node.get_state_set)
    return bool(component and flags and flags.contains(S.FOCUSABLE))


def act(req, walker):
    action = req["action"]
    hits = matches(req["query"], req["app"], walker)
    if not hits:
        raise Lookup(f"nothing matches {req['query']}", hint="look around with `os-ctl a11y tree --app NAME`")

    def refuse(message, node):
        box = node.get("box")
        hint = {"hint": f"use the pointer instead: os-ctl input click {box[0] + box[2] // 2} {box[1] + box[3] // 2}"} if box and action != "set-text" else {}
        return Lookup(message, node=node, **hint)

    able = [h for h in hits if capable(h[1], action)]
    if not able:
        raise refuse(f"the match does not support {action}", describe(*hits[0][1:]))
    rank, node, app, origin = able[0]
    before = describe(node, app, origin)
    try:
        if action == "click":
            done = node.do_action(click_index(node))
        elif action == "focus":
            done = node.get_component_iface().grab_focus()
        else:
            done = Atspi.EditableText.set_text_contents(node.get_editable_text_iface(), req["text"])
    except GLib.Error as e:
        raise refuse(f"the app refused to {action}" + (f": {e.message}" if e.message else ""), before) from None
    if not done:
        raise refuse(f"the app refused to {action}", before)
    result = {"action": action, "node": before}
    others = sum(h[0] == rank for h in able) - 1
    if others:
        result["alsoMatched"] = others
    return result


def main():
    req = json.load(sys.stdin)
    Atspi.init()  # does not return when the bus is unreachable
    Atspi.set_timeout(800, 1500)
    walker = Walker(req["windows"])
    try:
        answer = {"tree": tree, "find": find, "act": act}[req["op"]](req, walker)
        answer["complete"] = walker.complete
    except Lookup as e:
        answer = e.answer
    print(json.dumps(answer, ensure_ascii=False))


main()
