"""Runs the built programs with a throwaway home and stand-ins for every program that changes the desktop."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, "build")

STUB = """#!/bin/sh
name=$(basename "$0")
printf '%s' "$name" >> "$STUB_LOG"
for a in "$@"; do printf '\\t%s' "$a" >> "$STUB_LOG"; done
printf '\\n' >> "$STUB_LOG"
[ -f "$STUB_DIR/$name.out" ] && cat "$STUB_DIR/$name.out"
[ -f "$STUB_DIR/$name.code" ] && exit "$(cat "$STUB_DIR/$name.code")"
exit 0
"""


class Sandboxed(unittest.TestCase):
    STUBS = ("hyprctl", "os-shell-ctl", "wpctl", "brightnessctl", "powerprofilesctl", "system-theme", "notify-send", "hanul-ctl", "wl-copy", "wl-paste", "os-input", "gsettings", "nmcli")

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="os-bridge-test-")
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.bin = os.path.join(self.home, ".local/bin")
        os.makedirs(self.bin)
        os.makedirs(os.path.join(self.home, ".local/state"))
        os.makedirs(os.path.join(self.home, "run"), mode=0o700)
        for name in self.STUBS:
            path = os.path.join(self.bin, name)
            with open(path, "w") as f:
                f.write(STUB)
            os.chmod(path, 0o755)
        self.log = os.path.join(self.home, "calls")
        self.env = {
            "HOME": self.home, "PATH": f"{self.bin}:/usr/bin", "STUB_LOG": self.log, "STUB_DIR": self.bin, "LANG": "C.UTF-8",
            "XDG_RUNTIME_DIR": os.path.join(self.home, "run"), "WAYLAND_DISPLAY": "none", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent",
        }  # fmt: skip

    def answer(self, program, output, code=0):
        with open(os.path.join(self.bin, f"{program}.out"), "w") as f:
            f.write(output)
        with open(os.path.join(self.bin, f"{program}.code"), "w") as f:
            f.write(str(code))

    def fake_hyprctl(self, clients):
        """Answers by what is asked for; every eval succeeds"""
        self.write(".local/bin/clients.json", json.dumps(clients))
        self.write(".local/bin/hyprctl", STUB.replace("exit 0\n", 'case "$*" in eval*) echo ok;; *clients) cat "$STUB_DIR/clients.json";; *) echo "{}";; esac\n'))
        for kind in ("out", "code"):
            if os.path.exists(stale := os.path.join(self.bin, f"hyprctl.{kind}")):
                os.unlink(stale)

    def calls(self, program):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [line.split("\t")[1:] for line in f.read().splitlines() if line.split("\t")[0] == program]

    def ctl(self, *args, ok=True):
        done = subprocess.run([f"{BUILD}/os-ctl", *map(str, args)], env=self.env, capture_output=True, text=True, timeout=30)
        self.assertTrue(done.stdout, done.stderr)
        result = json.loads(done.stdout)
        self.assertIs(result["ok"], ok, result)
        self.assertEqual(done.returncode, 0 if ok else 1)
        return result

    def audit(self):
        with open(os.path.join(self.home, ".local/state/os-agent-audit.jsonl")) as f:
            return [json.loads(line) for line in f]

    def write(self, path, text):
        path = os.path.join(self.home, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return path

    def read(self, path):
        with open(os.path.join(self.home, path)) as f:
            return f.read()
