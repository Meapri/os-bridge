"""os-ctl: the command line. Prints one JSON object; exits with 0 when it says "ok": true."""

import os
import sys

from . import VERSION
from .consts import PROFILES, SURFACE_NAMES

DOMAIN_COMMANDS = {
    "state": ("snapshot",),
    "screen": ("capture",),
    "context": ("read",),
    "a11y": ("tree", "find", "act", "status"),
    "window": ("list", "focus", "close", "float", "dock", "width", "bubble", "pop-bubble", "move-space", "pair"),
    "agent-space": ("alloc", "list", "launch", "bring", "cleanup"),
    "input": ("move", "click", "drag", "scroll", "key", "type", "clipboard-set", "ime"),
    "app": ("launch", "search"),
    "system": ("theme", "volume", "brightness", "bar", "power-profile", "snapshot", "snapshots", "rollback"),
    "ui": ("notify", "open", "peek-bar"),
    "audit": (),
}

# Zero-arg commands that can bypass argparse completely when invoked with no extra arguments.
_FAST_ZERO_ARG = {
    ("state", "snapshot"): ("state", "snapshot"),
    ("a11y", "status"): ("a11y", "status"),
    ("window", "list"): ("windows", "list_windows"),
    ("window", "pop-bubble"): ("windows", "pop_bubble"),
    ("agent-space", "alloc"): ("agent_space", "alloc"),
    ("agent-space", "list"): ("agent_space", "list_spaces"),
    ("system", "snapshots"): ("snapshots", "list_snapshots"),
    ("ui", "peek-bar"): ("ui", "peek_bar"),
}

_FAST_WINDOW_ADDR = {
    "focus": "focus",
    "close": "close",
    "float": "float_window",
    "dock": "dock",
    "bubble": "bubble",
}


def _load(mod_name, fn_name):
    module = __import__(f"{__package__}.{mod_name}", fromlist=[fn_name])
    return getattr(module, fn_name)


def _no_flag(arg):
    return not arg.startswith("-")


def _fast_parse(args):
    """Handles common hotkey/script invocations without importing argparse (~25-40 ms faster).
    Falls back to argparse on -h/--help or any unknown/complex flag combinations."""
    n = len(args)
    if not n or "-h" in args or "--help" in args:
        return None
    if n == 1:
        if args[0] == "audit":
            return "audit", ("audit", "tail"), {"lines": 30}
        return None
    d, c = args[0], args[1]
    if n == 2:
        hit = _FAST_ZERO_ARG.get((d, c))
        if hit:
            return f"{d}.{c}", hit, {}
        if d == "context" and c == "read":
            return "context.read", ("context", "read"), {"max_chars": 20000}
        if d == "screen" and c == "capture":
            return "screen.capture", ("screen", "capture"), {"output": None, "window": None, "region": None, "scale": None}
        if d == "system" and c == "snapshot":
            return "system.snapshot", ("snapshots", "create"), {"label": None}
        if d == "input" and c == "click":
            return "input.click", ("inputs", "click"), {"x": None, "y": None, "button": "left", "double": False, "mods": None}
        return None

    val = args[2]
    if n == 3:
        if d == "audit" and c == "--lines":
            try:
                return "audit", ("audit", "tail"), {"lines": int(val)}
            except ValueError:
                return None
        if d == "ui" and c == "open" and val in SURFACE_NAMES:
            return "ui.open", ("ui", "open_surface"), {"target": val}
        if d == "ui" and c == "notify" and _no_flag(val):
            return "ui.notify", ("ui", "notify"), {"title": val, "body": ""}
        if d == "window" and c in _FAST_WINDOW_ADDR and _no_flag(val):
            return f"window.{c}", ("windows", _FAST_WINDOW_ADDR[c]), {"address": val}
        if d == "window" and c == "width" and _no_flag(val):
            return "window.width", ("windows", "width"), {"value": val, "address": "active"}
        if d == "system" and c == "theme" and val in ("light", "dark", "toggle"):
            return "system.theme", ("system", "theme"), {"mode": val}
        if d == "system" and c == "power-profile" and val in PROFILES:
            return "system.power-profile", ("system", "power_profile"), {"profile": val}
        if d == "system" and c == "volume" and val == "mute":
            return "system.volume", ("system", "volume"), {"action": "mute", "value": None}
        if d == "system" and c == "snapshot" and _no_flag(val):
            return "system.snapshot", ("snapshots", "create"), {"label": val}
        if d == "system" and c == "rollback" and _no_flag(val):
            return "system.rollback", ("snapshots", "rollback"), {"snapshot_id": val}
        if d == "input" and c == "ime" and val in ("hangul", "en", "toggle"):
            return "input.ime", ("inputs", "ime"), {"mode": val}
        if d == "input" and c == "type" and _no_flag(val):
            return "input.type", ("inputs", "type_text"), {"text": val, "method": "auto"}
        if d == "input" and c == "clipboard-set" and _no_flag(val):
            return "input.clipboard-set", ("inputs", "clipboard_set"), {"text": val}
        if d == "input" and c == "key" and _no_flag(val):
            return "input.key", ("inputs", "key"), {"combos": [val], "repeat": 1, "hold": 0}
        if d == "agent-space" and c == "bring" and _no_flag(val):
            return "agent-space.bring", ("agent_space", "bring"), {"address": val}
        if d == "agent-space" and c == "cleanup" and _no_flag(val):
            return "agent-space.cleanup", ("agent_space", "cleanup"), {"workspace": val}
        if d == "app" and c == "search" and _no_flag(val):
            return "app.search", ("apps", "search"), {"query": val, "limit": 10}
        return None

    val2 = args[3]
    if n == 4:
        if d == "system" and c == "volume" and val in ("set", "delta", "mute"):
            if val != "delta" and not _no_flag(val2):
                return None
            # For negative delta values like "-5", argparse accepts numeric negative values
            if not _no_flag(val2):
                try:
                    float(val2.rstrip("%"))
                except ValueError:
                    return None
            return "system.volume", ("system", "volume"), {"action": val, "value": val2}
        if d == "system" and c == "brightness" and val in ("set", "delta"):
            if not _no_flag(val2):
                try:
                    float(val2.rstrip("%"))
                except ValueError:
                    return None
            return "system.brightness", ("system", "brightness"), {"action": val, "value": val2}
        if d == "system" and c == "bar" and val in ("edge", "autohide") and _no_flag(val2):
            return "system.bar", ("system", "bar"), {"setting": val, "value": val2}
        if d == "ui" and c == "notify" and _no_flag(val) and _no_flag(val2):
            return "ui.notify", ("ui", "notify"), {"title": val, "body": val2}
        if d == "window" and c == "width" and _no_flag(val) and _no_flag(val2):
            return "window.width", ("windows", "width"), {"value": val, "address": val2}
        if d == "window" and c == "move-space" and _no_flag(val) and _no_flag(val2):
            return "window.move-space", ("windows", "move_space"), {"address": val, "workspace": val2}
        if d == "window" and c == "pair" and _no_flag(val) and _no_flag(val2):
            return "window.pair", ("windows", "pair"), {"first": val, "second": val2}
        if d == "context" and c == "read" and val == "--max-chars":
            try:
                return "context.read", ("context", "read"), {"max_chars": int(val2)}
            except ValueError:
                return None
        if d == "screen" and c == "capture" and val == "--output" and _no_flag(val2):
            return "screen.capture", ("screen", "capture"), {"output": val2, "window": None, "region": None, "scale": None}
        if d == "input" and c == "move":
            try:
                return "input.move", ("inputs", "move"), {"x": float(val), "y": float(val2)}
            except ValueError:
                return None
        if d == "input" and c == "click":
            try:
                return "input.click", ("inputs", "click"), {"x": float(val), "y": float(val2), "button": "left", "double": False, "mods": None}
            except ValueError:
                return None
        return None

    if d == "input" and c == "key" and all(_no_flag(a) for a in args[2:]):
        return "input.key", ("inputs", "key"), {"combos": args[2:], "repeat": 1, "hold": 0}
    return None


def build_parser(only_domain=None, only_command=None):
    import argparse

    parser = argparse.ArgumentParser(prog="os-ctl", description="See and operate the desktop. Every command prints JSON and is recorded in the audit log.")
    parser.add_argument("--version", action="version", version=f"os-ctl {VERSION}")
    domains = parser.add_subparsers(dest="domain", required=True, metavar="DOMAIN")

    def domain(name, help):
        if only_domain is not None and only_domain != name:
            return lambda *a, **kw: None
        group = domains.add_parser(name, help=help, description=help).add_subparsers(dest="command", required=True, metavar="COMMAND")

        def command(cname, chelp, target, *arguments):
            if only_command is not None and only_command != cname:
                return
            p = group.add_parser(cname, help=chelp, description=chelp)
            for flags, options in arguments:
                p.add_argument(*flags, **options)
            p.set_defaults(target=target)

        return command

    def arg(*flags, **options):
        return flags, options

    address = arg("address", help='window address from `window list`, or "active"')
    mods = arg("--mods", metavar="Ctrl+Shift", help="hold these modifiers meanwhile")
    button = arg("--button", choices=("left", "right", "middle"), default="left")

    c = domain("state", "the desktop at a glance")
    c("snapshot", "monitors, workspaces, windows by tier, bar, theme, sound, network and power", ("state", "snapshot"))

    c = domain("screen", "screenshots")
    c("capture", "save a PNG; origin + pixel / scale is the position for `input` commands", ("screen", "capture"),
      arg("--output", metavar="PATH"),
      arg("--window", metavar="ADDR", help="one window, even if it is covered or on a hidden workspace"),
      arg("--region", metavar="X,Y,W,H", help="logical pixels"),
      arg("--scale", type=float, metavar="N", help="image pixels per logical pixel; 1 makes image and pointer positions equal"))

    c = domain("context", "what the user is working on")
    c("read", "active window, selected text and clipboard", ("context", "read"),
      arg("--max-chars", type=int, default=20000, metavar="N"))

    c = domain("a11y", "read and operate apps through their accessibility tree")
    c("tree", "the interface elements of the running apps", ("a11y", "tree"),
      arg("--app", metavar="NAME", help="app name, window class, title or address"), arg("--max-depth", type=int, default=6, metavar="N"), arg("--limit", type=int, default=120, metavar="N"))
    c("find", "elements whose name, text or role matches", ("a11y", "find"),
      arg("query"), arg("--app", metavar="NAME", help="app name, window class, title or address"), arg("--limit", type=int, default=20, metavar="N"))
    c("act", "operate the best match without moving the pointer", ("a11y", "act"),
      arg("app", help="app name, window class, title or address"), arg("query"), arg("--action", choices=("click", "focus", "set-text"), default="click"), arg("--text"))
    c("status", "check the accessibility bus", ("a11y", "status"))

    c = domain("window", "arrange windows")
    c("list", "all windows", ("windows", "list_windows"))
    c("focus", "focus a window, switching workspace if needed", ("windows", "focus"), address)
    c("close", "ask a window to close", ("windows", "close"), address)
    c("float", "turn it into a centered floating window", ("windows", "float_window"), address)
    c("dock", "tile it on the canvas", ("windows", "dock"), address)
    c("width", "column width on the canvas", ("windows", "width"),
      arg("value", metavar="0.5|0.75|1.0|cycle"), arg("address", nargs="?", default="active"))
    c("bubble", "park it at the screen edge", ("windows", "bubble"), address)
    c("pop-bubble", "bring the last parked window back", ("windows", "pop_bubble"))
    c("move-space", "send it to a workspace without following", ("windows", "move_space"), address, arg("workspace"))
    c("pair", "launch two apps side by side", ("windows", "pair"), arg("first", metavar="appA"), arg("second", metavar="appB"))

    c = domain("agent-space", "workspaces 90-99, where agents work without disturbing the user")
    space = arg("workspace", metavar="WS", help="90 to 99")
    c("alloc", "reserve the first free agent space", ("agent_space", "alloc"))
    c("list", "windows in agent spaces", ("agent_space", "list_spaces"))
    c("launch", "start an app there; the user's focus stays put", ("agent_space", "launch"), space,
      arg("command_line", nargs=argparse.REMAINDER, metavar="CMD..."))
    c("bring", "show an agent's window to the user, floating", ("agent_space", "bring"), address)
    c("cleanup", "close every window in the space", ("agent_space", "cleanup"), space)

    c = domain("input", "pointer, keyboard, clipboard and input method")
    xy = [arg(n, type=float) for n in ("x", "y")]
    optional_xy = [arg(n, type=float, nargs="?") for n in ("x", "y")]
    c("move", "move the pointer (global logical pixels)", ("inputs", "move"), *xy)
    c("click", "click, there or where the pointer is", ("inputs", "click"), *optional_xy, button, arg("--double", action="store_true"), mods)
    c("drag", "press, travel, release", ("inputs", "drag"), *(arg(n, type=float) for n in ("x1", "y1", "x2", "y2")), button, arg("--steps", type=int, default=12), mods)
    c("scroll", "wheel notches; positive DY scrolls down", ("inputs", "scroll"), arg("dx", type=float), arg("dy", type=float), *optional_xy, mods)
    c("key", "press keys, e.g. Return, Ctrl+c, Super+Space", ("inputs", "key"),
      arg("combos", nargs="+", metavar="COMBO"), arg("--repeat", type=int, default=1), arg("--hold", type=int, default=0, metavar="MS"))
    c("type", "type text in any language (-- before text starting with a dash)", ("inputs", "type_text"),
      arg("text"), arg("--method", choices=("auto", "keys", "paste"), default="auto", help="auto: keys for ASCII, clipboard paste for the rest"))
    c("clipboard-set", "copy text", ("inputs", "clipboard_set"), arg("text"))
    c("ime", "switch the input method", ("inputs", "ime"), arg("mode", choices=("hangul", "en", "toggle")))

    c = domain("app", "find and launch apps")
    c("launch", "launch a desktop id or a command", ("apps", "launch"),
      arg("--floating", action="store_true"), arg("--workspace", metavar="WS", help="open it there silently"),
      arg("app", nargs=argparse.REMAINDER, metavar="CMD-OR-DESKTOP-ID"))
    c("search", "search installed apps", ("apps", "search"), arg("query"), arg("--limit", type=int, default=10))

    c = domain("system", "settings and configuration backups")
    c("theme", "light or dark", ("system", "theme"), arg("mode", choices=("light", "dark", "toggle")))
    c("volume", "set PERCENT | delta PERCENT | mute [on|off|toggle]", ("system", "volume"), arg("action", choices=("set", "delta", "mute")), arg("value", nargs="?"))
    c("brightness", "set PERCENT | delta PERCENT", ("system", "brightness"), arg("action", choices=("set", "delta")), arg("value"))
    c("bar", "edge bottom|top|left|right, or autohide on|off", ("system", "bar"), arg("setting", choices=("edge", "autohide")), arg("value"))
    c("power-profile", "power profile", ("system", "power_profile"), arg("profile", choices=PROFILES))
    c("snapshot", "back up the Hyprland and agent configuration", ("snapshots", "create"), arg("label", nargs="?"))
    c("snapshots", "list the backups", ("snapshots", "list_snapshots"))
    c("rollback", "restore a backup; the current state is backed up first", ("snapshots", "rollback"), arg("snapshot_id", metavar="snapshot-id"))

    c = domain("ui", "talk to the user through the desktop shell")
    c("notify", "show a notification", ("ui", "notify"), arg("title"), arg("body", nargs="?", default=""))
    c("open", "open a part of the shell", ("ui", "open_surface"), arg("target", choices=SURFACE_NAMES))
    c("peek-bar", "reveal the hidden bar for a moment, if this os-shell can", ("ui", "peek_bar"))

    if only_domain is None or only_domain == "audit":
        p = domains.add_parser("audit", help="recent actions of all agents", description="recent actions of all agents")
        p.add_argument("--lines", type=int, default=30)
        p.set_defaults(target=("audit", "tail"), command=None)
    return parser


def main(argv=None):
    os.umask(0o077)  # screenshots, snapshots and logs are nobody else's business
    args = sys.argv[1:] if argv is None else list(argv)
    if args == ["--version"]:
        print(f"os-ctl {VERSION}")
        return 0

    fast = _fast_parse(args)
    if fast is not None:
        action, target, values = fast
    else:
        only_domain = args[0] if args and args[0] in DOMAIN_COMMANDS else None
        only_command = args[1] if only_domain and len(args) >= 2 and args[1] in DOMAIN_COMMANDS[only_domain] else None
        parser = build_parser(only_domain=only_domain, only_command=only_command)
        values = vars(parser.parse_args(args))
        target = values.pop("target")
        action = ".".join(filter(None, (values.pop("domain"), values.pop("command"))))
        for name, dest in (("app", "app"), ("command_line", "command")):
            words = values.get(name)
            if isinstance(words, list):
                del values[name]
                if words[:1] == ["--"]:
                    words = words[1:]
                if not words:
                    parser.error(f"{action.replace('.', ' ')}: nothing to launch")
                values[dest] = words

    import json
    from . import audit
    from .core import ensure_session_env

    ensure_session_env()
    fn = _load(*target)
    result = audit.perform("cli", action, values, lambda: fn(**values))
    sys.stdout.reconfigure(errors="replace")  # arguments need not be valid UTF-8, and results repeat them
    try:
        print(json.dumps(result, ensure_ascii=False, indent=2 if sys.stdout.isatty() else None))
        sys.stdout.flush()
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
    return 0 if result["ok"] else 1
