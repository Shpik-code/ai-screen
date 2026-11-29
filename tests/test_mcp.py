"""MCP server: protocol handshake, tool list, blocked commands, image attachment (no screen access)."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
sys.path.insert(0, SCRIPTS)

import mcp_server  # noqa: E402


def talk(*requests):
    lines = "".join(json.dumps(r) + "\n" for r in requests)
    p = subprocess.run([sys.executable, os.path.join(SCRIPTS, "mcp_server.py")], input=lines, capture_output=True,
                       text=True, encoding="utf-8", timeout=60)
    return [json.loads(x) for x in p.stdout.splitlines() if x.strip()]


class ProtocolTest(unittest.TestCase):
    def test_handshake_and_tools(self):
        out = talk({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                   {"jsonrpc": "2.0", "method": "notifications/initialized"},
                   {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                   {"jsonrpc": "2.0", "id": 3, "method": "nope"})
        self.assertEqual([m["id"] for m in out], [1, 2, 3])  # the notification gets no answer
        self.assertEqual(out[0]["result"]["serverInfo"]["name"], "ai-screen")
        self.assertEqual({t["name"] for t in out[1]["result"]["tools"]}, {"screen", "screen_batch", "screen_guide"})
        self.assertEqual(out[2]["error"]["code"], -32601)

    def test_bad_json_does_not_kill_the_server(self):
        p = subprocess.run([sys.executable, os.path.join(SCRIPTS, "mcp_server.py")],
                           input='{oops\n{"jsonrpc":"2.0","id":7,"method":"ping"}\n', capture_output=True,
                           text=True, encoding="utf-8", timeout=60)
        msgs = [json.loads(x) for x in p.stdout.splitlines()]
        self.assertEqual(msgs[0]["error"]["code"], -32700)
        self.assertEqual(msgs[1], {"jsonrpc": "2.0", "id": 7, "result": {}})


class ToolTest(unittest.TestCase):
    def test_app_and_internal_commands_are_blocked(self):
        for cmd in ("ui", "_app", "_overlay --x", "batch"):
            r = mcp_server.call_tool("screen", {"command": cmd})
            self.assertTrue(r["isError"])
            self.assertIn("not available", r["content"][0]["text"])

    def test_guide_is_the_skill_text(self):
        r = mcp_server.call_tool("screen_guide", {})
        self.assertIn("ai-screen", r["content"][0]["text"])

    def test_exit_4_is_not_an_error_and_images_are_attached(self):
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
            f.write(b"\xff\xd8fakejpeg")
        try:
            with mock.patch.object(mcp_server, "_run", return_value=(4, f"image: {f.name}\nnot met", "")), \
                    mock.patch.object(mcp_server, "_shot_dir", lambda: os.path.dirname(os.path.realpath(f.name))):
                r = mcp_server.call_tool("screen", {"command": "expect --text X"})
        finally:
            os.remove(f.name)
        self.assertFalse(r["isError"])
        self.assertEqual(r["content"][1]["type"], "image")
        self.assertEqual(r["content"][1]["mimeType"], "image/jpeg")
        self.assertIn("[exit 4]", r["content"][0]["text"])

    def test_batch_passes_steps_on_stdin(self):
        with mock.patch.object(mcp_server, "_run", return_value=(0, "ok", "")) as run:
            mcp_server.call_tool("screen_batch", {"steps": "see\nfind X"})
        run.assert_called_once_with(["batch"], "see\nfind X")


if __name__ == "__main__":
    unittest.main()
