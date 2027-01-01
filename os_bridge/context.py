"""os-ctl context: what the user is looking at, has selected and has copied."""

from . import hypr
from .core import BridgeError, parallel, run

TIMEOUT = 1.5  # wl-paste waits for the app that owns the data, which may never answer
SECRET = "x-kde-passwordManagerHint"


def read(max_chars=20000):
    got = parallel(
        hypr=lambda: hypr.query_batch(("activewindow",), ("activeworkspace",)),
        selection=lambda: paste(max_chars, "-p"),
        clipboard=lambda: paste(max_chars),
    )
    if isinstance(got["hypr"], dict):
        raise BridgeError(got["hypr"]["error"], hint="is Hyprland running in this session?")
    window, ws = got["hypr"]
    result = {
        "activeWindow": hypr.describe(window, window["address"]) if window.get("address") else None,
        "focusedWorkspace": {k: ws.get(k) for k in ("id", "name", "monitor")},
    }
    for name in ("selection", "clipboard"):
        value = dict(got[name])
        result[name] = value.pop("text", None)
        if value:  # why there is no text, or that it was cut short
            result[f"{name}Info"] = value
    return result


def types(*flags):
    try:
        return run(["wl-paste", *flags, "--list-types"], timeout=TIMEOUT).split("\n")[:-1]
    except BridgeError as e:
        message = e.payload["error"]
        if "Nothing is copied" in message or "No selection" in message:
            return []
        raise


def paste(max_chars, *flags):
    """{"text"} for text, {"types"} for anything else, {} when empty"""
    offered = types(*flags)
    if not offered:
        return {}
    if SECRET in offered:
        return {"redacted": "copied from a password manager"}
    if not any(t.startswith("text/") or t in ("UTF8_STRING", "STRING", "TEXT") for t in offered):
        return {"types": offered}
    text = run(["wl-paste", *flags, "--no-newline", "--type", "text"], timeout=TIMEOUT)
    if len(text) > max_chars:
        return {"text": text[:max_chars], "truncated": True, "totalChars": len(text)}
    return {"text": text}
