import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from astrix.cli.lsp_server import token_end, uri_to_path


class LspClient:
    """Tiny LSP client that talks to `python -m astrix.cli.lsp_server` over pipes."""

    def __init__(self):
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        self.proc = subprocess.Popen([sys.executable, "-m", "astrix.cli.lsp_server"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
        self.messages: "queue.Queue[dict]" = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self.next_id = 0

    def _read(self):
        out = self.proc.stdout
        while True:
            headers = {}
            while True:
                line = out.readline()
                if not line:
                    return
                line = line.decode().strip()
                if not line:
                    break
                k, v = line.split(":", 1)
                headers[k.lower()] = v.strip()
            body = out.read(int(headers["content-length"]))
            self.messages.put(json.loads(body.decode("utf-8")))

    def send(self, method, params=None, request=False):
        msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if request:
            self.next_id += 1
            msg["id"] = self.next_id
        body = json.dumps(msg, ensure_ascii=False).encode("utf-8")
        self.proc.stdin.write(b"Content-Length: %d\r\nContent-Type: application/vscode-jsonrpc; charset=utf-8\r\n\r\n" % len(body) + body)
        self.proc.stdin.flush()
        return msg.get("id")

    def wait_for(self, predicate, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                msg = self.messages.get(timeout=max(0.05, deadline - time.time()))
            except queue.Empty:
                break
            if predicate(msg):
                return msg
        raise AssertionError("expected message did not arrive")

    def diagnostics_for(self, uri, timeout=30):
        msg = self.wait_for(lambda m: m.get("method") == "textDocument/publishDiagnostics"
                            and m["params"]["uri"] == uri, timeout)
        return msg["params"]["diagnostics"]

    def close(self):
        try:
            rid = self.send("shutdown", request=True)
            self.wait_for(lambda m: m.get("id") == rid, 10)
            self.send("exit")
            self.proc.wait(10)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()


class HelpersTest(unittest.TestCase):
    def test_token_end(self):
        self.assertEqual(token_end("    return undefined_name", 11), 25)
        self.assertEqual(token_end("x = (", 4), 5)
        self.assertEqual(token_end("", 0), 1)

    def test_uri_to_path(self):
        self.assertIsNone(uri_to_path("untitled:Untitled-1"))
        if os.name == "nt":
            self.assertEqual(uri_to_path("file:///c%3A/Users/a%20b/x.py"), os.path.normpath("c:/Users/a b/x.py"))
        else:
            self.assertEqual(uri_to_path("file:///home/a%20b/x.py"), "/home/a b/x.py")


class LspProtocolTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="assay-lsp-")
        os.makedirs(os.path.join(self.tmp, ".git"))
        self.path = os.path.join(self.tmp, "app.py")
        self.uri = Path(self.path).as_uri()
        self.client = LspClient()
        rid = self.client.send("initialize", {"processId": None, "rootUri": None, "capabilities": {},
                                              "initializationOptions": {"debounceMs": 50}}, request=True)
        self.init = self.client.wait_for(lambda m: m.get("id") == rid)
        self.client.send("initialized")

    def tearDown(self):
        self.client.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_initialize(self):
        caps = self.init["result"]["capabilities"]
        self.assertEqual(caps["textDocumentSync"]["change"], 1)
        self.assertEqual(self.init["result"]["serverInfo"]["name"], "Softably Assay")

    def test_open_change_close(self):
        # non-ASCII text checks that Content-Length is counted in bytes
        self.client.send("textDocument/didOpen", {"textDocument": {
            "uri": self.uri, "languageId": "python", "version": 1,
            "text": "# ğüşçö\ndef f():\n    return undefined_name\n"}})
        diags = self.client.diagnostics_for(self.uri)
        self.assertEqual([d["code"] for d in diags], ["PY_UNDEFINED_SYMBOL"])
        self.assertEqual(diags[0]["range"]["start"], {"line": 2, "character": 11})  # 0-based in LSP
        self.assertEqual(diags[0]["range"]["end"]["character"], 25)
        self.assertEqual(diags[0]["source"], "Softably Assay")

        # live edit: fixed text clears the problem (only the newest version is reported)
        self.client.send("textDocument/didChange", {"textDocument": {"uri": self.uri, "version": 2},
                                                    "contentChanges": [{"text": "x = 1\ny = x + \n"}]})
        self.client.send("textDocument/didChange", {"textDocument": {"uri": self.uri, "version": 3},
                                                    "contentChanges": [{"text": "x = 1\ny = x + 1\n"}]})
        msg = self.client.wait_for(lambda m: m.get("method") == "textDocument/publishDiagnostics")
        self.assertEqual(msg["params"].get("version"), 3)
        self.assertEqual(msg["params"]["diagnostics"], [])

        self.client.send("textDocument/didClose", {"textDocument": {"uri": self.uri}})
        self.assertEqual(self.client.diagnostics_for(self.uri), [])

    def test_policy_applies(self):
        with open(os.path.join(self.tmp, ".assay.toml"), "w", encoding="utf-8") as fh:
            fh.write('[rules]\nPY_UNDEFINED_SYMBOL = "warning"\n')
        self.client.send("textDocument/didOpen", {"textDocument": {
            "uri": self.uri, "languageId": "python", "version": 1, "text": "print(nope)\n"}})
        diags = self.client.diagnostics_for(self.uri)
        self.assertEqual([(d["code"], d["severity"]) for d in diags], [("PY_UNDEFINED_SYMBOL", 2)])

    def test_unknown_request_gets_an_error_not_silence(self):
        rid = self.client.send("textDocument/hover", {"textDocument": {"uri": self.uri},
                                                      "position": {"line": 0, "character": 0}}, request=True)
        msg = self.client.wait_for(lambda m: m.get("id") == rid)
        self.assertEqual(msg["error"]["code"], -32601)

    def test_unsupported_language_publishes_nothing_harmful(self):
        uri = Path(os.path.join(self.tmp, "notes.md")).as_uri()
        self.client.send("textDocument/didOpen", {"textDocument": {
            "uri": uri, "languageId": "markdown", "version": 1, "text": "# hi"}})
        self.assertEqual(self.client.diagnostics_for(uri), [])


if __name__ == "__main__":
    unittest.main()
