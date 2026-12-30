"""The desktop shell, os-shell: commands through `os-shell-ctl COMMAND ARGS`, and the bar settings it watches."""

import os

from .core import LOCAL_BIN, STATE_DIR, BridgeError, read_text, run

CTL = os.path.join(LOCAL_BIN, "os-shell-ctl")
EDGES = ("bottom", "top", "left", "right")
# The names date from the previous shell. os-shell, os-settings and Hyprland's hmp.lua still use them.
BAR_PREFS = os.path.join(STATE_DIR, "quickshell-bar-prefs.json")
BAR_EDGE = os.path.join(STATE_DIR, "quickshell-bar-edge")


def call(command, *args):
    """What the shell answers. Exit codes: 1 it refused ("error REASON"), 2 wrong usage, 3 no answer."""
    try:
        return run([CTL, command, *map(str, args)]).strip()
    except BridgeError as e:
        reason = str(e).removeprefix(f"{CTL}: ").removeprefix("os-shell-ctl: ").removeprefix("error ")
        raise BridgeError(f"os-shell {command}: {reason}") from None


def status():
    import json

    answer = call("status")
    try:
        found = json.loads(answer)
    except ValueError:
        found = None
    if not isinstance(found, dict):
        raise BridgeError(f"os-shell status: unexpected answer: {answer[:200]}")
    return found


def _saved_bar():
    import json

    try:
        saved = json.loads(read_text(BAR_PREFS))
    except ValueError:
        saved = None
    return saved if isinstance(saved, dict) else {}


def bar():
    """The bar settings, with the shell's own defaults for what is missing or invalid"""
    saved = _saved_bar()
    edge, auto_hide = saved.get("edge"), saved.get("autoHide")
    return {"edge": edge if edge in EDGES else "bottom", "autoHide": auto_hide if isinstance(auto_hide, bool) else True}


def set_bar(**changes):
    """There is no command for this. The shell watches the file and applies it at once, or when it starts."""
    import json

    wanted = {**bar(), **changes}
    try:
        # Other keys, such as windowControlsCorner, belong to os-settings
        _replace(BAR_PREFS, json.dumps({"version": 1, **_saved_bar(), **wanted}, ensure_ascii=False, separators=(",", ":")) + "\n")
        _replace(BAR_EDGE, wanted["edge"] + "\n")
    except OSError as e:
        raise BridgeError(f"cannot save the bar settings: {e}") from None


def _replace(path, text):
    """In one step, so that nobody who watches the file reads half of it"""
    import tempfile

    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        mode = os.stat(path).st_mode & 0o777
    except FileNotFoundError:
        mode = 0o644
    fd, draft = tempfile.mkstemp(prefix=os.path.basename(path) + ".", dir=os.path.dirname(path))
    try:
        with open(fd, "w", encoding="utf-8") as f:
            os.fchmod(fd, mode)
            f.write(text)
        os.replace(draft, path)
    except BaseException:
        os.unlink(draft)
        raise
