"""os-ctl a11y: the accessibility tree of the running apps.

libatspi aborts the whole process when the accessibility bus is unreachable, and a hung app can
block it. So all of it happens in a child process (a11y_worker.py) that is allowed to die."""

import os

from .core import BridgeError

TIMEOUT = 15


def tree(app=None, max_depth=6, limit=120):
    return _ask(op="tree", app=app, max_depth=max_depth, limit=limit)


def find(query, app=None, limit=20):
    if not query.strip():
        raise BridgeError("nothing to look for")
    return _ask(op="find", query=query, app=app, limit=limit)


def act(app, query, action="click", text=None):
    if action not in ("click", "focus", "set-text"):
        raise BridgeError("the action is click, focus or set-text")
    if action == "set-text" and text is None:
        raise BridgeError("set-text needs a text")
    return _ask(op="act", app=app, query=query, action=action, text=text)


def _ask(**request):
    import json
    import subprocess
    import sys
    from . import hypr

    health = status()
    if not health["busReachable"]:  # libatspi would crash on this, and leave a core dump behind
        raise BridgeError("at-spi unavailable", hint=health["hint"], detail=health["problem"])
    try:
        request["windows"] = [{k: c[k] for k in ("address", "pid", "class", "title", "at", "size")} for c in hypr.clients()]
    except BridgeError:
        request["windows"] = []  # boxes stay window-relative
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # a directory, or the zip we run from
    try:
        done = subprocess.run(
            [sys.executable, "-m", "os_bridge.a11y_worker"],
            input=json.dumps(request),
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            env={**os.environ, "PYTHONPATH": root},
        )
    except subprocess.TimeoutExpired:
        raise BridgeError(f"the accessibility query took longer than {TIMEOUT}s", hint="an app is probably hung; narrow it down with --app") from None
    try:
        answer = json.loads(done.stdout)
    except ValueError:
        detail = (done.stderr.strip().splitlines() or [f"exit code {done.returncode}"])[-1]
        raise BridgeError(f"the accessibility query failed: {detail}") from None
    if "error" in answer:
        raise BridgeError(answer.pop("error"), **answer)
    if not answer.get("nodes", True) and health.get("hint"):
        answer["hint"] = health["hint"]
    if not answer.pop("complete", True):
        answer["truncated"] = True
    return answer


def _run_concurrent(cmds, timeout=4):
    """Spawns commands concurrently with Popen so independent DBus/systemd probes overlap."""
    import subprocess
    import time

    procs = []
    for argv, check in cmds:
        try:
            p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace")
            procs.append((argv, check, p, None))
        except FileNotFoundError:
            procs.append((argv, check, None, BridgeError(f"{argv[0]} is not installed")))
        except (OSError, ValueError) as e:
            procs.append((argv, check, None, BridgeError(f"cannot run {argv[0]}: {e}")))

    deadline = time.monotonic() + timeout
    out = []
    for argv, check, p, err in procs:
        if err is not None:
            out.append((None, err))
            continue
        rem = max(0.05, deadline - time.monotonic())
        try:
            stdout, stderr = p.communicate(timeout=rem)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            out.append((None, BridgeError(f"{argv[0]} did not finish within {timeout}s")))
            continue
        if check and p.returncode != 0:
            detail = (stderr.strip() or stdout.strip() or f"exit code {p.returncode}").splitlines()[-1]
            out.append((None, BridgeError(f"{argv[0]}: {detail}")))
        else:
            out.append((stdout, None))
    return out


def status():
    """Checks the accessibility bus without libatspi"""
    import re
    import socket

    result = {"service": None, "address": None, "busReachable": False, "appsEnabled": None}
    (svc_out, svc_err), (addr_out, addr_err), (en_out, en_err) = _run_concurrent(
        [
            (["systemctl", "--user", "is-active", "at-spi-dbus-bus.service"], False),
            (["gdbus", "call", "--session", "--dest", "org.a11y.Bus", "--object-path", "/org/a11y/bus", "--method", "org.a11y.Bus.GetAddress"], True),
            (["gdbus", "call", "--session", "--dest", "org.a11y.Bus", "--object-path", "/org/a11y/bus", "--method", "org.freedesktop.DBus.Properties.Get", "org.a11y.Status", "IsEnabled"], True),
        ],
        timeout=4,
    )
    if svc_err is not None:
        raise svc_err
    result["service"] = svc_out.strip() or "unknown"
    try:
        if addr_err is not None:
            raise addr_err
        result["address"] = re.search(r"'(.*)'", addr_out)[1]
        if en_err is not None:
            raise en_err
        result["appsEnabled"] = "true" in en_out
    except (BridgeError, TypeError) as e:
        result["problem"] = f"org.a11y.Bus does not answer: {e}"
        result["hint"] = "install at-spi2-core, or start it with `systemctl --user start at-spi-dbus-bus.service`"
        return result

    path = re.search(r"unix:(path|abstract)=([^,;]+)", result["address"])
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(2)
            s.connect(("\0" if path[1] == "abstract" else "") + path[2])
        result["busReachable"] = True
    except (OSError, TypeError) as e:
        result["problem"] = f"cannot connect to {result['address']}: {e}"
        result["hint"] = (
            "the bus daemon runs but its socket file was replaced, usually by another at-spi bus started with the same XDG_RUNTIME_DIR. "
            "`systemctl --user restart at-spi-dbus-bus.service` repairs it; apps that are already open must be restarted to show up"
            if result["service"] == "active"
            else "restart it with `systemctl --user restart at-spi-dbus-bus.service`"
        )
        return result
    if not result["appsEnabled"]:
        result["hint"] = (
            "GTK apps are visible, but Qt, Electron and Chromium only publish their tree while accessibility is switched on: "
            "`gsettings set org.gnome.desktop.interface toolkit-accessibility true`"
        )
    return result
