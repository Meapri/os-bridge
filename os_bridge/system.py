"""os-ctl system: theme, sound, screen brightness, bar and power."""

from . import shell, state
from .core import BridgeError, run

PROFILES = ("power-saver", "balanced", "performance")
SINK = "@DEFAULT_AUDIO_SINK@"


def _percent(value, low, high):
    try:
        number = float(str(value).rstrip("%"))
    except ValueError:
        number = None
    if number is None or not low <= number <= high:
        raise BridgeError(f"{value} is not a percentage from {low} to {high}")
    return round(number)


def theme(mode):
    if mode not in ("light", "dark", "toggle"):
        raise BridgeError("the theme is light, dark or toggle")
    if mode == "toggle":
        mode = "light" if state.theme() == "dark" else "dark"
    run(["system-theme", mode], timeout=20)  # what the shell's own switch runs; it follows the result by itself
    return {"theme": state.theme()}


def volume(action, value=None):
    if action == "set":
        run(["wpctl", "set-volume", "-l", "1.0", SINK, f"{_percent(value, 0, 100)}%"])
    elif action == "delta":
        change = _percent(value, -100, 100)
        run(["wpctl", "set-volume", "-l", "1.0", SINK, f"{abs(change)}%{'-' if change < 0 else '+'}"])
    elif action == "mute":
        states = {None: "toggle", "toggle": "toggle", "on": "1", "off": "0"}
        if value not in states:
            raise BridgeError("mute takes on, off or toggle")
        run(["wpctl", "set-mute", SINK, states[value]])
    else:
        raise BridgeError("volume takes set, delta or mute")
    return {"volume": state.volume()}


def brightness(action, value):
    if action == "set":
        target = _percent(value, 0, 100)
    elif action == "delta":
        now = state.brightness()
        if not now:
            raise BridgeError("this machine has no backlight")
        target = now["percent"] + _percent(value, -100, 100)
    else:
        raise BridgeError("brightness takes set or delta")
    # Never fully dark, same floor as the desktop's own slider
    run(["brightnessctl", "-m", "-c", "backlight", "set", f"{min(100, max(5, target))}%"])
    return {"brightness": state.brightness()}


def bar(setting, value):
    if setting == "edge":
        if value not in shell.EDGES:
            raise BridgeError(f"the bar edge is one of {', '.join(shell.EDGES)}")
        shell.set_bar(edge=value)
    elif setting == "autohide":
        if value not in ("on", "off"):
            raise BridgeError("autohide is on or off")
        shell.set_bar(autoHide=value == "on")
    else:
        raise BridgeError("bar takes edge or autohide")
    return state.bar()


def power_profile(profile):
    if profile not in PROFILES:
        raise BridgeError(f"the power profile is one of {', '.join(PROFILES)}")
    run(["powerprofilesctl", "set", profile])
    return {"powerProfile": state.power_profile()}
