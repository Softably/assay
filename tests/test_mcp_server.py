import json
import os
import subprocess
import sys
import tempfile
import unittest

from astrix.env import env
from astrix.mcp_server import TOOLS, tool_check_path, tool_verify_code

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def rpc(messages):
    """Sunucuyu ayrı süreçte başlatıp satır satır JSON-RPC konuşur."""
    proc = subprocess.run(
        [sys.executable, "-m", "astrix.mcp_server"],
        input="\n".join(json.dumps(m) for m in messages) + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=ROOT,
        timeout=60,
    )
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


class McpProtocolTests(unittest.TestCase):
    def test_initialize_and_list_tools(self):
        out = rpc([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ])
        self.assertEqual(len(out), 2)  # bildirime yanıt yok
        self.assertEqual(out[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(out[0]["result"]["serverInfo"]["name"], "softably-assay")
        names = {t["name"] for t in out[1]["result"]["tools"]}
        self.assertEqual(names, {"verify_code", "check_path", "run_tests"})

    def test_unknown_protocol_version_falls_back(self):
        out = rpc([{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}}])
        self.assertEqual(out[0]["result"]["protocolVersion"], "2025-06-18")

    def test_tools_call_returns_text_and_structured_content(self):
        out = rpc([{"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                    "params": {"name": "verify_code", "arguments": {"code": "print(undefined_thing)\n", "language": "python"}}}])
        result = out[0]["result"]
        self.assertFalse(result["isError"])
        self.assertTrue(result["content"][0]["text"].startswith("FAIL"))
        self.assertFalse(result["structuredContent"]["passed"])

    def test_unknown_method_and_tool(self):
        out = rpc([
            {"jsonrpc": "2.0", "id": 1, "method": "nope"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "nope", "arguments": {}}},
        ])
        self.assertEqual(out[0]["error"]["code"], -32601)
        self.assertEqual(out[1]["error"]["code"], -32602)


class McpToolTests(unittest.TestCase):
    def test_clean_python_passes(self):
        res = tool_verify_code({"code": "def add(a, b):\n    return a + b\n", "language": "python"})
        self.assertTrue(res["data"]["passed"])
        self.assertTrue(res["text"].startswith("PASS"))

    def test_secret_is_reported(self):
        code = 'KEY = "AKIA' + "ABCDEFGHIJKLMNOP" + '"\nprint(KEY)\n'
        res = tool_verify_code({"code": code, "language": "python"})
        self.assertFalse(res["data"]["passed"])
        self.assertIn("SEC003", res["text"])

    def test_check_path_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "ok.py"), "w", encoding="utf-8") as fh:
                fh.write("x = 1\n")
            with open(os.path.join(tmp, "bad.py"), "w", encoding="utf-8") as fh:
                fh.write("print(missing_name)\n")
            res = tool_check_path({"path": tmp})
        self.assertIn("bad.py", res["text"])
        self.assertEqual(len(res["data"]["files"]), 2)

    def test_tool_schemas_are_objects(self):
        for tool in TOOLS:
            self.assertEqual(tool["inputSchema"]["type"], "object")


class EnvAliasTests(unittest.TestCase):
    def test_new_name_wins_and_old_name_still_works(self):
        from unittest import mock

        with mock.patch.dict(os.environ, {"ASTRIX_DEMO_FLAG": "old"}, clear=False):
            self.assertEqual(env("DEMO_FLAG"), "old")
            with mock.patch.dict(os.environ, {"ASSAY_DEMO_FLAG": "new"}):
                self.assertEqual(env("DEMO_FLAG"), "new")
        self.assertEqual(env("DEMO_FLAG_UNSET", "dflt"), "dflt")


if __name__ == "__main__":
    unittest.main()
