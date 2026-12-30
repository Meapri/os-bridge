"""os-ctl system snapshot/rollback: file backups of the desktop's configuration."""

import json
import os

from .core import HOME, STATE_DIR, BridgeError

ROOT = os.path.join(STATE_DIR, "os-snapshots")
CONFIGS = ("hypr", "os-agent")  # below ~/.config


def _live(name):
    # A symlinked config directory is common with dotfiles; work on what it points to
    return os.path.realpath(os.path.join(HOME, ".config", name))


def create(label=None):
    import re
    import shutil
    import tempfile
    import time

    slug = re.sub(r"[^\w.-]+", "-", label or "manual").strip("-.")[:60] or "manual"
    base = f"{time.strftime('%Y%m%d-%H%M%S')}-{slug}"
    os.makedirs(ROOT, mode=0o700, exist_ok=True)
    draft = tempfile.mkdtemp(prefix=".draft-", dir=ROOT)
    try:
        saved, missing = [], []
        for name in CONFIGS:
            if os.path.isdir(_live(name)):
                shutil.copytree(_live(name), os.path.join(draft, name), symlinks=True)
                saved.append(name)
            else:
                missing.append(name)
        if not saved:
            raise BridgeError("there is no configuration to back up")
        with open(os.path.join(draft, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump({"label": label or "manual", "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "saved": saved, "missing": missing}, f, ensure_ascii=False)
        # Only a complete snapshot ever gets its real name
        for suffix in ("", *(f"-{n}" for n in range(2, 100))):
            path = os.path.join(ROOT, base + suffix)
            if not os.path.exists(path):
                os.rename(draft, path)
                break
        else:
            raise BridgeError("too many snapshots with this name")
    except (OSError, shutil.Error) as e:
        raise BridgeError(f"the snapshot failed: {e}") from None
    finally:
        shutil.rmtree(draft, ignore_errors=True)
    return {"id": os.path.basename(path), "path": path, "saved": saved, "missing": missing}


def list_snapshots():
    found = []
    for name in sorted(os.listdir(ROOT), reverse=True) if os.path.isdir(ROOT) else []:
        try:
            with open(os.path.join(ROOT, name, "manifest.json"), encoding="utf-8") as f:
                found.append({"id": name, **json.load(f)})
        except (OSError, ValueError):
            continue
    return {"snapshots": found}


def _sync(source, target):
    """Makes target equal to source. Files are replaced one by one, not the whole directory, so
    programs watching them notice; unchanged ones stay untouched."""
    import filecmp
    import shutil

    changed = removed = 0
    os.makedirs(target, exist_ok=True)
    wanted = {e.name: e for e in os.scandir(source)}
    for entry in list(os.scandir(target)):
        same_kind = entry.name in wanted and (entry.is_symlink(), entry.is_dir(follow_symlinks=False)) == (wanted[entry.name].is_symlink(), wanted[entry.name].is_dir(follow_symlinks=False))
        if not same_kind:
            shutil.rmtree(entry.path) if entry.is_dir(follow_symlinks=False) else os.unlink(entry.path)
            removed += 1
    for name, entry in wanted.items():
        path = os.path.join(target, name)
        if entry.is_dir(follow_symlinks=False):
            c, r = _sync(entry.path, path)
            changed, removed = changed + c, removed + r
            shutil.copystat(entry.path, path)
            continue
        if entry.is_symlink():
            if os.path.lexists(path) and os.readlink(path) == os.readlink(entry.path):
                continue
        elif os.path.exists(path) and filecmp.cmp(entry.path, path, shallow=False):
            continue
        draft = f"{path}.os-bridge-new"
        shutil.copy2(entry.path, draft, follow_symlinks=False)
        os.replace(draft, path)
        changed += 1
    return changed, removed


def rollback(snapshot_id):
    import re
    import shutil
    from . import hypr

    source = os.path.join(ROOT, snapshot_id)
    if not re.fullmatch(r"\w[\w.-]*", snapshot_id) or not os.path.isfile(os.path.join(source, "manifest.json")):
        raise BridgeError(f"no snapshot called {snapshot_id}", hint="list them with `os-ctl system snapshots`")
    safety = create(f"before-rollback-{snapshot_id}"[:60])
    restored = {}
    try:
        for name in CONFIGS:
            if os.path.isdir(os.path.join(source, name)):
                changed, removed = _sync(os.path.join(source, name), _live(name))
                restored[name] = {"changed": changed, "removed": removed}
    except (OSError, shutil.Error) as e:
        raise BridgeError(f"the rollback stopped halfway: {e}", hint=f"undo it with `os-ctl system rollback {safety['id']}`") from None
    result = {"id": snapshot_id, "restored": restored, "undo": safety["id"]}
    skipped = sorted(e.name for e in os.scandir(source) if e.is_dir() and e.name not in CONFIGS)
    if skipped:  # an old snapshot may hold the configuration of a shell that is gone
        result["skipped"] = skipped
    try:
        hypr.evaluate("run(hl.dsp.reload_config()); ")
    except BridgeError as e:
        result["note"] = f"files are restored, but Hyprland did not reload: {e}"
    return result
