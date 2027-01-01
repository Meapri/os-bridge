import json
import os
import subprocess
import sys
import unittest

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__))]
from helpers import BUILD, Sandboxed  # noqa: E402

TOOLS = {
    "os_state_snapshot", "os_context_read", "os_screen_capture", "os_a11y_tree", "os_a11y_find", "os_a11y_act", "os_window_action",
    "os_agent_space", "os_app_launch", "os_input_pointer", "os_input_keyboard", "os_system_control", "os_ui_control", "os_config_snapshot",
}  # fmt: skip


class Client:
    def __init__(self, env=None):
        self.process = subprocess.Popen([f"{BUILD}/os-bridge-mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
        self.last = 0

    def send(self, line):
        self.process.stdin.write(line + "\n")
        self.process.stdin.flush()

    def receive(self):
        return json.loads(self.process.stdout.readline())

    def notify(self, method):
        self.send(json.dumps({"jsonrpc": "2.0", "method": method}))

    def request(self, method, **params):
        self.last += 1
        self.send(json.dumps({"jsonrpc": "2.0", "id": self.last, "method": method, "params": params}))
        reply = self.receive()
        assert reply["id"] == self.last and reply["jsonrpc"] == "2.0", reply
        return reply

    def start(self, version="2025-06-18"):
        reply = self.request("initialize", protocolVersion=version, capabilities={}, clientInfo={"name": "test", "version": "0"})
        self.notify("notifications/initialized")
        return reply["result"]

    def call(self, tool, **arguments):
        result = self.request("tools/call", name=tool, arguments=arguments)["result"]
        return result["isError"], json.loads(result["content"][-1]["text"])

    def close(self):
        self.process.stdin.close()
        self.process.stdout.close()
        return self.process.wait(5)


def check_schema(case, schema, where):
    """A strict reading of the JSON Schema keywords the tools use"""
    kinds = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
    case.assertTrue(set(kinds) <= {"string", "integer", "number", "boolean", "array", "object"}, where)
    known = {"type", "description", "enum", "minimum", "maximum", "items", "minItems", "maxItems", "properties", "required", "additionalProperties"}
    case.assertTrue(set(schema) <= known, where)
    if "enum" in schema:
        case.assertEqual(len(schema["enum"]), len(set(schema["enum"])), where)
    if "array" in kinds:
        check_schema(case, schema["items"], f"{where}[]")
    if "object" in kinds:
        case.assertTrue(set(schema["required"]) <= set(schema["properties"]), where)
        for name, sub in schema["properties"].items():
            check_schema(case, sub, f"{where}.{name}")


class Protocol(Sandboxed):
    def setUp(self):
        super().setUp()
        self.client = Client(self.env)
        self.addCleanup(self.client.close)

    def test_initialize(self):
        result = self.client.start()
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(result["serverInfo"]["name"], "os-bridge")
        self.assertIn("tools", result["capabilities"])
        self.assertEqual(self.client.request("ping")["result"], {})

    def test_unknown_version_gets_ours(self):
        self.assertEqual(self.client.start("1999-01-01")["protocolVersion"], "2025-11-25")

    def test_tools_list(self):
        self.client.start()
        tools = self.client.request("tools/list")["result"]["tools"]
        self.assertEqual({t["name"] for t in tools}, TOOLS)
        self.assertEqual(len(tools), 14)
        for t in tools:
            self.assertTrue(t["description"])
            self.assertEqual(t["inputSchema"]["type"], "object")
            check_schema(self, t["inputSchema"], t["name"])
        try:
            import jsonschema
        except ImportError:
            return
        for t in tools:
            jsonschema.Draft202012Validator.check_schema(t["inputSchema"])

    def test_errors(self):
        c = self.client
        c.start()
        c.send("{nonsense")
        self.assertEqual(c.receive()["error"]["code"], -32700)
        c.send("[]")
        self.assertEqual(c.receive()["error"]["code"], -32600)
        self.assertEqual(c.request("no/such")["error"]["code"], -32601)
        self.assertEqual(c.request("tools/call", name="nope")["error"]["code"], -32602)
        c.notify("notifications/whatever")  # must not be answered
        self.assertIn("result", c.request("ping"))

    def test_arguments_are_checked(self):
        self.client.start()
        for tool, arguments, message in (
            ("os_window_action", {}, "missing argument: action"),
            ("os_window_action", {"action": "explode"}, "must be one of"),
            ("os_window_action", {"action": "focus"}, "focus needs address"),
            ("os_input_pointer", {"action": "move", "x": "1", "y": 2}, "x must be number"),
            ("os_input_pointer", {"action": "click", "double": 1}, "double must be boolean"),
            ("os_agent_space", {"action": "cleanup", "workspace": 5}, "at least 90"),
            ("os_state_snapshot", {"bogus": 1}, "unknown argument"),
            ("os_screen_capture", {"region": [1, 2, 3]}, "must have 4 items"),
        ):
            failed, result = self.client.call(tool, **arguments)
            self.assertTrue(failed)
            self.assertIn(message, result["error"])
        self.assertEqual(self.calls("os-input"), [])
        self.assertTrue(all(e["source"] == "mcp" and not e["ok"] for e in self.audit()))

    def test_actions_reach_the_system(self):
        self.answer("wpctl", "Volume: 0.20\n")
        self.client.start()
        self.assertEqual(self.client.call("os_system_control", setting="volume", value=20), (False, {"ok": True, "volume": {"percent": 20, "muted": False}}))
        self.assertFalse(self.client.call("os_input_keyboard", action="clipboard-set", text="secret")[0])
        self.assertEqual([(e["action"], e["ok"]) for e in self.audit()], [("os_system_control", True), ("os_input_keyboard", True)])
        self.assertNotIn("secret", json.dumps(self.audit()))

    def test_shell_actions(self):
        self.answer("os-shell-ctl", '{"open":["launcher"]}\n')
        self.client.start()
        self.assertEqual(self.client.call("os_ui_control", action="open", target="launcher"), (False, {"ok": True, "opened": "launcher", "already": True}))
        self.assertEqual(self.client.call("os_ui_control", action="open", target="overview"), (False, {"ok": True, "opened": "overview", "via": "openOverview"}))
        self.assertEqual(self.calls("os-shell-ctl"), [["status"], ["status"], ["openOverview", "all"]])
        self.assertEqual(self.client.call("os_system_control", setting="bar-edge", value="right"), (False, {"ok": True, "barEdge": "right", "barAutoHide": True}))
        self.assertEqual(self.client.call("os_system_control", setting="bar-autohide", value="off"), (False, {"ok": True, "barEdge": "right", "barAutoHide": False}))

    def test_survives_odd_json(self):
        self.client.start()
        self.assertIn("unknown argument", self.client.call("os_state_snapshot", **{"half \ud83d": 1})[1]["error"])
        self.assertEqual(self.client.call("os_input_keyboard", action="clipboard-set", text="half \ud83d")[1]["preview"], "half ?")
        self.client.send("[" * 200_000)
        self.assertEqual(self.client.receive()["error"]["code"], -32700)
        self.assertEqual(self.client.request("ping")["result"], {})

    def test_exits_with_its_client(self):
        self.client.start()
        self.assertEqual(self.client.close(), 0)


@unittest.skipUnless(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"), "needs a running Hyprland session")
class LiveSession(unittest.TestCase):
    """Read-only calls against the real desktop, recorded in the real audit log"""

    LOG = os.path.expanduser("~/.local/state/os-agent-audit.jsonl")

    def test_read_only_tools(self):
        before = os.path.getsize(self.LOG) if os.path.exists(self.LOG) else 0
        client = Client()
        self.addCleanup(client.close)
        client.start()
        failed, state = client.call("os_state_snapshot")
        self.assertFalse(failed, state)
        self.assertEqual(set(state["windows"]), {"big_canvas", "middle_floating", "little_bubble", "agent_spaces"})
        for key in ("monitors", "focusedWorkspace", "barEdge", "barAutoHide", "theme", "ime", "volume", "brightness", "wifi", "battery", "powerProfile"):
            self.assertIn(key, state)
        failed, context = client.call("os_context_read")
        self.assertFalse(failed, context)
        self.assertTrue({"activeWindow", "selection", "clipboard", "focusedWorkspace"} <= set(context))
        with open(self.LOG) as f:
            f.seek(before)
            entries = [json.loads(line) for line in f]
        mine = [e["action"] for e in entries if e["source"] == "mcp" and e["ok"]]
        self.assertTrue({"os_state_snapshot", "os_context_read"} <= set(mine), entries)


if __name__ == "__main__":
    unittest.main()
