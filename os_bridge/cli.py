"""os-ctl: the command line. Prints one JSON object; exits with 0 when it says "ok": true."""

import argparse
import json
import os
import sys

from . import VERSION, a11y, agent_space, apps, audit, context, inputs, screen, snapshots, state, system, ui, windows
from .core import ensure_session_env


def build_parser():
    parser = argparse.ArgumentParser(prog="os-ctl", description="See and operate the desktop. Every command prints JSON and is recorded in the audit log.")
    parser.add_argument("--version", action="version", version=f"os-ctl {VERSION}")
    domains = parser.add_subparsers(dest="domain", required=True, metavar="DOMAIN")

    def domain(name, help):
        group = domains.add_parser(name, help=help, description=help).add_subparsers(dest="command", required=True, metavar="COMMAND")

        def command(name, help, fn, *arguments):
            p = group.add_parser(name, help=help, description=help)
            for flags, options in arguments:
                p.add_argument(*flags, **options)
            p.set_defaults(fn=fn)

        return command

    def arg(*flags, **options):
        return flags, options

    address = arg("address", help='window address from `window list`, or "active"')
    mods = arg("--mods", metavar="Ctrl+Shift", help="hold these modifiers meanwhile")
    button = arg("--button", choices=("left", "right", "middle"), default="left")

    c = domain("state", "the desktop at a glance")
    c("snapshot", "monitors, workspaces, windows by tier, bar, theme, sound, network and power", state.snapshot)

    c = domain("screen", "screenshots")
    c("capture", "save a PNG; origin + pixel / scale is the position for `input` commands", screen.capture,
      arg("--output", metavar="PATH"),
      arg("--window", metavar="ADDR", help="one window, even if it is covered or on a hidden workspace"),
      arg("--region", metavar="X,Y,W,H", help="logical pixels"),
      arg("--scale", type=float, metavar="N", help="image pixels per logical pixel; 1 makes image and pointer positions equal"))

    c = domain("context", "what the user is working on")
    c("read", "active window, selected text and clipboard", context.read,
      arg("--max-chars", type=int, default=20000, metavar="N"))

    c = domain("a11y", "read and operate apps through their accessibility tree")
    c("tree", "the interface elements of the running apps", a11y.tree,
      arg("--app", metavar="NAME", help="app name, window class, title or address"), arg("--max-depth", type=int, default=6, metavar="N"), arg("--limit", type=int, default=120, metavar="N"))
    c("find", "elements whose name, text or role matches", a11y.find,
      arg("query"), arg("--app", metavar="NAME", help="app name, window class, title or address"), arg("--limit", type=int, default=20, metavar="N"))
    c("act", "operate the best match without moving the pointer", a11y.act,
      arg("app", help="app name, window class, title or address"), arg("query"), arg("--action", choices=("click", "focus", "set-text"), default="click"), arg("--text"))
    c("status", "check the accessibility bus", a11y.status)

    c = domain("window", "arrange windows")
    c("list", "all windows", windows.list_windows)
    c("focus", "focus a window, switching workspace if needed", windows.focus, address)
    c("close", "ask a window to close", windows.close, address)
    c("float", "turn it into a centered floating window", windows.float_window, address)
    c("dock", "tile it on the canvas", windows.dock, address)
    c("width", "column width on the canvas", windows.width,
      arg("value", metavar="0.5|0.75|1.0|cycle"), arg("address", nargs="?", default="active"))
    c("bubble", "park it at the screen edge", windows.bubble, address)
    c("pop-bubble", "bring the last parked window back", windows.pop_bubble)
    c("move-space", "send it to a workspace without following", windows.move_space, address, arg("workspace"))
    c("pair", "launch two apps side by side", windows.pair, arg("first", metavar="appA"), arg("second", metavar="appB"))

    c = domain("agent-space", "workspaces 90-99, where agents work without disturbing the user")
    space = arg("workspace", metavar="WS", help="90 to 99")
    c("alloc", "reserve the first free agent space", agent_space.alloc)
    c("list", "windows in agent spaces", agent_space.list_spaces)
    c("launch", "start an app there; the user's focus stays put", agent_space.launch, space,
      arg("command_line", nargs=argparse.REMAINDER, metavar="CMD..."))
    c("bring", "show an agent's window to the user, floating", agent_space.bring, address)
    c("cleanup", "close every window in the space", agent_space.cleanup, space)

    c = domain("input", "pointer, keyboard, clipboard and input method")
    xy = [arg(n, type=float) for n in ("x", "y")]
    optional_xy = [arg(n, type=float, nargs="?") for n in ("x", "y")]
    c("move", "move the pointer (global logical pixels)", inputs.move, *xy)
    c("click", "click, there or where the pointer is", inputs.click, *optional_xy, button, arg("--double", action="store_true"), mods)
    c("drag", "press, travel, release", inputs.drag, *(arg(n, type=float) for n in ("x1", "y1", "x2", "y2")), button, arg("--steps", type=int, default=12), mods)
    c("scroll", "wheel notches; positive DY scrolls down", inputs.scroll, arg("dx", type=float), arg("dy", type=float), *optional_xy, mods)
    c("key", "press keys, e.g. Return, Ctrl+c, Super+Space", inputs.key,
      arg("combos", nargs="+", metavar="COMBO"), arg("--repeat", type=int, default=1), arg("--hold", type=int, default=0, metavar="MS"))
    c("type", "type text in any language (-- before text starting with a dash)", inputs.type_text,
      arg("text"), arg("--method", choices=("auto", "keys", "paste"), default="auto", help="auto: keys for ASCII, clipboard paste for the rest"))
    c("clipboard-set", "copy text", inputs.clipboard_set, arg("text"))
    c("ime", "switch the input method", inputs.ime, arg("mode", choices=("hangul", "en", "toggle")))

    c = domain("app", "find and launch apps")
    c("launch", "launch a desktop id or a command", apps.launch,
      arg("--floating", action="store_true"), arg("--workspace", metavar="WS", help="open it there silently"),
      arg("app", nargs=argparse.REMAINDER, metavar="CMD-OR-DESKTOP-ID"))
    c("search", "search installed apps", apps.search, arg("query"), arg("--limit", type=int, default=10))

    c = domain("system", "settings and configuration backups")
    c("theme", "light or dark", system.theme, arg("mode", choices=("light", "dark", "toggle")))
    c("volume", "set PERCENT | delta PERCENT | mute [on|off|toggle]", system.volume, arg("action", choices=("set", "delta", "mute")), arg("value", nargs="?"))
    c("brightness", "set PERCENT | delta PERCENT", system.brightness, arg("action", choices=("set", "delta")), arg("value"))
    c("bar", "edge bottom|top|left|right, or autohide on|off", system.bar, arg("setting", choices=("edge", "autohide")), arg("value"))
    c("power-profile", "power profile", system.power_profile, arg("profile", choices=system.PROFILES))
    c("snapshot", "back up the Hyprland and agent configuration", snapshots.create, arg("label", nargs="?"))
    c("snapshots", "list the backups", snapshots.list_snapshots)
    c("rollback", "restore a backup; the current state is backed up first", snapshots.rollback, arg("snapshot_id", metavar="snapshot-id"))

    c = domain("ui", "talk to the user through the desktop shell")
    c("notify", "show a notification", ui.notify, arg("title"), arg("body", nargs="?", default=""))
    c("open", "open a part of the shell", ui.open_surface, arg("target", choices=tuple(ui.SURFACES)))
    c("peek-bar", "reveal the hidden bar for a moment, if this os-shell can", ui.peek_bar)

    p = domains.add_parser("audit", help="recent actions of all agents", description="recent actions of all agents")
    p.add_argument("--lines", type=int, default=30)
    p.set_defaults(fn=audit.tail, command=None)
    return parser


def main(argv=None):
    os.umask(0o077)  # screenshots, snapshots and logs are nobody else's business
    parser = build_parser()
    values = vars(parser.parse_args(argv))
    fn = values.pop("fn")
    action = ".".join(filter(None, (values.pop("domain"), values.pop("command"))))
    for name, target in (("app", "app"), ("command_line", "command")):
        words = values.get(name)
        if isinstance(words, list):
            del values[name]
            if words[:1] == ["--"]:
                words = words[1:]
            if not words:
                parser.error(f"{action.replace('.', ' ')}: nothing to launch")
            values[target] = words
    ensure_session_env()
    result = audit.perform("cli", action, values, lambda: fn(**values))
    try:
        print(json.dumps(result, ensure_ascii=False, indent=2 if sys.stdout.isatty() else None))
        sys.stdout.flush()
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
    return 0 if result["ok"] else 1
