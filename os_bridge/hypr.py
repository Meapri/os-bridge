"""Hyprland access. The compositor runs a Lua config, so every command goes through `hyprctl eval`:
the classic `hyprctl dispatch NAME ARGS` strings are Lua syntax errors there."""

import json
import os

from .core import BridgeError, run

AGENT_SPACES = range(90, 100)
BUBBLE = "special:bubble"
TIERS = ("big_canvas", "middle_floating", "little_bubble", "agent_spaces")

# Lua steps for window_lua(): `w` is the window, `win` its selector, `run` dispatches and fails
# loudly, `try` dispatches and ignores a refusal. They mirror the desktop shell's own window moves.
RESTORE = (  # fullscreen and pinned windows refuse to be moved, resized or tiled
    "if (w.fullscreen or 0) ~= 0 then "
    'run(hl.dsp.window.fullscreen_state({ internal = 0, client = 0, action = "set", window = win })) end; '
    'if w.pinned then run(hl.dsp.window.pin({ action = "off", window = win })) end; '
)
MINI = RESTORE + (  # centered floating mini-window, 64% x 70% of the monitor
    'if not w.floating then run(hl.dsp.window.float({ action = "on", window = win })) end; '
    "local m = hl.get_active_monitor() or w.monitor; "
    "local mw, mh = m.width / m.scale, m.height / m.scale; "
    "if m.transform % 2 == 1 then mw, mh = mh, mw end; "
    "try(hl.dsp.window.resize({ x = math.floor(mw * 0.64), y = math.floor(mh * 0.70), window = win })); "
    "try(hl.dsp.window.center({ window = win })); "
)
TILE = RESTORE + 'if w.floating then run(hl.dsp.window.float({ action = "off", window = win })) end; '
BRING_HERE = (
    'run(hl.dsp.window.move({ workspace = hl.get_active_workspace() or "1", window = win, follow = false })); '
    "local sp = hl.get_active_special_workspace(); "
    'if sp then try(hl.dsp.workspace.toggle_special((sp.name:gsub("^special:", "")))) end; '
)
FRONT = (  # bring_to_top only ever raises the focused window
    'try(hl.dsp.window.alter_zorder({ mode = "top", window = win })); '
    "run(hl.dsp.focus({ window = win })); "
)
FOCUS = "if not w.active then run(hl.dsp.focus({ window = win })) end; "

PRELUDE = (
    'local function fail(m) error(tostring(m or "Hyprland refused"), 0) end; '
    'local function run(d) local r = hl.dispatch(d); if type(r) == "table" and r.ok == false then fail(r.error) end end; '
    "local function try(d) hl.dispatch(d) end; "
)


def _socket_send(message, timeout=5.0):
    """Talks directly to Hyprland's UNIX socket; returns None to fall back to hyprctl when that is not
    possible. Once the message is out there is no falling back: Hyprland may run it late, and sending
    it again would launch the app or flip the toggle twice."""
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if not runtime or not sig or "/" in sig:
        return None
    path = f"{runtime}/hypr/{sig}/.socket.sock"
    if not os.path.exists(path):
        return None
    import socket

    data = message.encode("utf-8", "replace")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        try:
            s.connect(path)
        except OSError:
            return None
        try:
            s.sendall(data)
            chunks = []
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        except TimeoutError:
            raise BridgeError(f"Hyprland did not answer within {timeout:g}s", hint="it may still carry out the command; look at the state before you repeat it") from None
        except OSError as e:
            raise BridgeError(f"lost the connection to Hyprland: {e}") from None
    return b"".join(chunks).decode("utf-8", "replace")


def query(*what):
    out = _socket_send("j/" + " ".join(what))
    if out is None:
        out = run(["hyprctl", "-j", *what])
    try:
        return json.loads(out)
    except ValueError:
        raise BridgeError(f"hyprctl {what[0]}: {out.strip()[:200] or 'no answer'}", hint="is Hyprland running in this session?") from None


def query_batch(*commands):
    """Runs multiple JSON queries over a single Hyprland UNIX socket connection via [[BATCH]],
    falling back to individual query() calls when the socket is unavailable."""
    if not commands:
        return []
    if len(commands) == 1:
        return [query(*commands[0])]
    out = _socket_send("[[BATCH]]" + ";".join("j/" + " ".join(c) for c in commands))
    if out is not None:
        parts = out.split("\n\n\n")
        if len(parts) == len(commands):
            try:
                return [json.loads(p) for p in parts]
            except ValueError:
                pass
    return [query(*c) for c in commands]


def quote(text):
    """A Lua string literal"""
    body = "".join(c if c.isprintable() and c not in '"\\' else "".join(f"\\{b:03d}" for b in c.encode("utf-8", "replace")) for c in str(text))
    return f'"{body}"'


def evaluate(code):
    payload = PRELUDE + code
    out = _socket_send("/eval " + payload)
    if out is None:
        out = run(["hyprctl", "eval", payload], check=False)
    out = out.strip()
    if out != "ok":
        import re

        message = re.sub(r"^error: (\[string .*?\]:\d+: )?", "", out, flags=re.S)
        raise BridgeError(message or "hyprctl eval gave no answer")


_HEX = frozenset("0123456789abcdef")


def normalize(address):
    """"active" or a hex address -> 0x..., the only thing that is ever put into a window selector"""
    text = str(address or "active").strip().lower()
    if text == "active":
        active = query("activewindow")
        if not active.get("address"):
            raise BridgeError("no window is focused")
        return active["address"]
    raw = text.removeprefix("0x")
    if not (1 <= len(raw) <= 16 and all(c in _HEX for c in raw)):
        raise BridgeError(f"invalid window address: {address}", hint='use an address from `os-ctl window list`, or "active"')
    return "0x" + raw


def window_lua(address, steps):
    evaluate(f'local win = {quote("address:" + address)}; local w = hl.get_window(win); if not w then fail("window not found: {address}") end; {steps}')


def is_agent_space(client):
    return client["workspace"].get("id") in AGENT_SPACES  # named and special workspaces have no id


def tier(client):
    if is_agent_space(client):
        return "agent_spaces"
    if client["workspace"]["name"] == BUBBLE:
        return "little_bubble"
    return "middle_floating" if client["floating"] else "big_canvas"


def describe(client, active=None):
    return {
        "address": client["address"],
        "class": client["class"],
        "title": client["title"],
        "tier": tier(client),
        "workspace": client["workspace"]["name"],
        "box": [*client["at"], *client["size"]],
        "focused": client["address"] == active,
        "fullscreen": bool(client.get("fullscreen")),
        "pid": client["pid"],
    }


def clients():
    return [c for c in query("clients") if c.get("mapped", True)]


def active_address():
    return query("activewindow").get("address")


def windows():
    raw_clients, active = query_batch(("clients",), ("activewindow",))
    active_addr = active.get("address")
    return [describe(c, active_addr) for c in raw_clients if c.get("mapped", True)]


def get_client(address):
    client = next((c for c in clients() if c["address"] == address), None)
    if not client:
        raise BridgeError(f"window not found: {address}", hint="list windows with `os-ctl window list`")
    return client


def get_window(address):
    raw_clients, active = query_batch(("clients",), ("activewindow",))
    client = next((c for c in raw_clients if c.get("mapped", True) and c["address"] == address), None)
    if not client:
        raise BridgeError(f"window not found: {address}", hint="list windows with `os-ctl window list`")
    return describe(client, active.get("address"))


def visible_workspaces():
    """Addresses of the workspaces shown on some monitor right now"""
    return {m[k]["address"] for m in query("monitors") for k in ("activeWorkspace", "specialWorkspace")}


def format_monitors(monitors):
    result = []
    for m in monitors:
        w, h = m["width"] / m["scale"], m["height"] / m["scale"]
        if m["transform"] % 2:
            w, h = h, w
        result.append(
            {
                "name": m["name"],
                "box": [m["x"], m["y"], round(w), round(h)],
                "pixels": [m["width"], m["height"]],
                "scale": m["scale"],
                "focused": m["focused"],
                "workspace": m["activeWorkspace"]["name"],
                "specialWorkspace": m["specialWorkspace"]["name"] or None,
            }
        )
    return result


def logical_monitors():
    return format_monitors(query("monitors"))
