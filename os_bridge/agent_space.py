"""os-ctl agent-space: workspaces 90-99, where agents work without disturbing the user."""

import os

from . import hypr
from .core import BridgeError

HOLD_SECONDS = 300  # how long an allocated space stays reserved while it is still empty


def _check(workspace):
    try:
        ws = int(workspace)
    except (TypeError, ValueError):
        ws = -1
    if ws not in hypr.AGENT_SPACES:
        raise BridgeError(f"{workspace} is not an agent space", hint="agent spaces are 90 to 99; get a free one with `os-ctl agent-space alloc`")
    return ws


def _reservations(change):
    """Runs change(reservations) under a lock and saves the result. An empty workspace does not
    exist in Hyprland, so without this two agents allocating at once would get the same one."""
    import fcntl
    import json
    import time

    folder = os.path.join(os.environ["XDG_RUNTIME_DIR"], "os-bridge")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    with open(os.path.join(folder, "agent-spaces.json"), "a+", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        try:
            held = {int(k): float(v) for k, v in json.load(f).items() if v > time.time()}
        except (ValueError, AttributeError, TypeError):
            held = {}
        result = change(held)
        f.seek(0)
        f.truncate()
        json.dump(held, f)
    return result


def alloc():
    import time

    busy = {c["workspace"]["address"] for c in hypr.clients()} | hypr.visible_workspaces()

    def pick(held):
        free = next((n for n in hypr.AGENT_SPACES if str(n) not in busy and n not in held), None)
        if free is None:
            raise BridgeError("all agent spaces are in use", hint="free one with `os-ctl agent-space cleanup WS`")
        held[free] = time.time() + HOLD_SECONDS
        return free

    return {"workspace": _reservations(pick), "reservedSeconds": HOLD_SECONDS}


def list_spaces():
    spaces = {}
    for w in hypr.windows():
        if w["tier"] == "agent_spaces":
            spaces.setdefault(w["workspace"], []).append(w)
    reserved = _reservations(sorted)
    return {"spaces": dict(sorted(spaces.items())), "reserved": [n for n in reserved if str(n) not in spaces]}


def launch(workspace, command, wait=6.0):
    from . import apps

    ws = _check(workspace)
    # Hyprland stops drawing windows nobody sees; without the rule an agent would look at old content
    return apps.launch(command, workspace=ws, rules={"render_unfocused": True}, wait=wait)


def bring(address):
    address = hypr.normalize(address)
    client = hypr.get_client(address)
    if not hypr.is_agent_space(client):
        raise BridgeError(f"the window is on workspace {client['workspace']['name']}, not in an agent space")
    hypr.window_lua(address, hypr.BRING_HERE + hypr.MINI + hypr.FRONT)
    return {"window": hypr.get_window(address)}


def cleanup(workspace):
    from .windows import wait_until

    ws = _check(workspace)
    targets = [c["address"] for c in hypr.clients() if c["workspace"].get("id") == ws]
    for address in targets:
        try:
            hypr.window_lua(address, "run(hl.dsp.window.close({ window = win })); ")
        except BridgeError:
            pass  # closed together with another window of its app
    remaining = lambda: [hypr.describe(c) for c in hypr.clients() if c["workspace"].get("id") == ws]
    wait_until(lambda: not remaining(), 3)
    left = remaining()
    if not left:
        _reservations(lambda held: held.pop(ws, None))
    result = {"workspace": ws, "closed": len(targets) - len(left), "remaining": left}
    if left:
        result["note"] = "these windows did not close; they may be asking for confirmation"
    return result
