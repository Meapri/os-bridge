"""os-ctl window: move windows between the tiers of the desktop."""

from . import hypr
from .core import BridgeError

WIDTHS = ("0.5", "0.75", "1.0")


def list_windows():
    return {"windows": hypr.windows()}


def _apply(address, steps, *, normalized=False):
    if not normalized:
        address = hypr.normalize(address)
    hypr.window_lua(address, steps)
    return {"window": hypr.get_window(address)}


def focus(address):
    address = hypr.normalize(address)
    # Focusing a parked window in place would open the hidden bubble workspace over the screen;
    # check bubble membership inside Lua to save a Hyprland socket roundtrip.
    steps = (
        f'if w.workspace and w.workspace.name == "{hypr.BUBBLE}" then '
        + hypr.BRING_HERE
        + hypr.MINI
        + "end; "
        + hypr.FRONT
    )
    return _apply(address, steps, normalized=True)


def close(address):
    address = hypr.normalize(address)
    hypr.window_lua(address, "run(hl.dsp.window.close({ window = win })); ")
    gone = wait_until(lambda: all(c["address"] != address for c in hypr.clients()), 1.5)
    result = {"address": address, "closed": gone}
    if not gone:
        result["note"] = "the app was asked to close but is still open; it may be showing a confirmation"
    return result


def float_window(address):
    address = hypr.normalize(address)
    raw_clients, monitors = hypr.query_batch(("clients",), ("monitors",))
    client = next((c for c in raw_clients if c.get("mapped", True) and c["address"] == address), None)
    if not client:
        raise BridgeError(f"window not found: {address}", hint="list windows with `os-ctl window list`")
    visible = {m[k]["address"] for m in monitors for k in ("activeWorkspace", "specialWorkspace")}
    here = hypr.BRING_HERE if client["workspace"]["name"] == hypr.BUBBLE else ""
    # Never pull the user over to another workspace just because a window there was floated
    front = hypr.FRONT if here or client["workspace"]["address"] in visible else ""
    return _apply(address, here + hypr.MINI + front, normalized=True)


def dock(address):
    address = hypr.normalize(address)
    steps = f'if w.workspace and w.workspace.name == "{hypr.BUBBLE}" then ' + hypr.BRING_HERE + "end; " + hypr.TILE
    return _apply(address, steps, normalized=True)


def width(value, address="active"):
    value = str(value)
    if value != "cycle":
        try:
            value = str(float(value))
        except ValueError:
            pass
    if value not in (*WIDTHS, "cycle"):
        raise BridgeError(f"width must be one of {', '.join(WIDTHS)} or cycle")
    address = hypr.normalize(address)
    steps = (
        'if w.floating then fail("the window floats, dock it first") end; '
        # Layout messages always act on the focused window
        + hypr.FOCUS
        + hypr.RESTORE
        + 'if type(w.layout) ~= "table" or not w.layout.column then fail("the workspace does not use the scrolling layout") end; '
        + f'run(hl.dsp.layout("colresize {"+conf" if value == "cycle" else value}")); '
    )
    hypr.window_lua(address, steps)
    raw_clients, active = hypr.query_batch(("clients",), ("activewindow",))
    all_clients = [c for c in raw_clients if c.get("mapped", True)]
    client = next((c for c in all_clients if c["address"] == address), None)
    if not client:
        raise BridgeError(f"window not found: {address}", hint="list windows with `os-ctl window list`")
    result = {"window": hypr.describe(client, active.get("address"))}
    if sum(c["workspace"]["address"] == client["workspace"]["address"] and not c["floating"] for c in all_clients) == 1:
        result["note"] = "a lone column always spans the screen; the width shows once a second window is docked"
    return result


def bubble(address):
    return _apply(address, hypr.RESTORE + f'run(hl.dsp.window.move({{ workspace = "{hypr.BUBBLE}", window = win, follow = false }})); ')


def pop_bubble():
    parked = [c for c in hypr.clients() if c["workspace"]["name"] == hypr.BUBBLE]
    if not parked:
        raise BridgeError("no window is parked as a bubble")
    try:
        from . import shell

        shell.call("popLastBubble")  # the shell knows which one was parked last
    except BridgeError:
        latest = min(parked, key=lambda c: c["focusHistoryID"])["address"]
        return _apply(latest, hypr.BRING_HERE + hypr.MINI + hypr.FRONT)
    before = {c["address"] for c in parked}
    popped = []

    def check():
        now = {c["address"] for c in hypr.clients() if c["workspace"]["name"] == hypr.BUBBLE}
        popped[:] = before - now
        return bool(popped)

    if not wait_until(check, 1.5):
        raise BridgeError("the shell did not pop a bubble")
    return {"window": hypr.get_window(popped[0])}


def workspace_selector(workspace):
    import re

    text = str(workspace).strip()
    if re.fullmatch(r"[1-9]\d{0,8}|(name|special):[\w.-]+|special", text):
        return text
    raise BridgeError(f"invalid workspace: {workspace}", hint="use a number, name:NAME or special:NAME")


def move_space(address, workspace):
    target = workspace_selector(workspace)
    return _apply(address, hypr.RESTORE + f"run(hl.dsp.window.move({{ workspace = {hypr.quote(target)}, window = win, follow = false }})); ")


def pair(first, second):
    """Launches two apps side by side as half-width columns"""
    from . import apps

    opened = []
    for app in (first, second):
        launched = apps.launch(app, rules={"tile": True}, wait=8)
        if not launched["windows"]:
            raise BridgeError(f"{app} did not open a window in time", opened=opened)
        opened.append(launched["windows"][0])
    for w in opened:
        halve = 'if type(w.layout) == "table" and w.layout.column then run(hl.dsp.layout("colresize 0.5")) end; '
        hypr.window_lua(w["address"], hypr.TILE + hypr.FOCUS + halve)
    return {"windows": [hypr.get_window(w["address"]) for w in opened]}


def wait_until(condition, seconds, step=0.05):
    import time

    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(step)
    return True
