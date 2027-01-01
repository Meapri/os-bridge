"""os-ctl input: pointer, keyboard, clipboard and input method."""

from .core import BridgeError, clip, run

MAX_SAVED_CLIPBOARD = 16 * 1024 * 1024


def _os_input(*args, stdin=None, timeout=60, needs_kb=True):
    env = None
    if needs_kb:
        from . import hypr

        opts = ("kb_layout", "kb_variant", "kb_options")
        vars_ = ("XKB_DEFAULT_LAYOUT", "XKB_DEFAULT_VARIANT", "XKB_DEFAULT_OPTIONS")
        answers = hypr.query_batch(*(("getoption", f"input:{o}") for o in opts))
        env = {}
        for ans, variable in zip(answers, vars_):
            value = ans.get("str", "")
            env[variable] = "" if value == "[[EMPTY]]" else value
    run(["os-input", *map(str, args)], stdin=stdin, timeout=timeout, env=env)


def _pointer(command, *args, button=None, double=False, mods=None, steps=None):
    from . import hypr

    options = []
    if button:
        options += ["--button", button]
    if double:
        options.append("--double")
    if mods:
        options += ["--mods", mods]
    if steps:
        options += ["--steps", steps]
    _os_input(command, *options, *args, needs_kb=bool(mods))
    pos = hypr.query("cursorpos")
    return {"cursor": [pos["x"], pos["y"]]}


def _optional_point(x, y):
    if (x is None) != (y is None):
        raise BridgeError("give both X and Y, or neither")
    return [] if x is None else [x, y]


def move(x, y):
    return _pointer("move", x, y)


def click(x=None, y=None, button="left", double=False, mods=None):
    return _pointer("click", *_optional_point(x, y), button=button, double=double, mods=mods)


def drag(x1, y1, x2, y2, button="left", steps=12, mods=None):
    return _pointer("drag", x1, y1, x2, y2, button=button, steps=steps, mods=mods)


def scroll(dx, dy, x=None, y=None, mods=None):
    return _pointer("scroll", dx, dy, *_optional_point(x, y), mods=mods)


def key(combos, repeat=1, hold=0):
    combos = combos.split() if isinstance(combos, str) else list(combos)
    if not combos:
        raise BridgeError("no key given")
    options = ["--repeat", repeat] if repeat != 1 else []
    if hold:
        options += ["--hold", hold]
    _os_input("key", *options, "--", *combos, timeout=120)
    return {"keys": combos}


def type_text(text, method="auto"):
    """keys: real key presses. paste: clipboard and Ctrl+V, for text the keyboard has no keys for"""
    if not text:
        raise BridgeError("nothing to type")
    if method == "auto":
        method = "keys" if all(c in "\t\n" or " " <= c <= "~" for c in text) else "paste"
    if method == "paste":
        return {"method": "paste", "chars": len(text), **_paste(text)}

    # In Hangul mode the input method would turn the letters into syllables
    hangul = _ime_mode() == "hangul"
    if hangul:
        ime("en")
    try:
        _os_input("type", "-", stdin=text, timeout=60 + len(text) * 0.01)
    finally:
        if hangul:
            ime("hangul")
    return {"method": "keys", "chars": len(text)}


def _paste(text):
    import re
    import time
    from . import hypr

    saved = _save_clipboard()
    clipboard_set(text)
    try:
        window = hypr.query("activewindow")
        combo = "Ctrl+Shift+v" if re.search(r"kitty|ghostty|konsole|alacritty|foot|wezterm|terminal|xterm", window.get("class", ""), re.I) else "Ctrl+v"
        _os_input("key", combo)
        if saved:
            time.sleep(0.4)  # the app fetches the text only after it has handled the shortcut
    finally:
        if saved:
            _copy(saved[1], saved[0])
    return {"shortcut": combo, "clipboardRestored": bool(saved)}


def _save_clipboard():
    """(mime type, bytes) of the richest thing on the clipboard, or None. Never a password: put back by
    us it would lose the mark that keeps it out of clipboard histories, and outlive the manager's timeout."""
    import subprocess
    from . import context

    try:
        offered = context.types()
        if not offered or context.SECRET in offered:
            return None
        kind = next((t for t in offered if t.startswith("image/")), None) or next((t for t in offered if t.startswith("text/plain")), offered[0])
        data = subprocess.run(["wl-paste", "--no-newline", "--type", kind], capture_output=True, timeout=context.TIMEOUT, stdin=subprocess.DEVNULL).stdout
    except (BridgeError, OSError, subprocess.TimeoutExpired):
        return None
    return (kind, data) if 0 < len(data) <= MAX_SAVED_CLIPBOARD else None


def _copy(data, kind=None):
    import subprocess

    # wl-copy stays in the background to serve the data. With captured output we would wait for
    # that copy to exit, which is when something else gets copied.
    argv = ["wl-copy", *(["--type", kind] if kind else [])]
    try:
        code = subprocess.run(argv, input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5).returncode
    except FileNotFoundError:
        raise BridgeError("wl-copy is not installed") from None
    except subprocess.TimeoutExpired:
        raise BridgeError("wl-copy did not finish") from None
    if code != 0:
        raise BridgeError("wl-copy failed")


def clipboard_set(text):
    _copy(text.encode("utf-8", "replace"), "text/plain;charset=utf-8")
    return {"chars": len(text), "preview": clip(text, 40)}


def _ime_mode():
    from . import state

    try:
        return (state.ime() or {}).get("mode")
    except (BridgeError, ValueError):
        return None  # no input method running


def ime(mode):
    import json
    from . import state

    if mode == "toggle":
        cmd = "toggle"
    elif mode in ("hangul", "en"):
        cmd = f"set {mode}"
    else:
        raise BridgeError("the input mode is hangul, en or toggle")
    if state.hanul_send(cmd) is None:
        run(["hanul-ctl", *cmd.split()], timeout=2)
    return {"ime": state.ime()}
