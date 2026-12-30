"""End-to-end tests. Run through run.sh: they need, and stay inside, its private Hyprland."""

import json
import os
import shutil
import struct
import subprocess
import time
import unittest

ROOT = os.environ["ROOT"]
OUT = "/tmp/out"
PROBE = f"python3 {ROOT}/tests/sandbox/probe.py"
HANUL = shutil.which("hanul-ime", path=os.path.expanduser("~/.local/bin"))


def ctl(*args, ok=True):
    done = subprocess.run(["os-ctl", *map(str, args)], capture_output=True, text=True, timeout=60)
    try:
        result = json.loads(done.stdout)
    except ValueError:
        raise AssertionError(f"os-ctl {args}: {done.stdout!r} {done.stderr!r}") from None
    if ok is not None:
        assert result["ok"] is ok, f"os-ctl {args}: {result}"
        assert done.returncode == (0 if ok else 1)
    return result


def hypr(what):
    return json.loads(subprocess.run(["hyprctl", "-j", what], capture_output=True, text=True).stdout)


def until(check, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    return check()


class Probe:
    """One probe window and the events it has logged"""

    def __init__(self, name, start=True):
        self.path = f"{OUT}/{name}.jsonl"
        open(self.path, "w").close()
        self.mark = 0
        self.app_id = f"test.osbridge.{name}"
        self.command = f"{PROBE} {self.path} {self.app_id}"
        if start:
            self.process = subprocess.Popen(self.command.split(), stderr=open(f"{OUT}/{name}.stderr", "w"))
            assert self.wait("ready", seconds=15), f"{name} did not start"
            found = until(lambda: [c["address"] for c in hypr("clients") if c["class"] == self.app_id])
            assert found, f"{name} has no window: {hypr('clients')} {hypr('monitors')} exit code {self.process.poll()}"
            self.window = found[0]

    def all(self):
        with open(self.path) as f:
            return [json.loads(line) for line in f if line.endswith("\n")]

    def reset(self):
        self.mark = len(self.all())

    def events(self, kind):
        return [e for e in self.all()[self.mark :] if e["ev"] == kind]

    def wait(self, kind, count=1, seconds=3):
        until(lambda: len(self.events(kind)) >= count, seconds)
        return self.events(kind)

    def text(self):
        return (self.events("text") or [{"text": None}])[-1]["text"]

    def stop(self):
        self.process.kill()
        self.process.wait()
        until(lambda: all(c["address"] != self.window for c in hypr("clients")))


class WithProbe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.probe = Probe(cls.__name__)
        cls.addClassCleanup(cls.probe.stop)

    def setUp(self):
        self.probe.reset()

    def box(self):
        return next(w["box"] for w in ctl("window", "list")["windows"] if w["address"] == self.probe.window)


class Pointer(WithProbe):
    def test_move(self):
        self.assertEqual(ctl("input", "move", 500, 420)["cursor"], [500, 420])
        x, y, *_ = self.box()
        last = self.probe.wait("motion")[-1]
        self.assertAlmostEqual(last["x"] + x, 500, delta=1)
        self.assertAlmostEqual(last["y"] + y, 420, delta=1)

    def test_move_extent(self):
        subprocess.run(["os-input", "move", "--extent", "1000x1000", "250", "500"], check=True)
        pos = hypr("cursorpos")
        self.assertEqual((pos["x"], pos["y"]), (320, 400))

    def test_outside(self):
        self.assertIn("not on any monitor", ctl("input", "move", 9999, 5, ok=False)["error"])

    def test_buttons(self):
        for name, code in (("left", 1), ("middle", 2), ("right", 3)):
            self.probe.reset()
            ctl("input", "click", 500, 450, "--button", name)
            self.assertEqual([e["button"] for e in self.probe.wait("press")], [code])
            self.assertEqual(len(self.probe.wait("release")), 1)

    def test_click_in_place(self):
        ctl("input", "move", 520, 460)
        self.probe.reset()
        ctl("input", "click")
        self.assertEqual(len(self.probe.wait("press")), 1)

    def test_double_click(self):
        time.sleep(0.6)
        ctl("input", "click", 600, 500, "--double")
        self.assertEqual([e["n"] for e in self.probe.wait("press", 2)], [1, 2])

    def test_modified_click(self):
        ctl("input", "click", 640, 520, "--mods", "Ctrl+Shift")
        self.assertEqual(self.probe.wait("press")[0]["mods"], 1 | 4)

    def test_drag(self):
        ctl("input", "drag", 300, 400, 700, 600, "--steps", 8)
        release = self.probe.wait("release")[0]
        press = self.probe.events("press")[0]
        self.assertAlmostEqual(release["x"] - press["x"], 400, delta=1)
        self.assertAlmostEqual(release["y"] - press["y"], 200, delta=1)
        between = [e for e in self.probe.events("motion") if press["t"] < e["t"] < release["t"]]
        self.assertGreaterEqual(len(between), 4)  # GTK merges motion within a frame

    def test_scroll(self):
        ctl("input", "scroll", -1, 3, 500, 500)
        self.probe.wait("scroll", 4)
        self.assertEqual(sum(e["dy"] for e in self.probe.events("scroll")), 3)
        self.assertEqual(sum(e["dx"] for e in self.probe.events("scroll")), -1)


class Keyboard(WithProbe):
    def setUp(self):
        ctl("input", "click", 500, 500)  # the drawing area
        super().setUp()

    def keys(self, count):
        return [(e["name"], e["mods"]) for e in self.probe.wait("key", count) if not e["name"].endswith(("_L", "_R"))]

    def test_combos(self):
        ctl("input", "key", "Return", "Escape", "Ctrl+c", "Ctrl+Shift+t", "?", "Alt+Tab", "F5", "Page_Down")
        self.assertEqual(self.keys(13), [("Return", 0), ("Escape", 0), ("c", 4), ("T", 5), ("question", 1), ("Tab", 8), ("F5", 0), ("Page_Down", 0)])

    def test_repeat(self):
        ctl("input", "key", "Down", "--repeat", 5)
        self.assertEqual(self.keys(5), [("Down", 0)] * 5)

    def test_unknown_key(self):
        self.assertIn("unknown key", ctl("input", "key", "Nope", ok=False)["error"])

    def test_compositor_shortcut(self):
        ctl("input", "key", "Super+Space")
        self.assertTrue(until(lambda: os.path.exists(f"{OUT}/super-space")))


class Typing(WithProbe):
    def setUp(self):
        ctl("a11y", "act", self.probe.app_id_name, "Name field", "--action", "set-text", "--text", "")
        x, y, w, h = ctl("a11y", "find", "Name field")["nodes"][0]["box"]
        ctl("input", "click", x + w // 2, y + h // 2)
        super().setUp()

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.probe.app_id_name = "probe"

    def expect(self, text):
        until(lambda: self.probe.text() == text)
        self.assertEqual(self.probe.text(), text)

    def test_ascii(self):
        text = "Hello, World! ~`@#$%^&*()_+-={}[]|\\:;\"'<>,.?/ 0123456789"
        self.assertEqual(ctl("input", "type", text)["method"], "keys")
        self.expect(text)

    def test_unicode_paste_restores_clipboard(self):
        ctl("input", "clipboard-set", "keep me")
        self.assertEqual(ctl("input", "type", "한글 입력 → é 😀")["method"], "paste")
        self.expect("한글 입력 → é 😀")
        self.assertEqual(ctl("context", "read")["clipboard"], "keep me")

    def test_unicode_keys(self):
        text = "다람쥐 헌 쳇바퀴에 타고파. The quick brown fox 가나다라마바사아자차카타파하 거너더러머버서어저처커터퍼허 고노도로모보소오조초코토포호 é✓"
        ctl("input", "type", text, "--method", "keys")
        self.expect(text)

    def test_leading_dash(self):
        ctl("input", "type", "--", "--help -")
        self.expect("--help -")

    @unittest.skipUnless(HANUL, "hanul-ime is not installed")
    def test_hangul_mode(self):
        ime = subprocess.Popen([HANUL], stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (ime.kill(), ime.wait()))
        self.assertTrue(until(lambda: ctl("input", "ime", "hangul", ok=None)["ok"]))
        self.assertEqual(ctl("state", "snapshot")["ime"]["mode"], "hangul")
        time.sleep(0.3)
        ctl("input", "type", "hello world")
        self.expect("hello world")
        self.assertEqual(ctl("state", "snapshot")["ime"]["mode"], "hangul")
        ctl("input", "type", " 안녕")
        self.expect("hello world 안녕")


class Accessibility(WithProbe):
    def test_tree(self):
        nodes = ctl("a11y", "tree", "--app", "probe")["nodes"]
        button = next(n for n in nodes if n["name"] == "Press Me")
        self.assertEqual(button["role"], "button")
        self.assertTrue(button["actions"])
        self.assertIn("Name field", [n["name"] for n in nodes])
        self.assertEqual(len(ctl("a11y", "tree", "--limit", 2)["nodes"]), 2)

    def test_box_is_where_the_pointer_hits(self):
        for arrange in ("dock", "float"):
            ctl("window", arrange, self.probe.window)
            time.sleep(0.3)
            self.probe.reset()
            x, y, w, h = ctl("a11y", "find", "press me")["nodes"][0]["box"]
            ctl("input", "click", x + 3, y + 3)
            ctl("input", "click", x + w - 3, y + h - 3)
            self.assertEqual(len(self.probe.wait("button-clicked", 2, 2)), 2, arrange)
        ctl("window", "dock", self.probe.window)

    def test_act(self):
        ctl("a11y", "act", "probe", "Press Me")
        self.assertTrue(self.probe.wait("button-clicked"))
        ctl("a11y", "act", "probe", "Name field", "--action", "set-text", "--text", "접근성")
        self.assertTrue(until(lambda: self.probe.text() == "접근성"))
        # GTK4 does not let assistive tools move the focus; the answer has to say what works instead
        self.assertIn("os-ctl input click", ctl("a11y", "act", "probe", "Name field", "--action", "focus", ok=False)["hint"])

    def test_failures(self):
        self.assertIn("nothing matches", ctl("a11y", "act", "probe", "No such thing", ok=False)["error"])
        self.assertEqual({n["app"] for n in ctl("a11y", "tree", "--app", self.probe.window)["nodes"]}, {"python3"})
        self.assertIn("no accessible app", ctl("a11y", "tree", "--app", "nonexistent", ok=False)["error"])


class Windows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.a, cls.b = Probe("WinA"), Probe("WinB")
        cls.addClassCleanup(cls.a.stop)
        cls.addClassCleanup(cls.b.stop)

    def tier(self, probe):
        return next(w for w in ctl("window", "list")["windows"] if w["address"] == probe.window)["tier"]

    def test_float_and_dock(self):
        w = ctl("window", "float", self.a.window)["window"]
        self.assertEqual((w["tier"], w["focused"]), ("middle_floating", True))
        x, y, width, height = w["box"]
        self.assertAlmostEqual(width, 1280 * 0.64, delta=4)
        self.assertAlmostEqual(x + width / 2, 640, delta=4)
        self.assertEqual(ctl("window", "dock", self.a.window)["window"]["tier"], "big_canvas")

    def test_width(self):
        for value in ("0.5", "0.75", "1.0"):
            w = ctl("window", "width", value, self.b.window)["window"]
            self.assertAlmostEqual(w["box"][2] / 1280, float(value), delta=0.04)
        ctl("window", "width", "cycle", self.b.window)
        self.assertAlmostEqual(ctl("window", "width", "0.5", self.b.window)["window"]["box"][2] / 1280, 0.5, delta=0.04)
        ctl("window", "width", "0.6", ok=False)

    def test_bubble(self):
        ctl("window", "focus", self.a.window)
        self.assertEqual(ctl("window", "bubble", "active")["window"]["tier"], "little_bubble")
        self.assertEqual(ctl("window", "pop-bubble")["window"]["address"], self.a.window)
        self.assertEqual(self.tier(self.a), "middle_floating")
        ctl("window", "bubble", self.a.window)
        ctl("window", "focus", self.a.window)
        self.assertEqual(self.tier(self.a), "middle_floating")
        ctl("window", "dock", self.a.window)
        self.assertIn("no window", ctl("window", "pop-bubble", ok=False)["error"])

    def test_move_space(self):
        ctl("window", "focus", self.b.window)
        self.assertEqual(ctl("window", "move-space", self.a.window, 3)["window"]["workspace"], "3")
        self.assertEqual(hypr("activeworkspace")["id"], 1)
        ctl("window", "move-space", self.a.window, 1)

    def test_bad_addresses(self):
        self.assertIn("not found", ctl("window", "focus", "0xdead", ok=False)["error"])
        self.assertIn("invalid", ctl("window", "close", '0x1") os.exit() --', ok=False)["error"])

    def test_pair(self):
        one, two = Probe("PairA", start=False), Probe("PairB", start=False)
        pair = ctl("window", "pair", one.command, two.command)["windows"]
        self.assertEqual([w["class"] for w in pair], [one.app_id, two.app_id])
        self.assertTrue(all(w["tier"] == "big_canvas" and abs(w["box"][2] / 1280 - 0.5) < 0.04 for w in pair), pair)
        for w in pair:
            self.assertTrue(ctl("window", "close", w["address"])["closed"])


class AgentSpaces(WithProbe):
    def launch(self, name, ws):
        agent = Probe(name, start=False)
        launched = ctl("agent-space", "launch", ws, *agent.command.split())
        self.assertEqual([w["workspace"] for w in launched["windows"]], [str(ws)], launched)
        agent.window = launched["windows"][0]["address"]
        self.addCleanup(lambda: ctl("agent-space", "cleanup", ws, ok=None))
        self.assertTrue(agent.wait("ready", seconds=15))
        return agent

    def undisturbed(self):
        self.assertEqual(hypr("activeworkspace")["id"], 1)
        self.assertEqual(hypr("activewindow")["address"], self.probe.window)

    def test_everything(self):
        ctl("window", "focus", self.probe.window)
        first, second = (ctl("agent-space", "alloc")["workspace"] for _ in range(2))
        self.assertEqual((first, second), (90, 91))
        agent = self.launch("Agent", first)
        self.undisturbed()
        self.assertIn(second, ctl("agent-space", "list")["reserved"])

        # Work in there without anything showing up on the user's screen
        ctl("a11y", "act", agent.app_id, "Press Me")
        self.assertTrue(agent.wait("button-clicked"))
        self.assertEqual(self.probe.events("button-clicked"), [])
        ctl("a11y", "act", agent.window, "Name field", "--action", "set-text", "--text", "written while hidden")
        shot = ctl("screen", "capture", "--window", agent.window, "--scale", 1, "--output", f"{OUT}/hidden.png")
        self.assertGreater(os.path.getsize(shot["path"]), 3000)
        self.undisturbed()

        # An app that is already running opens its window from the old process
        again = ctl("agent-space", "launch", second, *agent.command.split())
        self.assertEqual([w["workspace"] for w in again["windows"]], [str(second)], again)
        self.undisturbed()

        self.assertEqual(ctl("agent-space", "cleanup", second)["remaining"], [])
        w = ctl("agent-space", "bring", agent.window)["window"]
        self.assertEqual((w["tier"], w["workspace"], w["focused"]), ("middle_floating", "1", True))
        ctl("window", "move-space", agent.window, first)
        done = ctl("agent-space", "cleanup", first)
        self.assertEqual((done["closed"], done["remaining"]), (1, []))
        self.undisturbed()
        self.assertEqual(ctl("agent-space", "list")["spaces"], {})

    def test_limits(self):
        for ws in (89, 100, "1", "x"):
            self.assertIn("not an agent space", ctl("agent-space", "cleanup", ws, ok=False)["error"])
        self.assertIn("not in an agent space", ctl("agent-space", "bring", self.probe.window, ok=False)["error"])

    def test_app_launch(self):
        app = Probe("Launched", start=False)
        w = ctl("app", "launch", "--floating", *app.command.split())["windows"][0]
        self.assertEqual((w["tier"], w["class"]), ("middle_floating", app.app_id))
        ctl("window", "close", w["address"])
        self.assertIn("no app or command", ctl("app", "launch", "no-such-program", ok=False)["error"])


class Screen(WithProbe):
    def size(self, path):
        with open(path, "rb") as f:
            return struct.unpack(">II", f.read(24)[16:])

    def test_full(self):
        shot = ctl("screen", "capture")
        self.assertRegex(shot["path"], r"^/tmp/os-bridge-cap-.*\.png$")
        self.assertEqual((shot["width"], shot["height"], shot["scale"], shot["origin"]), (1920, 1200, 1.5, [0, 0]))
        self.assertEqual(self.size(shot["path"]), (1920, 1200))
        self.assertEqual(os.stat(shot["path"]).st_mode & 0o777, 0o600)

    def test_region_and_scale(self):
        shot = ctl("screen", "capture", "--region", "100,50,400,200", "--scale", 1, "--output", f"{OUT}/region.png")
        self.assertEqual((shot["width"], shot["height"], shot["origin"]), (400, 200, [100, 50]))

    def test_window(self):
        shot = ctl("screen", "capture", "--window", "active", "--scale", 1)
        w = next(w for w in ctl("window", "list")["windows"] if w["address"] == self.probe.window)
        self.assertEqual([*shot["origin"], shot["width"], shot["height"]], w["box"])


    def test_hidden_window_is_not_stale(self):
        ctl("window", "move-space", self.probe.window, 3)
        self.addCleanup(lambda: (ctl("window", "move-space", self.probe.window, 1), ctl("window", "focus", self.probe.window)))
        shoot = lambda name: open(ctl("screen", "capture", "--window", self.probe.window, "--output", f"{OUT}/{name}.png")["path"], "rb").read()
        before = shoot("before")
        ctl("a11y", "act", self.probe.window, "Name field", "--action", "set-text", "--text", "written while hidden")
        after = shoot("after")
        self.assertNotEqual(before, after)
        time.sleep(0.5)
        self.assertEqual(after, shoot("settled"))


class Mcp(WithProbe):
    def test_bare_environment(self):
        """Clients often start servers with next to no environment; the session has to be found"""
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "os_screen_capture", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "os_input_pointer", "arguments": {"action": "click", "x": 500, "y": 500}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "os_a11y_act", "arguments": {"app": "probe", "query": "Press Me"}}},
        ]
        env = {k: os.environ[k] for k in ("HOME", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "PATH")}
        done = subprocess.run(["os-bridge-mcp"], input="".join(json.dumps(r) + "\n" for r in requests), capture_output=True, text=True, env=env, timeout=60)
        replies = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4])
        for r in replies[1:]:
            self.assertFalse(r["result"]["isError"], r)
        image, text = replies[1]["result"]["content"]
        self.assertEqual(image["mimeType"], "image/png")
        self.assertEqual(json.loads(text["text"])["width"], 1280)
        self.assertTrue(self.probe.wait("press"))
        self.assertTrue(self.probe.wait("button-clicked"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
