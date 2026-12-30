"""os-ctl state: one snapshot of everything an agent needs to know about the desktop."""

import json

from .core import STATE_DIR, BridgeError, parallel, read_text, run

C_LOCALE = {"LC_ALL": "C"}  # nmcli translates even its machine-readable output


def snapshot():
    from . import hypr

    got = parallel(
        monitors=hypr.logical_monitors,
        workspace=lambda: hypr.query("activeworkspace"),
        windows=hypr.windows,
        ime=ime,
        volume=volume,
        brightness=brightness,
        wifi=wifi,
        powerProfile=power_profile,
    )
    if isinstance(got["windows"], dict):  # without the compositor there is no desktop to describe
        raise BridgeError(got["windows"]["error"], hint="is Hyprland running in this session?")
    tiers = {t: [w for w in got["windows"] if w["tier"] == t] for t in hypr.TIERS}
    for group in tiers.values():
        for w in group:
            del w["tier"]
    ws = got["workspace"]
    return {
        "monitors": got["monitors"],
        "focusedWorkspace": {k: ws.get(k) for k in ("id", "name", "monitor", "windows")} if "error" not in ws else ws,
        "focusedWindow": next((w["address"] for w in got["windows"] if w["focused"]), None),
        "windows": tiers,
        **bar(),
        "theme": theme(),
        "ime": got["ime"],
        "volume": got["volume"],
        "brightness": got["brightness"],
        "wifi": got["wifi"],
        "battery": battery(),
        "powerProfile": got["powerProfile"],
    }


def ime():
    return json.loads(run(["hanul-ctl", "status"], timeout=2) or "null")


def bar():
    from . import shell

    prefs = shell.bar()
    return {"barEdge": prefs["edge"], "barAutoHide": prefs["autoHide"]}


def theme():
    saved = read_text(f"{STATE_DIR}/system-theme")
    if saved in ("light", "dark"):
        return saved
    try:
        return "light" if "light" in run(["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"], timeout=2) else "dark"
    except BridgeError:
        return None


def volume():
    import re

    out = run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], timeout=2)
    level = re.search(r"[\d.]+", out)
    if not level:
        raise BridgeError("no audio output")
    return {"percent": round(float(level[0]) * 100), "muted": "MUTED" in out}


def brightness():
    fields = run(["brightnessctl", "-m", "-c", "backlight"], timeout=2).split("\n")[0].split(",")
    return {"percent": int(fields[3].rstrip("%")), "device": fields[0]} if len(fields) > 3 else None


def wifi():
    import re

    enabled = run(["nmcli", "radio", "wifi"], timeout=3, env=C_LOCALE).strip() == "enabled"
    result = {"enabled": enabled, "ssid": None, "signal": None}
    if enabled:
        for line in run(["nmcli", "-t", "-f", "ACTIVE,SIGNAL,SSID", "dev", "wifi", "list", "--rescan", "no"], timeout=3, env=C_LOCALE).splitlines():
            active, signal, ssid = (line.split(":", 2) + ["", ""])[:3]
            if active == "yes":
                result.update(ssid=re.sub(r"\\(.)", r"\1", ssid), signal=int(signal or 0))
                break
    return result


def battery():
    import glob

    for path in sorted(glob.glob("/sys/class/power_supply/BAT*")):
        level = read_text(f"{path}/capacity")
        if level.isdigit():
            return {"percent": int(level), "status": read_text(f"{path}/status") or None}
    return None


def power_profile():
    return run(["powerprofilesctl", "get"], timeout=3).strip()
