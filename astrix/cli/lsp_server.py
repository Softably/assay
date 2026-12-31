"""
Softably Assay - Language Server (LSP over stdio).

Editors (VS Code, Cursor, Windsurf, Zed, Neovim...) start it with `assay-lsp` and get Assay's
diagnostics while typing:

  - didOpen / didSave       checked right away
  - didChange               checked after a short pause in typing (debounce)
  - didClose                diagnostics cleared

C# files inside a project are compiled with the project's other files and packages (Roslyn),
the project's `.assay.toml` policy decides which rules count, and test files are not scanned for
secrets. Checks run one at a time on a worker thread; only the newest text of each file is
checked.

initializationOptions (all optional):
    {"debounceMs": 500, "scanSecrets": true, "liveChecks": true}

With "liveChecks": false, files are only checked on open and save.
"""

import json
import logging
import os
import sys
import threading
from typing import Any, BinaryIO, Dict, Optional
from urllib.parse import unquote, urlparse

from astrix import __version__

logging.basicConfig(level=logging.INFO, format="[Assay LSP] %(message)s", stream=sys.stderr)
logger = logging.getLogger("Assay.LSP")

LANGUAGE_IDS = {
    "python": "python",
    "csharp": "csharp",
    "typescript": "typescript",
    "typescriptreact": "typescript",
    "javascript": "typescript",
    "javascriptreact": "typescript",
    "sql": "sql",
    "go": "go",
    "rust": "rust",
}
EXTENSIONS = {".py": "python", ".cs": "csharp", ".ts": "typescript", ".tsx": "typescript", ".js": "typescript",
              ".jsx": "typescript", ".sql": "sql", ".go": "go", ".rs": "rust"}
SEVERITY = {"ERROR": 1, "WARNING": 2, "INFO": 3}
DEFAULT_DEBOUNCE_MS = 500


def uri_to_path(uri: str) -> Optional[str]:
    if not uri.startswith("file://"):
        return None
    path = unquote(urlparse(uri).path)
    if os.name == "nt" and len(path) > 2 and path[0] == "/" and path[2] == ":":
        path = path[1:]
    return os.path.normpath(path)


def token_end(line_text: str, start: int) -> int:
    """End column of the word or symbol that starts at `start` (at least one character)."""
    if start >= len(line_text):
        return start + 1
    end = start
    if line_text[start].isalnum() or line_text[start] == "_":
        while end < len(line_text) and (line_text[end].isalnum() or line_text[end] == "_"):
            end += 1
    else:
        end = start + 1
    return max(end, start + 1)


class Document:
    def __init__(self, uri: str, language: Optional[str], text: str, version: int = 0):
        self.uri = uri
        self.language = language
        self.text = text
        self.version = version


class AssayLanguageServer:
    def __init__(self, reader: BinaryIO, writer: BinaryIO):
        self.reader = reader
        self.writer = writer
        self.write_lock = threading.Lock()
        self.docs: Dict[str, Document] = {}
        self.docs_lock = threading.Lock()
        self.debounce_s = DEFAULT_DEBOUNCE_MS / 1000.0
        self.scan_secrets = True
        self.live_checks = True
        self.timers: Dict[str, threading.Timer] = {}
        self.pending: Dict[str, None] = {}  # insertion-ordered set of uris to check
        self.pending_cv = threading.Condition()
        self.running = True
        self.shutdown_requested = False
        self._sentry = None
        self.worker = threading.Thread(target=self._work, name="assay-lsp-worker", daemon=True)

    # ------------------------------------------------------------------ transport

    def read_message(self) -> Optional[Dict[str, Any]]:
        headers: Dict[str, str] = {}
        while True:
            line = self.reader.readline()
            if not line:
                return None
            line = line.decode("ascii", errors="replace").strip()
            if not line:
                if headers:
                    break
                continue
            if ":" in line:
                key, value = line.split(":", 1)
                headers[key.strip().lower()] = value.strip()
        length = int(headers.get("content-length", "0"))
        body = b""
        while len(body) < length:
            chunk = self.reader.read(length - len(body))
            if not chunk:
                return None
            body += chunk
        return json.loads(body.decode("utf-8"))

    def send(self, message: Dict[str, Any]) -> None:
        message.setdefault("jsonrpc", "2.0")
        body = json.dumps(message, ensure_ascii=False).encode("utf-8")
        with self.write_lock:
            self.writer.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)
            self.writer.flush()

    def reply(self, msg_id, result=None, error=None) -> None:
        msg: Dict[str, Any] = {"id": msg_id}
        if error is not None:
            msg["error"] = error
        else:
            msg["result"] = result
        self.send(msg)

    # ------------------------------------------------------------------ main loop

    def serve(self) -> int:
        logger.info("Softably Assay language server %s started.", __version__)
        self.worker.start()
        while True:
            try:
                msg = self.read_message()
            except (ValueError, json.JSONDecodeError) as exc:
                logger.error("Bad message: %s", exc)
                continue
            if msg is None:
                break
            try:
                if self.handle(msg) == "exit":
                    break
            except Exception as exc:  # never let one message kill the server
                logger.exception("Error handling %s: %s", msg.get("method"), exc)
                if "id" in msg and msg.get("method"):
                    self.reply(msg["id"], error={"code": -32603, "message": str(exc)})
        self.stop()
        return 0 if self.shutdown_requested else 1

    def stop(self) -> None:
        self.running = False
        for timer in list(self.timers.values()):
            timer.cancel()
        with self.pending_cv:
            self.pending_cv.notify_all()

    def handle(self, msg: Dict[str, Any]):
        method = msg.get("method")
        params = msg.get("params") or {}
        msg_id = msg.get("id")

        if method is None:  # a response to something we sent; we send no requests
            return None
        if method == "initialize":
            opts = params.get("initializationOptions") or {}
            if isinstance(opts.get("debounceMs"), (int, float)) and opts["debounceMs"] >= 0:
                self.debounce_s = opts["debounceMs"] / 1000.0
            if "scanSecrets" in opts:
                self.scan_secrets = bool(opts["scanSecrets"])
            if "liveChecks" in opts:
                self.live_checks = bool(opts["liveChecks"])
            self.reply(msg_id, {
                "capabilities": {
                    "textDocumentSync": {"openClose": True, "change": 1, "save": {"includeText": False}},
                },
                "serverInfo": {"name": "Softably Assay", "version": __version__},
            })
        elif method == "initialized":
            pass
        elif method == "shutdown":
            self.shutdown_requested = True
            self.reply(msg_id, None)
        elif method == "exit":
            return "exit"
        elif method == "textDocument/didOpen":
            td = params["textDocument"]
            doc = Document(td["uri"], self._language(td["uri"], td.get("languageId")), td.get("text", ""),
                           td.get("version", 0))
            with self.docs_lock:
                self.docs[doc.uri] = doc
            self.schedule(doc.uri, 0)
        elif method == "textDocument/didChange":
            uri = params["textDocument"]["uri"]
            changes = params.get("contentChanges") or []
            with self.docs_lock:
                doc = self.docs.get(uri)
                if doc and changes and "range" not in changes[-1]:
                    doc.text = changes[-1]["text"]
                    doc.version = params["textDocument"].get("version", doc.version)
            if doc and self.live_checks:
                self.schedule(uri, self.debounce_s)
        elif method == "textDocument/didSave":
            uri = params["textDocument"]["uri"]
            if "text" in params:
                with self.docs_lock:
                    if uri in self.docs:
                        self.docs[uri].text = params["text"]
            self.schedule(uri, 0)
        elif method == "textDocument/didClose":
            uri = params["textDocument"]["uri"]
            with self.docs_lock:
                self.docs.pop(uri, None)
            timer = self.timers.pop(uri, None)
            if timer:
                timer.cancel()
            self.publish(uri, [])
        elif msg_id is not None:
            self.reply(msg_id, error={"code": -32601, "message": f"Method not found: {method}"})
        return None

    # ------------------------------------------------------------------ scheduling

    def schedule(self, uri: str, delay: float) -> None:
        old = self.timers.pop(uri, None)
        if old:
            old.cancel()
        if delay <= 0:
            self._enqueue(uri)
            return
        timer = threading.Timer(delay, self._enqueue, args=(uri,))
        timer.daemon = True
        self.timers[uri] = timer
        timer.start()

    def _enqueue(self, uri: str) -> None:
        with self.pending_cv:
            self.pending.pop(uri, None)
            self.pending[uri] = None
            self.pending_cv.notify()

    def _work(self) -> None:
        while self.running:
            with self.pending_cv:
                while self.running and not self.pending:
                    self.pending_cv.wait()
                if not self.running:
                    return
                uri = next(iter(self.pending))
                del self.pending[uri]
            with self.docs_lock:
                doc = self.docs.get(uri)
                snapshot = (doc.text, doc.version, doc.language) if doc else None
            if snapshot is None:
                continue
            text, version, language = snapshot
            try:
                diagnostics = self.analyze(uri, text, language)
            except Exception as exc:
                logger.exception("Check failed for %s: %s", uri, exc)
                continue
            with self.docs_lock:
                current = self.docs.get(uri)
                stale = current is None or current.version != version or current.text != text
            if not stale:  # a newer edit is already queued; don't flash old results
                self.publish(uri, diagnostics, version)

    # ------------------------------------------------------------------ checking

    @staticmethod
    def _language(uri: str, language_id: Optional[str]) -> Optional[str]:
        if language_id and language_id in LANGUAGE_IDS:
            return LANGUAGE_IDS[language_id]
        return EXTENSIONS.get(os.path.splitext(urlparse(uri).path)[1].lower())

    def analyze(self, uri: str, text: str, language: Optional[str]):
        if not language:
            return []
        from astrix.compiler.factory import CompilerEngineFactory
        from astrix.compiler.security_sentry import SecuritySentry, is_test_path
        from astrix.core import policy as policy_mod

        path = uri_to_path(uri)
        engine = CompilerEngineFactory.get_engine(language)
        result = engine.analyze_file(text, path)
        diags = list(result.diagnostics)
        if self.scan_secrets and not (path and is_test_path(path)):
            if self._sentry is None:
                self._sentry = SecuritySentry()
            diags.extend(self._sentry.scan(text, language))
        if path:
            try:
                diags = policy_mod.load(path).apply(diags)
            except policy_mod.PolicyError as exc:
                logger.error("%s", exc)
        lines = text.splitlines()
        out = []
        for d in diags:
            line = max(0, (d.line or 1) - 1)
            col = max(0, (d.column or 1) - 1)
            line_text = lines[line] if line < len(lines) else ""
            out.append({
                "range": {"start": {"line": line, "character": col},
                          "end": {"line": line, "character": token_end(line_text, col)}},
                "severity": SEVERITY.get(getattr(d.severity, "value", "ERROR"), 1),
                "code": d.code or "ASSAY",
                "source": "Softably Assay",
                "message": d.message,
            })
        backend = getattr(engine, "last_backend", None)
        if backend == "pattern":
            logger.info("C# checked with the pattern fallback (run `assay roslyn build` for the real compiler).")
        return out

    def publish(self, uri: str, diagnostics, version: Optional[int] = None) -> None:
        params: Dict[str, Any] = {"uri": uri, "diagnostics": diagnostics}
        if version is not None:
            params["version"] = version
        self.send({"method": "textDocument/publishDiagnostics", "params": params})


def run_lsp_server() -> None:
    reader = sys.stdin.buffer
    writer = sys.stdout.buffer
    sys.stdout = sys.stderr  # stray print() calls must not corrupt the protocol stream
    code = AssayLanguageServer(reader, writer).serve()
    sys.exit(code)


# Older name, kept for imports in existing code.
AstrixLanguageServer = AssayLanguageServer


if __name__ == "__main__":
    run_lsp_server()
