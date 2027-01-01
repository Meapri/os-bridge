"""os-bridge-mcp: the same actions as an MCP server (JSON-RPC 2.0, one message per line on stdio)."""

import json
import os
import sys

from . import VERSION, audit
from .consts import SURFACE_NAMES
from .core import BridgeError, ensure_session_env


def _mod(name):
    return __import__(f"{__package__}.{name}", fromlist=[name])

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_IMAGE = 5 * 1024 * 1024
INSTRUCTIONS = (
    "Operates the user's live Linux desktop (Hyprland). Positions are global logical pixels everywhere: window boxes, accessibility boxes and "
    "pointer commands. Start with os_state_snapshot. Prefer os_a11y_* over screenshots and pointer input when the app supports it. Do your own work "
    "in an agent space (os_agent_space: alloc, then launch), which never takes the user's focus; pointer and keyboard input go to what is visible "
    "and focused, so they share the user's own mouse and keyboard. Run os_config_snapshot before changing desktop configuration."
)

STR, INT, NUM, BOOL = ({"type": t} for t in ("string", "integer", "number", "boolean"))


def enum(*values, **more):
    return {"type": "string", "enum": list(values), **more}


def doc(kind, description, **more):
    return {**kind, "description": description, **more}


ADDRESS = doc(STR, 'Window address such as "0x55d0c8a1b2c0", or "active"')
APP = doc(STR, "App name, window class or title, or part of it. A window address picks exactly one window: use it when the user may have the same app open.")

TOOLS = {}


def tool(name, description, properties=None, required=(), read_only=False, destructive=False):
    def register(fn):
        TOOLS[name] = {
            "fn": fn,
            "spec": {
                "name": name,
                "description": description,
                "inputSchema": {"type": "object", "properties": properties or {}, "required": list(required), "additionalProperties": False},
                "annotations": {"readOnlyHint": read_only, "destructiveHint": destructive, "openWorldHint": False},
            },
        }
        return fn

    return register


def need(args, action, *names):
    """The arguments an action cannot do without, in order"""
    missing = [n for n in names if args.get(n) is None]
    if missing:
        raise BridgeError(f"{action} needs {' and '.join(missing)}")
    return [args[n] for n in names]


def pick(args, *names):
    return {n: args[n] for n in names if args.get(n) is not None}


@tool("os_state_snapshot", "The desktop at a glance: monitors, focused workspace, all windows grouped by tier (big_canvas = tiled, middle_floating, little_bubble = parked, agent_spaces = workspaces 90-99), bar, theme, input method, volume, brightness, wifi, battery, power profile.", read_only=True)
def _(args):
    return _mod("state").snapshot()


@tool("os_context_read", "What the user is working on: active window, selected text, clipboard text and focused workspace.",
      {"max_chars": doc(INT, "Cut each text after this many characters (default 20000)", minimum=1)}, read_only=True)
def _(args):
    return _mod("context").read(**args)


@tool("os_screen_capture", "Screenshot of the whole desktop, a region or one window (also when it is covered or on a hidden workspace). Returns the image and its file path. With the default scale of 1, image pixel + origin = pointer position.",
      {"window": doc(STR, "Window address"), "region": doc({"type": "array", "items": NUM, "minItems": 4, "maxItems": 4}, "[x, y, width, height] in logical pixels"),
       "scale": doc(NUM, "Image pixels per logical pixel (default 1); raise it to read small text", minimum=0.1, maximum=4),
       "output": doc(STR, "Where to save the PNG (default: a new file in /tmp)"),
       "include_image": doc(BOOL, "Return the image itself, not only its path (default true)")}, read_only=True)
def _(args):
    include = args.pop("include_image", True)
    return {**_mod("screen").capture(**{"scale": 1, **args}), "_image": include}


@tool("os_a11y_tree", "Interface elements of running apps from the accessibility tree: role, name, text, states, box [x, y, w, h] and actions, in reading order with their depth. Cheaper and more exact than a screenshot. Name an app to keep it short.",
      {"app": APP, "max_depth": doc(INT, "Default 6", minimum=0), "limit": doc(INT, "Most elements to return (default 120)", minimum=1, maximum=2000)}, read_only=True)
def _(args):
    return _mod("a11y").tree(**args)


@tool("os_a11y_find", "Finds interface elements by name, text or role, best match first.",
      {"query": STR, "app": APP, "limit": doc(INT, "Default 20", minimum=1, maximum=500)}, ["query"], read_only=True)
def _(args):
    return _mod("a11y").find(**args)


@tool("os_a11y_act", "Clicks, focuses or fills in the best matching interface element, without moving the pointer. Also works in agent spaces that are not on screen.",
      {"app": APP, "query": doc(STR, "Name, text or role of the element"), "action": enum("click", "focus", "set-text", description="Default click"), "text": doc(STR, "New content for set-text")}, ["app", "query"])
def _(args):
    return _mod("a11y").act(**args)


@tool("os_window_action",
      "Arranges windows. list; focus; close; float (centered above the canvas); dock (tile on the canvas); width (column width, needs value); bubble (park at the screen edge); pop-bubble (bring the last parked one back); move-space (send to a workspace without following, needs workspace); pair (launch two apps side by side, needs apps).",
      {"action": enum("list", "focus", "close", "float", "dock", "width", "bubble", "pop-bubble", "move-space", "pair"), "address": ADDRESS,
       "value": enum("0.5", "0.75", "1.0", "cycle", description="Column width as a share of the screen, for width"),
       "workspace": doc(STR, "Workspace number or name:NAME, for move-space"),
       "apps": doc({"type": "array", "items": STR, "minItems": 2, "maxItems": 2}, "Two desktop ids or commands, for pair")},
      ["action"], destructive=True)
def _(args):
    windows = _mod("windows")
    action = args["action"]
    if action == "list":
        return windows.list_windows()
    if action == "pop-bubble":
        return windows.pop_bubble()
    if action == "pair":
        return windows.pair(*need(args, action, "apps")[0])
    if action == "width":
        return windows.width(*need(args, action, "value"), args.get("address", "active"))
    if action == "move-space":
        return windows.move_space(*need(args, action, "address", "workspace"))
    simple = {"focus": windows.focus, "close": windows.close, "float": windows.float_window, "dock": windows.dock, "bubble": windows.bubble}
    return simple[action](*need(args, action, "address"))


@tool("os_agent_space",
      "Workspaces 90-99, where agents run apps without disturbing the user. alloc reserves a free one; list shows their windows; launch starts a command there silently (needs workspace, command); bring shows one of your windows to the user as a floating window (needs address); cleanup closes everything in a space (needs workspace). Clean up when you are done.",
      {"action": enum("alloc", "list", "launch", "bring", "cleanup"), "workspace": doc(INT, "90 to 99", minimum=90, maximum=99),
       "command": doc(STR, "Command line or desktop id"), "address": ADDRESS}, ["action"], destructive=True)
def _(args):
    agent_space = _mod("agent_space")
    action = args["action"]
    if action == "alloc":
        return agent_space.alloc()
    if action == "list":
        return agent_space.list_spaces()
    if action == "launch":
        return agent_space.launch(*need(args, action, "workspace", "command"))
    if action == "bring":
        return agent_space.bring(*need(args, action, "address"))
    return agent_space.cleanup(*need(args, action, "workspace"))


@tool("os_app_launch", "Launches an app for the user by desktop id, name or command, or searches the installed apps. For your own work use os_agent_space instead.",
      {"action": enum("launch", "search", description="Default launch"), "app": doc(STR, "Desktop id, app name or command line"), "query": doc(STR, "For search"),
       "floating": doc(BOOL, "Open as a centered floating window"), "workspace": doc(STR, "Open silently on this workspace")})
def _(args):
    apps = _mod("apps")
    if args.get("action") == "search":
        return apps.search(*need(args, "search", "query"))
    return apps.launch(*need(args, "launch", "app"), **pick(args, "floating", "workspace"))


@tool("os_input_pointer", "Moves the user's pointer: move and drag need positions; click and scroll act where the pointer is unless x and y are given. Positions are global logical pixels.",
      {"action": enum("move", "click", "drag", "scroll"), "x": NUM, "y": NUM, "to_x": doc(NUM, "Where a drag ends"), "to_y": NUM,
       "dx": doc(NUM, "Wheel notches to the right, for scroll"), "dy": doc(NUM, "Wheel notches down, for scroll"),
       "button": enum("left", "right", "middle", description="Default left"), "double": doc(BOOL, "Double click"), "modifiers": doc(STR, 'Held meanwhile, e.g. "Ctrl+Shift"')},
      ["action"], destructive=True)
def _(args):
    inputs = _mod("inputs")
    action, mods = args["action"], args.get("modifiers")
    if action == "move":
        return inputs.move(*need(args, action, "x", "y"))
    if action == "click":
        return inputs.click(args.get("x"), args.get("y"), mods=mods, **pick(args, "button", "double"))
    if action == "drag":
        return inputs.drag(*need(args, action, "x", "y", "to_x", "to_y"), mods=mods, **pick(args, "button"))
    if not args.get("dx") and not args.get("dy"):
        raise BridgeError("scroll needs dx or dy")
    return inputs.scroll(args.get("dx", 0), args.get("dy", 0), args.get("x"), args.get("y"), mods=mods)


@tool("os_input_keyboard", "Keyboard input for the focused window. type: text in any language (Korean, emoji and so on are pasted through the clipboard, which is restored afterwards); key: shortcuts such as Return, Ctrl+c or Super+Space, several separated by spaces; clipboard-set: copy text without pasting; ime: switch the Korean input method.",
      {"action": enum("type", "key", "clipboard-set", "ime"), "text": doc(STR, "For type and clipboard-set"), "keys": doc(STR, 'For key, e.g. "Ctrl+a Delete"'),
       "repeat": doc(INT, "Press the keys this many times", minimum=1, maximum=1000), "mode": enum("hangul", "en", "toggle", description="For ime")},
      ["action"], destructive=True)
def _(args):
    inputs = _mod("inputs")
    action = args["action"]
    if action == "type":
        return inputs.type_text(*need(args, action, "text"))
    if action == "key":
        return inputs.key(*need(args, action, "keys"), **pick(args, "repeat"))
    if action == "clipboard-set":
        return inputs.clipboard_set(*need(args, action, "text"))
    return inputs.ime(*need(args, action, "mode"))


@tool("os_system_control", "Changes a system setting: theme (light, dark, toggle); volume and brightness (percent); volume-delta and brightness-delta (percent, may be negative); mute (on, off, toggle); bar-edge (bottom, top, left, right); bar-autohide (on, off); power-profile (power-saver, balanced, performance).",
      {"setting": enum("theme", "volume", "volume-delta", "mute", "brightness", "brightness-delta", "bar-edge", "bar-autohide", "power-profile"),
       "value": doc({"type": ["string", "number"]}, "New value, see the tool description")}, ["setting", "value"])
def _(args):
    system = _mod("system")
    setting, value = args["setting"], args["value"]
    return {
        "theme": lambda: system.theme(value),
        "volume": lambda: system.volume("set", value),
        "volume-delta": lambda: system.volume("delta", value),
        "mute": lambda: system.volume("mute", value),
        "brightness": lambda: system.brightness("set", value),
        "brightness-delta": lambda: system.brightness("delta", value),
        "bar-edge": lambda: system.bar("edge", value),
        "bar-autohide": lambda: system.bar("autohide", value),
        "power-profile": lambda: system.power_profile(value),
    }[setting]()


@tool("os_ui_control", "Talks to the user through the desktop shell: notify (needs title), open one of its surfaces (needs target), or peek-bar to reveal the hidden bar for a moment (fails if this version of os-shell cannot).",
      {"action": enum("notify", "open", "peek-bar"), "title": STR, "body": STR, "target": enum(*SURFACE_NAMES)}, ["action"])
def _(args):
    ui = _mod("ui")
    action = args["action"]
    if action == "notify":
        return ui.notify(*need(args, action, "title"), args.get("body", ""))
    if action == "open":
        return ui.open_surface(*need(args, action, "target"))
    return ui.peek_bar()


@tool("os_config_snapshot", "Backups of the desktop configuration (Hyprland, os-agent). create before you change it; list; rollback restores one (needs id) and backs up the current state first.",
      {"action": enum("create", "list", "rollback"), "label": doc(STR, "Short name for create"), "id": doc(STR, "For rollback")}, ["action"], destructive=True)
def _(args):
    snapshots = _mod("snapshots")
    if args["action"] == "create":
        return snapshots.create(args.get("label"))
    if args["action"] == "list":
        return snapshots.list_snapshots()
    return snapshots.rollback(*need(args, "rollback", "id"))


# ---- argument checks: the part of JSON Schema that the tools above use --------------------------

TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}


def problem(value, schema, where="arguments"):
    """What is wrong with the value, or None"""
    allowed = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
    # In Python True is an int, in JSON it is not a number
    if not any(isinstance(value, TYPES[t]) and (t == "boolean") == isinstance(value, bool) for t in allowed):
        return f"{where} must be {' or '.join(allowed)}"
    if "enum" in schema and value not in schema["enum"]:
        return f"{where} must be one of {', '.join(schema['enum'])}"
    if "minimum" in schema and value < schema["minimum"]:
        return f"{where} must be at least {schema['minimum']}"
    if "maximum" in schema and value > schema["maximum"]:
        return f"{where} must be at most {schema['maximum']}"
    if isinstance(value, list):
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", len(value)):
            return f"{where} must have {schema['minItems']} items"
        return next(filter(None, (problem(v, schema["items"], f"{where}[{i}]") for i, v in enumerate(value))), None)
    if isinstance(value, dict):
        properties = schema["properties"]
        missing = [n for n in schema["required"] if n not in value]
        unknown = [n for n in value if n not in properties]
        if missing or unknown:
            return f"missing argument: {missing[0]}" if missing else f"unknown argument: {unknown[0]}"
        return next(filter(None, (problem(v, properties[k], k) for k, v in value.items())), None)
    return None


# ---- protocol -----------------------------------------------------------------------------------


class RpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def call_tool(params):
    name = params.get("name")
    if not isinstance(name, str) or name not in TOOLS:
        raise RpcError(-32602, f"Unknown tool: {name}")
    entry = TOOLS[name]
    args = params.get("arguments")
    args = {} if args is None else args

    def execute():
        wrong = problem(args, entry["spec"]["inputSchema"])
        if wrong:
            raise BridgeError(wrong)
        return entry["fn"](dict(args))

    result = audit.perform("mcp", name, args, execute)
    content = []
    if result.pop("_image", False):
        if os.path.getsize(result["path"]) <= MAX_IMAGE:
            import base64

            with open(result["path"], "rb") as f:
                content.append({"type": "image", "mimeType": "image/png", "data": base64.b64encode(f.read()).decode()})
        else:
            result["note"] = "the image is too large to include; lower the scale or capture a region"
    content.append({"type": "text", "text": json.dumps(result, ensure_ascii=False, separators=(",", ":"))})
    return {"content": content, "isError": not result["ok"]}


def initialize(params):
    asked = params.get("protocolVersion")
    return {
        "protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
        "capabilities": {"tools": {}},
        "serverInfo": {"name": "os-bridge", "title": "OS Bridge", "version": VERSION},
        "instructions": INSTRUCTIONS,
    }


METHODS = {
    "initialize": initialize,
    "ping": lambda params: {},
    "tools/list": lambda params: {"tools": [t["spec"] for t in TOOLS.values()]},
    "tools/call": call_tool,
}


def handle(message):
    """The response to one message, or None for notifications and responses"""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    if "id" not in message or "method" not in message:
        return None
    reply = {"jsonrpc": "2.0", "id": message["id"]}
    params = message.get("params") or {}
    try:
        method = METHODS.get(message["method"])
        if not method:
            raise RpcError(-32601, f"Method not found: {message['method']}")
        if not isinstance(params, dict):
            raise RpcError(-32602, "params must be an object")
        reply["result"] = method(params)
    except RpcError as e:
        reply["error"] = {"code": e.code, "message": str(e)}
    except Exception as e:
        print(f"os-bridge-mcp: {type(e).__name__}: {e}", file=sys.stderr)
        reply["error"] = {"code": -32603, "message": f"Internal error: {type(e).__name__}"}
    return reply


def main():
    os.umask(0o077)
    ensure_session_env()
    # Only protocol messages may reach stdout: keep it for ourselves and point fd 1 at stderr
    # JSON can spell half a surrogate pair, which has no UTF-8 form; one in an echoed argument must not end the server
    out = os.fdopen(os.dup(1), "w", encoding="utf-8", errors="replace", newline="\n")
    os.dup2(2, 1)
    for line in sys.stdin.buffer:
        if not line.strip():
            continue
        try:
            reply = handle(json.loads(line))
        except (ValueError, RecursionError):
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        if reply is not None:
            try:
                out.write(json.dumps(reply, ensure_ascii=False) + "\n")
                out.flush()
            except BrokenPipeError:
                break  # the client is gone
    return 0
