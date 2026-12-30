"""os-ctl ui: notifications and the shell's own surfaces."""

from . import shell
from .core import BridgeError, run

# target: (its name in the shell's status, the command that opens it)
SURFACES = {
    "launcher": ("launcher", "toggleLauncher"),
    "drawer": (None, "openAppDrawer"),  # also right when the start menu is open without the drawer
    "settings": (None, "toggleSettings"),  # an app of its own, see below
    "overview": ("overview", "openOverview", "all"),
    "control-center": ("controlCenter", "toggleControlCenter"),
    "quick-agent": ("quickAgent", "toggleQuickAgent"),
    "agent-hub": ("agentHub", "toggleAgentHub"),
}
SETTINGS_CLASS = "os-settings"


def notify(title, body=""):
    shown = run(["notify-send", "--app-name=os-bridge", "--print-id", "--", title, body], timeout=5).strip()
    return {"id": int(shown) if shown.isdigit() else None}


def open_surface(target):
    """Most commands are toggles, and even openOverview closes an open overview. So look first."""
    if target not in SURFACES:
        raise BridgeError(f"cannot open {target}", hint=f"choose one of {', '.join(SURFACES)}")
    name, command, *args = SURFACES[target]
    if target == "settings":
        from . import hypr, windows

        window = next((c["address"] for c in hypr.clients() if c["class"] == SETTINGS_CLASS), None)
        if window:
            windows.focus(window)
            return {"opened": target, "already": True}
    elif name and name in shell.status().get("open", ()):
        return {"opened": target, "already": True}
    shell.call(command, *args)
    return {"opened": target, "via": command}


def peek_bar():
    try:
        shell.call("peekBar")
    except BridgeError as e:
        if "unknown command" not in str(e):
            raise
        raise BridgeError("this version of os-shell cannot reveal its bar on request", hint="`os-ctl system bar autohide off` keeps it visible, but changes the user's setting") from None
    return {"peeked": True}
