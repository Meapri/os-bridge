"""Audit trail: one JSON line per executed action in ~/.local/state/os-agent-audit.jsonl."""

import json
import os
import sys
import time
from datetime import datetime

from .core import STATE_DIR, BridgeError, clip

PATH = os.path.join(STATE_DIR, "os-agent-audit.jsonl")

# What gets typed or copied may be a password, so only its length is kept
PRIVATE = {"text"}


def summarize(value, key=None):
    if key in PRIVATE and isinstance(value, str):
        return f"<{len(value)} chars>"
    if isinstance(value, str):
        return clip(value, 160)
    if isinstance(value, dict):
        return {k: summarize(v, k) for k, v in value.items() if v is not None}
    if isinstance(value, (list, tuple)):
        return [summarize(v) for v in value[:20]]
    return value


def record(source, action, args, ok, duration_ms, error=None):
    entry = {
        "ts": datetime.now().astimezone().isoformat(timespec="milliseconds"),
        "source": source,
        "action": action,
        "args": summarize(args),
        "ok": ok,
        "duration_ms": round(duration_ms, 1),
    }
    if error:
        entry["error"] = clip(error, 300)
    payload = (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8", "replace")
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_CLOEXEC
    try:
        fd = os.open(PATH, flags, 0o600)
    except FileNotFoundError:
        os.makedirs(os.path.dirname(PATH), exist_ok=True)
        fd = os.open(PATH, flags, 0o600)
    try:  # a single append, so that concurrent agents never interleave their lines
        os.write(fd, payload)
    finally:
        os.close(fd)


def perform(source, action, args, fn):
    """Runs one action, records it, and always returns a result dict with an "ok" key."""
    start = time.monotonic()
    result = {"ok": False, "error": "interrupted"}
    try:
        result = {"ok": True, **fn()}
    except BridgeError as e:
        result = e.payload
    except Exception as e:  # a bug here must not take the MCP server down
        result = {"ok": False, "error": f"internal error: {type(e).__name__}: {e}"}
    finally:
        try:
            record(source, action, args, result["ok"], (time.monotonic() - start) * 1000, result.get("error"))
        except OSError as e:
            print(f"os-bridge: cannot write the audit log: {e}", file=sys.stderr)
            result["auditError"] = str(e)
    return result


def tail(lines=30):
    """The newest entries, oldest first. Reads backwards, so the size of the log does not matter."""
    lines = max(1, lines)
    data = b""
    try:
        with open(PATH, "rb") as f:
            pos = f.seek(0, os.SEEK_END)
            while pos > 0 and data.count(b"\n") <= lines:
                step = min(65536, pos)
                pos = f.seek(pos - step)
                data = f.read(step) + data
    except FileNotFoundError:
        pass
    entries = []
    for line in data.splitlines()[-lines:]:
        try:
            entries.append(json.loads(line))
        except ValueError:
            continue
    return {"path": PATH, "entries": entries}
