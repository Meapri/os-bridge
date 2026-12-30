"""Shared plumbing: errors, subprocesses, session discovery and small parsers."""

import os

HOME = os.path.expanduser("~")
STATE_DIR = os.path.join(HOME, ".local/state")
LOCAL_BIN = os.path.join(HOME, ".local/bin")


class BridgeError(Exception):
    """An expected failure, reported to the caller as {"ok": false, "error": ..., "hint": ...}."""

    def __init__(self, message, hint=None, **details):
        super().__init__(message)
        self.payload = {"ok": False, "error": message}
        if hint:
            self.payload["hint"] = hint
        self.payload.update(details)


def run(argv, timeout=5, stdin=None, env=None, check=True):
    """Runs a program and returns its stdout. Raises BridgeError when it is missing, hangs or fails."""
    import subprocess

    try:
        done = subprocess.run(
            argv,
            input=stdin,
            stdin=subprocess.DEVNULL if stdin is None else None,
            capture_output=True,
            timeout=timeout,
            text=True,
            errors="replace",
            env={**os.environ, **env} if env else None,
        )
    except FileNotFoundError:
        raise BridgeError(f"{argv[0]} is not installed") from None
    except subprocess.TimeoutExpired:
        raise BridgeError(f"{argv[0]} did not finish within {timeout}s") from None
    except (OSError, ValueError) as e:  # argument list too long, NUL byte in an argument
        raise BridgeError(f"cannot run {argv[0]}: {e}") from None
    if check and done.returncode != 0:
        detail = (done.stderr.strip() or done.stdout.strip() or f"exit code {done.returncode}").splitlines()[-1]
        raise BridgeError(f"{argv[0]}: {detail}")
    return done.stdout


def ensure_session_env():
    """Fills in the session variables. MCP clients often start servers with a nearly empty environment."""
    env = os.environ
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    runtime = env["XDG_RUNTIME_DIR"]
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={runtime}/bus")
    path = env.get("PATH") or "/usr/local/bin:/usr/bin:/bin"
    if LOCAL_BIN not in path.split(":"):
        path = f"{LOCAL_BIN}:{path}"
    env["PATH"] = path

    signature = env.get("HYPRLAND_INSTANCE_SIGNATURE")
    if signature and env.get("WAYLAND_DISPLAY") and os.path.exists(f"{runtime}/hypr/{signature}/.socket.sock"):
        return
    import json

    try:
        instances = json.loads(run(["hyprctl", "-j", "instances"], timeout=2))
    except (BridgeError, ValueError):
        return  # the action itself will report what is missing
    if not instances:
        return
    wanted = env.get("WAYLAND_DISPLAY")
    best = next((i for i in instances if i.get("wl_socket") == wanted), None) or max(instances, key=lambda i: i.get("time", 0))
    env["HYPRLAND_INSTANCE_SIGNATURE"] = best["instance"]
    env["WAYLAND_DISPLAY"] = best["wl_socket"]


def parallel(**jobs):
    """Runs the callables side by side. A failing one yields {"error": ...} instead of its value."""
    import threading

    results = {}
    errors = {}

    def guarded(name, job):
        try:
            results[name] = job()
        except BridgeError as e:
            results[name] = {"error": e.payload["error"]}
        except BaseException as e:
            errors[name] = e

    threads = [threading.Thread(target=guarded, args=(name, job)) for name, job in jobs.items()]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for name in jobs:
        if name in errors:
            raise errors[name]
    return {name: results[name] for name in jobs}


def read_text(path, default=""):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return default


def clip(text, limit):
    return text if len(text) <= limit else text[: limit - 1] + "…"
