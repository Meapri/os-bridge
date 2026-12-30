"""os-ctl app: find installed apps and launch them through Hyprland."""

import os

from .core import HOME, BridgeError

MINI_RULES = {"float": True, "center": True, "size": ["monitor_w*0.64", "monitor_h*0.70"]}
# Hyprland's own environment may differ from ours; Korean input and Firefox depend on these
CARRIED_ENV = ("QT_IM_MODULE", "QT_IM_MODULES", "GTK_IM_MODULE", "XMODIFIERS", "MOZ_ENABLE_WAYLAND")


def _data_dirs():
    home = os.environ.get("XDG_DATA_HOME") or f"{HOME}/.local/share"
    system = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    extra = [f"{home}/flatpak/exports/share", "/var/lib/flatpak/exports/share"]
    return list(dict.fromkeys(d.rstrip("/") for d in [home, *system, *extra] if d))


def _parse(path):
    entry, inside = {}, False
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line.startswith("["):
                    if inside:
                        break
                    inside = line == "[Desktop Entry]"
                elif inside and "=" in line and not line.startswith("#"):
                    key, value = line.split("=", 1)
                    entry[key.strip()] = value.strip()
    except OSError:
        return {}
    return entry


def entries():
    """Launchable desktop entries by id. An earlier data directory overrides a later one."""
    import glob

    found = {}
    for base in _data_dirs():
        root = f"{base}/applications"
        for path in glob.iglob(f"{root}/**/*.desktop", recursive=True):
            app_id = os.path.relpath(path, root).replace("/", "-").removesuffix(".desktop")
            if app_id not in found:
                found[app_id] = _parse(path)
    return {k: v for k, v in found.items() if v.get("Exec") and v.get("Type", "Application") == "Application" and v.get("Hidden", "").lower() != "true"}


def _names(entry):
    return [v for k, v in entry.items() if k == "Name" or k.startswith("Name[")]


def search(query, limit=10):
    q = query.casefold().strip()
    hits = []
    for app_id, e in entries().items():
        if e.get("NoDisplay", "").lower() == "true":
            continue
        names = [n.casefold() for n in _names(e)] + [app_id.casefold()]
        more = " ".join(v for k, v in e.items() if k.split("[")[0] in ("GenericName", "Keywords", "Comment", "Exec")).casefold()
        if q in names:
            rank = 0
        elif any(n.startswith(q) for n in names):
            rank = 1
        elif any(q in n for n in names):
            rank = 2
        elif q in more:
            rank = 3
        else:
            continue
        hits.append((rank, e.get("Name", app_id), {"id": app_id, "name": e.get("Name", app_id), "comment": e.get("Comment"), "exec": e["Exec"], "terminal": e.get("Terminal", "").lower() == "true"}))
    hits.sort(key=lambda h: h[:2])
    return {"query": query, "total": len(hits), "apps": [h[2] for h in hits[:limit]]}


def _entry_argv(entry):
    import re
    import shlex

    argv = []
    for part in shlex.split(entry["Exec"].replace("\\\\", "\\")):
        if re.fullmatch(r"%[a-zA-Z]", part):
            continue  # files, URLs and icon: there is nothing to pass
        argv.append(re.sub(r"%([a-zA-Z%])", lambda m: "%" if m[1] == "%" else "", part))
    if entry.get("Terminal", "").lower() == "true":
        argv = ["kitty", "-e", *argv]
    return argv


def resolve(app):
    """app: desktop id, app name, command line (str) or argv (list) -> (argv, workdir, window classes)"""
    import re
    import shlex
    import shutil

    if isinstance(app, (list, tuple)):
        app = app[0] if len(app) == 1 else shlex.join(app)
    app = app.strip()
    if not app:
        raise BridgeError("nothing to launch")

    installed = entries()
    wanted = app.removesuffix(".desktop").casefold()
    app_id = next((i for i in installed if i.casefold() == wanted), None)
    if not app_id and not shutil.which(app.split()[0]):
        app_id = next((i for i, e in installed.items() if wanted in (n.casefold() for n in _names(e))), None)
    if app_id:
        entry = installed[app_id]
        argv = _entry_argv(entry)
        return argv, entry.get("Path") or None, {app_id, entry.get("StartupWMClass", ""), os.path.basename(argv[0])}

    if re.search(r"[|&;<>$`()*?~#\n]", app):
        return ["sh", "-c", app], None, set()
    try:
        argv = shlex.split(app)
    except ValueError as e:
        raise BridgeError(f"cannot parse the command: {e}") from None
    if "=" in argv[0]:
        argv = ["env", *argv]
    if not shutil.which(argv[0]):
        raise BridgeError(f"no app or command called {argv[0]}", hint="find desktop ids with `os-ctl app search QUERY`")
    return argv, None, {os.path.basename(argv[0])}


def _lua_table(rules):
    from . import hypr

    def value(v):
        if isinstance(v, bool):
            return str(v).lower()
        if isinstance(v, list):
            return "{ " + ", ".join(map(value, v)) + " }"
        return hypr.quote(v)

    return "{ " + ", ".join(f"{k} = {value(v)}" for k, v in rules.items()) + " }"


def _launch_tag(pid):
    """The token of the launch() that started this process, or None"""
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            return next((v[17:].decode() for v in f.read().split(b"\0") if v.startswith(b"OS_BRIDGE_LAUNCH=")), None)
    except OSError:
        return None


def _new_windows(before, token, classes):
    """Windows this launch opened. An app that was already running opens the window from its old
    process, which carries the tag of an earlier launch, or none and then only the class tells."""
    from . import hypr

    fresh = [c for c in hypr.clients() if c["address"] not in before]
    tags = {c["address"]: _launch_tag(c["pid"]) for c in fresh}
    tagged = [c for c in fresh if tags[c["address"]] == token] or [c for c in fresh if tags[c["address"]]]
    if tagged:
        return tagged
    known = {n.casefold() for n in classes if n}
    known |= {n.rsplit(".", 1)[-1] for n in known}
    return [c for c in fresh if {c["class"].casefold(), c["initialClass"].casefold()} & known]


def launch(app, floating=False, workspace=None, rules=None, wait=4.0):
    """Starts an app through Hyprland, so its first window opens with the rules applied. On another
    workspace that happens silently: the user's focus stays where it is."""
    import shlex
    import shutil
    import time
    import uuid
    from . import hypr

    argv, workdir, classes = resolve(app)
    rules = {**(rules or {}), **(MINI_RULES if floating else {})}
    if workspace is not None:
        rules["workspace"] = f"{workspace} silent"

    token = uuid.uuid4().hex[:12]
    env = ["env"]
    if "QT_IM_MODULE" not in os.environ and "QT_IM_MODULES" in os.environ:
        env += ["-u", "QT_IM_MODULE"]  # it would win over QT_IM_MODULES
    env += [f"{k}={os.environ[k]}" for k in CARRIED_ENV if k in os.environ]
    env.append(f"OS_BRIDGE_LAUNCH={token}")
    # Same launcher as the desktop's own shortcuts; it needs the systemd user manager
    managed = shutil.which("uwsm") and os.path.exists(os.path.join(os.environ.get("XDG_RUNTIME_DIR", ""), "systemd/private"))
    command = "exec " + shlex.join([*env, *(["uwsm", "app", "--"] if managed else []), *argv])
    if workdir:
        command = f"cd {shlex.quote(workdir)}; {command}"

    before = {c["address"] for c in hypr.clients()}
    focused = hypr.active_address()
    hypr.evaluate(f"run(hl.dsp.exec_cmd({hypr.quote(command)}, {_lua_table(rules)})); ")

    result = {"command": shlex.join(argv), "workspace": workspace, "windows": []}
    deadline = time.monotonic() + wait
    mine = []
    while not mine and time.monotonic() < deadline:
        time.sleep(0.05)
        mine = _new_windows(before, token, classes)
    for c in mine:
        if _enforce(c, floating, workspace, focused):
            result["corrected"] = True
    active = hypr.active_address()
    addresses = {c["address"] for c in mine}
    result["windows"] = [hypr.describe(c, active) for c in hypr.clients() if c["address"] in addresses]
    if not mine and wait:
        result["note"] = f"no window within {wait:g}s; it may still be starting"
    return result


def _enforce(client, floating, workspace, focused):
    """Applies what the launch rules could not, because the window came from an older process"""
    from . import hypr

    steps = ""
    if workspace is not None and str(workspace) not in (str(client["workspace"].get("id")), client["workspace"]["name"], f"name:{client['workspace']['name']}"):
        steps += f"run(hl.dsp.window.move({{ workspace = {hypr.quote(workspace)}, window = win, follow = false }})); "
    if floating and not client["floating"]:
        steps += hypr.MINI
    if not steps:
        return False
    if workspace is not None and focused:
        steps += f'local back = hl.get_window({hypr.quote("address:" + focused)}); if back and not back.active then try(hl.dsp.focus({{ window = back }})) end; '
    hypr.window_lua(client["address"], steps)
    return True
