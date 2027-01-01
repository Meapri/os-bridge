import json
import os
import socket
import subprocess
import sys
import threading
import unittest

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]
from helpers import BUILD, ROOT, Sandboxed  # noqa: E402

from os_bridge import apps, audit, hypr, ui  # noqa: E402

class Settings(Sandboxed):
    def test_volume(self):
        self.answer("wpctl", "Volume: 0.35 [MUTED]\n")
        self.assertEqual(self.ctl("system", "volume", "set", "35%")["volume"], {"percent": 35, "muted": True})
        self.ctl("system", "volume", "delta", "-5")
        self.ctl("system", "volume", "mute", "on")
        sink = "@DEFAULT_AUDIO_SINK@"
        changes = [c for c in self.calls("wpctl") if c[0] != "get-volume"]
        self.assertEqual(changes, [["set-volume", "-l", "1.0", sink, "35%"], ["set-volume", "-l", "1.0", sink, "5%-"], ["set-mute", sink, "1"]])
        for bad in ("101", "loud", "nan"):
            self.ctl("system", "volume", "set", bad, ok=False)

    def test_brightness_never_goes_dark(self):
        self.answer("brightnessctl", "intel_backlight,backlight,30,10%,300\n")
        self.ctl("system", "brightness", "delta", "-50")
        self.assertIn(["-m", "-c", "backlight", "set", "5%"], self.calls("brightnessctl"))

    def test_theme(self):
        self.write(".local/state/system-theme", "light\n")
        self.ctl("system", "theme", "toggle")
        self.ctl("system", "theme", "light")
        self.assertEqual(self.calls("system-theme"), [["dark"], ["light"]])
        self.assertEqual(self.calls("os-shell-ctl"), [])

    def test_notify(self):
        self.answer("notify-send", "7\n")
        self.assertEqual(self.ctl("ui", "notify", "제목", "본문")["id"], 7)
        self.assertEqual(self.calls("notify-send")[0][-3:], ["--", "제목", "본문"])


class Bar(Sandboxed):
    """The shell has no command for its bar; it watches this file"""

    PREFS = ".local/state/quickshell-bar-prefs.json"
    EDGE = ".local/state/quickshell-bar-edge"

    def test_changes_keep_the_other_settings(self):
        path = self.write(self.PREFS, '{"version":1,"edge":"left","autoHide":false,"windowControlsCorner":"left","future":7}\n')
        os.chmod(path, 0o640)
        self.assertEqual(self.ctl("system", "bar", "edge", "top"), {"ok": True, "barEdge": "top", "barAutoHide": False})
        self.assertEqual(self.read(self.PREFS), '{"version":1,"edge":"top","autoHide":false,"windowControlsCorner":"left","future":7}\n')
        self.assertEqual(self.read(self.EDGE), "top\n")
        self.assertEqual(self.ctl("system", "bar", "autohide", "on"), {"ok": True, "barEdge": "top", "barAutoHide": True})
        self.assertIs(json.loads(self.read(self.PREFS))["autoHide"], True)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o640)
        self.assertEqual(sorted(n for n in os.listdir(os.path.dirname(path)) if "bar" in n), ["quickshell-bar-edge", "quickshell-bar-prefs.json"])
        self.assertEqual(self.calls("os-shell-ctl"), [])

    def test_missing_or_broken_file(self):
        for text in (None, "{nonsense", "[]", '{"edge":"middle","autoHide":"no"}'):
            if text is not None:
                self.write(self.PREFS, text)
            self.assertEqual(self.ctl("system", "bar", "autohide", "off"), {"ok": True, "barEdge": "bottom", "barAutoHide": False}, text)
            self.assertEqual(json.loads(self.read(self.PREFS)), {"version": 1, "edge": "bottom", "autoHide": False})
        self.assertEqual(os.stat(os.path.join(self.home, self.PREFS)).st_mode & 0o777, 0o644)

    def test_bad_values_change_nothing(self):
        self.ctl("system", "bar", "edge", "middle", ok=False)
        self.ctl("system", "bar", "autohide", "maybe", ok=False)
        self.assertFalse(os.path.exists(os.path.join(self.home, self.PREFS)))


class Shell(Sandboxed):
    COMMANDS = {
        "launcher": ["toggleLauncher"], "drawer": ["openAppDrawer"], "settings": ["toggleSettings"], "overview": ["openOverview", "all"],
        "control-center": ["toggleControlCenter"], "quick-agent": ["toggleQuickAgent"], "agent-hub": ["toggleAgentHub"],
    }  # fmt: skip

    def setUp(self):
        super().setUp()
        self.answer("os-shell-ctl", '{"pid":1,"open":[]}\n')
        self.answer("hyprctl", "[]")

    def sent(self):
        return [c for c in self.calls("os-shell-ctl") if c != ["status"]]

    def test_every_surface(self):
        self.assertEqual(set(ui.SURFACES), set(self.COMMANDS))
        for target, command in self.COMMANDS.items():
            self.assertEqual(self.ctl("ui", "open", target), {"ok": True, "opened": target, "via": command[0]})
        self.assertEqual(self.sent(), list(self.COMMANDS.values()))

    def test_commands_exist_in_the_installed_shell(self):
        program = os.path.expanduser("~/.local/bin/os-shell-ctl")
        if not os.path.exists(program):
            self.skipTest("os-shell is not installed")
        usage = subprocess.run([program, "--help"], capture_output=True, text=True, check=True, env={}).stdout  # sends nothing
        known = {line.split()[0] for line in usage.splitlines() if line.startswith("  ")}
        self.assertLessEqual({c[0] for c in self.COMMANDS.values()} | {"status", "popLastBubble"}, known)

    def test_open_never_closes(self):
        self.answer("os-shell-ctl", '{"open":["launcher","overview","controlCenter","quickAgent","agentHub"]}\n')
        for target in ("launcher", "overview", "control-center", "quick-agent", "agent-hub"):
            self.assertEqual(self.ctl("ui", "open", target), {"ok": True, "opened": target, "already": True})
        self.assertEqual(self.sent(), [])

    def test_open_settings_are_focused(self):
        window = {"address": "0xab", "class": "os-settings", "title": "설정", "workspace": {"id": 1, "name": "1"}, "floating": True, "at": [0, 0], "size": [9, 9], "pid": 5}
        self.fake_hyprctl([window])
        self.assertEqual(self.ctl("ui", "open", "settings"), {"ok": True, "opened": "settings", "already": True})
        self.assertIn("address:0xab", next(c for c in self.calls("hyprctl") if c[0] == "eval")[1])
        self.assertEqual(self.sent(), [])

    def test_errors(self):
        self.answer("os-shell-ctl", "error this panel is not available\n", code=1)
        self.assertEqual(self.ctl("ui", "open", "drawer", ok=False)["error"], "os-shell openAppDrawer: this panel is not available")
        self.answer("os-shell-ctl", "os-shell-ctl: the shell is not running (No such file or directory)\n", code=3)
        self.assertEqual(self.ctl("ui", "open", "launcher", ok=False)["error"], "os-shell status: the shell is not running (No such file or directory)")
        self.answer("os-shell-ctl", "pong\n")
        self.assertIn("unexpected answer: pong", self.ctl("ui", "open", "launcher", ok=False)["error"])
        os.unlink(os.path.join(self.bin, "os-shell-ctl"))
        self.assertIn("os-shell-ctl is not installed", self.ctl("ui", "open", "launcher", ok=False)["error"])

    def test_peek_bar(self):
        self.ctl("ui", "peek-bar")
        self.assertEqual(self.sent(), [["peekBar"]])
        self.answer("os-shell-ctl", "error unknown command: peekBar\n", code=1)
        self.assertIn("cannot reveal its bar", self.ctl("ui", "peek-bar", ok=False)["error"])

    def test_nothing_calls_the_old_shell(self):
        for name in os.listdir(os.path.join(ROOT, "os_bridge")):
            if name.endswith(".py"):
                with open(os.path.join(ROOT, "os_bridge", name)) as f:
                    self.assertNotRegex(f.read(), r"""["'`]qs\b|qs ipc|Quickshell|\.qml""", name)


class Snapshots(Sandboxed):
    def setUp(self):
        super().setUp()
        self.answer("hyprctl", "ok\n")
        self.write(".config/hypr/a.lua", "one")
        self.write(".config/hypr/sub/b.lua", "two")
        os.symlink("a.lua", os.path.join(self.home, ".config/hypr/link"))
        self.write("dotfiles/agent/config.json", "one")
        os.symlink(os.path.join(self.home, "dotfiles/agent"), os.path.join(self.home, ".config/os-agent"))

    def test_round_trip(self):
        made = self.ctl("system", "snapshot", "before / my change!")
        self.assertRegex(made["id"], r"^\d{8}-\d{6}-before-my-change$")
        self.assertEqual((made["saved"], made["missing"]), (["hypr", "os-agent"], []))

        untouched = os.stat(os.path.join(self.home, ".config/hypr/a.lua")).st_ino
        self.write(".config/hypr/sub/b.lua", "changed")
        self.write(".config/hypr/new/c.lua", "added")
        os.unlink(os.path.join(self.home, ".config/hypr/link"))
        self.write("dotfiles/agent/config.json", "changed")

        back = self.ctl("system", "rollback", made["id"])
        self.assertEqual(back["restored"], {"hypr": {"changed": 2, "removed": 1}, "os-agent": {"changed": 1, "removed": 0}})
        self.assertEqual(self.read(".config/hypr/sub/b.lua"), "two")
        self.assertFalse(os.path.exists(os.path.join(self.home, ".config/hypr/new")))
        self.assertEqual(os.readlink(os.path.join(self.home, ".config/hypr/link")), "a.lua")
        self.assertEqual(os.stat(os.path.join(self.home, ".config/hypr/a.lua")).st_ino, untouched)
        self.assertTrue(os.path.islink(os.path.join(self.home, ".config/os-agent")))
        self.assertEqual(self.read("dotfiles/agent/config.json"), "one")
        self.assertNotIn("skipped", back)
        self.assertIn("reload_config", self.calls("hyprctl")[-1][-1])

        self.ctl("system", "rollback", back["undo"])
        self.assertEqual(self.read(".config/hypr/new/c.lua"), "added")
        self.assertEqual(len(self.ctl("system", "snapshots")["snapshots"]), 3)

    def test_only_what_the_snapshot_has_is_restored(self):
        """An old one: from before os-agent was there, and with the configuration of the shell that is gone"""
        made = ".local/state/os-snapshots/20260101-000000-old"
        self.write(f"{made}/manifest.json", '{"label":"old"}')
        self.write(f"{made}/hypr/a.lua", "old")
        self.write(f"{made}/quickshell/shell.qml", "qml")
        back = self.ctl("system", "rollback", "20260101-000000-old")
        self.assertEqual((set(back["restored"]), back["skipped"]), ({"hypr"}, ["quickshell"]))
        self.assertEqual(self.read(".config/hypr/a.lua"), "old")
        self.assertEqual(self.read("dotfiles/agent/config.json"), "one")
        self.assertFalse(os.path.exists(os.path.join(self.home, ".config/quickshell")))

    def test_same_second_and_bad_ids(self):
        ids = {self.ctl("system", "snapshot", "x")["id"] for _ in range(3)}
        self.assertEqual(len(ids), 3)
        for bad in ("nope", "..", "../../.config", ""):
            self.assertIn("no snapshot", self.ctl("system", "rollback", bad, ok=False)["error"])


class Hyprland(Sandboxed):
    def serve(self, answer):
        """A stand-in for the compositor's socket. Returns the list of what it receives."""
        folder = os.path.join(self.home, "run/hypr/test")
        os.makedirs(folder)
        server = socket.socket(socket.AF_UNIX)
        server.bind(os.path.join(folder, ".socket.sock"))
        server.listen()
        received = []
        self.env.update(HYPRLAND_INSTANCE_SIGNATURE="test", WAYLAND_DISPLAY="wayland-test")

        def loop():
            while True:
                try:
                    peer = server.accept()[0]
                except OSError:
                    return
                with peer:
                    received.append(peer.recv(65536).decode())
                    answer(peer)

        thread = threading.Thread(target=loop, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(server.close)
        self.addCleanup(server.shutdown, socket.SHUT_RDWR)
        return received

    def test_a_late_answer_does_not_repeat_the_command(self):
        received = self.serve(lambda peer: peer.recv(1))  # reads on until the client gives up
        result = self.ctl("window", "close", "0xabc", ok=False)
        self.assertIn("did not answer", result["error"])
        self.assertEqual(len(received), 1)
        self.assertEqual(self.calls("hyprctl"), [])


class Clipboard(Sandboxed):
    def setUp(self):
        super().setUp()
        self.answer("hyprctl", "{}")

    def test_restored_when_the_paste_fails(self):
        self.answer("wl-paste", "text/plain\n")
        self.answer("os-input", "", 1)
        self.ctl("input", "type", "한글", ok=False)
        self.assertEqual(self.calls("wl-copy"), [["--type", "text/plain;charset=utf-8"], ["--type", "text/plain"]])

    def test_passwords_are_not_put_back(self):
        self.answer("wl-paste", "text/plain\nx-kde-passwordManagerHint\n")
        self.assertFalse(self.ctl("input", "type", "한글")["clipboardRestored"])
        self.assertEqual(self.calls("wl-copy"), [["--type", "text/plain;charset=utf-8"]])


class Audit(Sandboxed):
    def test_entries(self):
        self.answer("wpctl", "Volume: 0.5\n")
        self.ctl("system", "volume", "set", 50)
        self.ctl("input", "clipboard-set", "hunter2")
        self.ctl("system", "volume", "set", "x", ok=False)
        first, second, third = self.audit()
        self.assertEqual(set(first), {"ts", "source", "action", "args", "ok", "duration_ms"})
        self.assertEqual((first["source"], first["action"], first["args"], first["ok"]), ("cli", "system.volume", {"action": "set", "value": "50"}, True))
        self.assertEqual(second["args"], {"text": "<7 chars>"})
        self.assertNotIn("hunter2", self.read(".local/state/os-agent-audit.jsonl"))
        self.assertFalse(third["ok"])
        self.assertIn("not a percentage", third["error"])
        self.assertEqual(os.stat(os.path.join(self.home, ".local/state/os-agent-audit.jsonl")).st_mode & 0o777, 0o600)

    def test_arguments_that_are_not_utf8(self):
        done = subprocess.run([f"{BUILD}/os-ctl", "ui", "notify", b"\xff"], env=self.env, capture_output=True, timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, b""))
        done = subprocess.run([f"{BUILD}/os-ctl", "input", "clipboard-set", b"\xff"], env=self.env, capture_output=True, timeout=30)
        self.assertEqual((json.loads(done.stdout)["preview"], done.stderr), ("?", b""))

    def test_tail(self):
        self.write(".local/state/os-agent-audit.jsonl", "".join(f'{{"n": {n}, "pad": "{"x" * 500}"}}\n' for n in range(400)))
        self.assertEqual([e["n"] for e in self.ctl("audit", "--lines", 200)["entries"]], list(range(200, 400)))

    def test_concurrent_writers(self):
        self.answer("wpctl", "Volume: 0.5\n")
        running = [subprocess.Popen([f"{BUILD}/os-ctl", "system", "volume", "set", str(n)], env=self.env, stdout=subprocess.DEVNULL) for n in range(12)]
        self.assertEqual([p.wait(30) for p in running], [0] * 12)
        self.assertEqual(sorted(int(e["args"]["value"]) for e in self.audit()), list(range(12)))


class Helpers(unittest.TestCase):
    def test_lua_quoting(self):
        self.assertEqual(hypr.quote('a"b\\c\n한'), '"a\\034b\\092c\\010한"')

    def test_nested_secrets(self):
        self.assertEqual(audit.summarize({"a": {"text": "abc"}, "b": None, "c": "x" * 999})["a"], {"text": "<3 chars>"})

    def test_desktop_exec(self):
        self.assertEqual(apps._entry_argv({"Exec": 'app --name="My App" %U --x=%f 100%%'}), ["app", "--name=My App", "--x=", "100%"])
        self.assertEqual(apps._entry_argv({"Exec": "htop", "Terminal": "true"}), ["kitty", "-e", "htop"])

    def test_resolve(self):
        self.assertEqual(apps.resolve("sh -c true")[0], ["sh", "-c", "true"])
        self.assertEqual(apps.resolve("true && true")[0], ["sh", "-c", "true && true"])
        self.assertEqual(apps.resolve(["sh", "-c", "a b"])[0], ["sh", "-c", "a b"])


class OsInputArguments(unittest.TestCase):
    def test_usage_errors(self):
        for args in (["move", "1"], ["click", "1"], ["drag", "1", "2", "3"], ["move", "a", "b"], ["fly"], ["click", "--button", "x"], ["scroll", "0", "9999"], ["type"], ["key"], ["move", "--extent", "0x5", "1", "1"], []):
            done = subprocess.run([f"{BUILD}/os-input", *args], capture_output=True, env={"PATH": "/usr/bin"})
            self.assertEqual(done.returncode, 2, args)


if __name__ == "__main__":
    unittest.main()
