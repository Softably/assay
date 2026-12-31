"""
Softably Assay - MCP server (stdio).

AI coding agents (Claude Code, Cursor, Windsurf, VS Code...) call these tools to verify the code
they write before it is saved:

  verify_code  Check a code snippet: real compiler (Roslyn for C#), name/scope analysis for
               Python, and the security scan. Returns every problem with its line number.
  check_path   Check a file or a folder on disk the same way `assay check` does.
  run_tests    Run the project's own tests (pytest/unittest, dotnet test, npm test) and return
               only the failing tests with file, line and message.

The server speaks MCP's JSON-RPC over stdin/stdout, one message per line, with no extra
dependencies. Everything runs on this machine; no code is sent anywhere.

    assay-mcp                      (or: python -m assay.mcp_server)

Example client config (Claude Code / Cursor):
    {"mcpServers": {"assay": {"command": "assay-mcp"}}}
"""

import contextlib
import io
import json
import os
import sys
import traceback
from typing import Any, Dict, List, Optional

from assay import __version__

SERVER_NAME = "softably-assay"
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

EXTENSIONS = {
    ".cs": "csharp",
    ".py": "python",
    ".ts": "typescript",
    ".js": "typescript",
    ".sql": "sql",
    ".go": "go",
    ".rs": "rust",
}

TOOLS: List[Dict[str, Any]] = [
    {
        "name": "verify_code",
        "title": "Verify code with Softably Assay",
        "description": (
            "Verify a piece of code before saving it. Compiles C# with the real Roslyn compiler; "
            "checks Python for syntax and undefined names (plus mypy/pyright type errors when "
            "installed); uses tsc, cargo/rustc and go for TypeScript, Rust and Go when installed; "
            "checks SQL statements; and scans for leaked secrets and risky calls (eval, string-built "
            "SQL, unsafe deserialization). Returns PASS, or FAIL with every problem and its line "
            "number. Call it again after fixing until it passes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "The full source code to verify."},
                "language": {
                    "type": "string",
                    "enum": sorted(set(EXTENSIONS.values())),
                    "description": "Language of the code.",
                },
                "file_name": {"type": "string", "description": "Optional file name, used in the report."},
                "path": {
                    "type": "string",
                    "description": (
                        "Optional path of the file inside the user's project. Assay then checks the code "
                        "with its project: C# with the .csproj, its other files and NuGet packages; Python "
                        "with the project's mypy/pyright settings; TypeScript, Rust and Go with tsconfig, "
                        "Cargo.toml or go.mod (those three read saved files, so save first)."
                    ),
                },
            },
            "required": ["code", "language"],
        },
    },
    {
        "name": "check_path",
        "title": "Check files with Softably Assay",
        "description": (
            "Check a source file or a whole folder on disk with Softably Assay (same as `assay check`). "
            "Returns PASS, or FAIL with every problem per file and line."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "File or folder path."}},
            "required": ["path"],
        },
    },
    {
        "name": "run_tests",
        "title": "Run the project's tests with Softably Assay",
        "description": (
            "Run the user's existing tests for the project that contains `path` and return PASS, or FAIL "
            "with each failing test, its file and line, the assertion message and a short trace. "
            "Detects pytest (or unittest), dotnet test (.csproj/.sln) and npm test. Use it after "
            "verify_code passes, fix the code, and run it again until it passes. The tests run on this "
            "machine as the user's own code."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "A file or folder inside the project."},
                "filter": {
                    "type": "string",
                    "description": "Optional: only run matching tests (pytest -k expression / dotnet --filter).",
                },
                "timeout": {"type": "integer", "description": "Optional: seconds before stopping (default 300)."},
            },
            "required": ["path"],
        },
    },
]


def _diag(d) -> Dict[str, Any]:
    return {
        "line": d.line,
        "column": d.column,
        "code": d.code,
        "severity": getattr(d.severity, "value", str(d.severity)),
        "message": d.message,
    }


def _verify(code: str, language: str, file_name: Optional[str] = None, scan_secrets: bool = True,
            file_path: Optional[str] = None) -> Dict[str, Any]:
    from assay.compiler.base import DiagnosticSeverity
    from assay.compiler.factory import CompilerEngineFactory
    from assay.compiler.security_sentry import SecuritySentry

    language = language.lower()
    engine = CompilerEngineFactory.get_engine(language)
    result = engine.analyze_file(code, file_path)
    diags = list(result.diagnostics)
    if scan_secrets:
        diags.extend(SecuritySentry().scan(code, language))
    if file_path:  # the project's .assay.toml decides which rules count
        from assay.core import policy as policy_mod
        diags = policy_mod.load(file_path).apply(diags)
    errors = [d for d in diags if d.severity == DiagnosticSeverity.ERROR]
    return {
        "file": file_name or f"snippet.{language}",
        "language": language,
        "passed": not errors,
        "errors": [_diag(d) for d in errors],
        "warnings": [_diag(d) for d in diags if d.severity == DiagnosticSeverity.WARNING],
        "duration_ms": round(result.execution_time_ms, 1),
    }


def _report(results: List[Dict[str, Any]]) -> str:
    total = sum(len(r["errors"]) for r in results)
    lines = []
    if total == 0:
        lines.append(f"PASS · {len(results)} file(s) checked, no problems found.")
    else:
        lines.append(f"FAIL · {total} problem(s) in {sum(1 for r in results if r['errors'])} file(s).")
    for r in results:
        if not r["errors"]:
            continue
        lines.append(f"\n{r['file']} ({r['language']}):")
        for e in r["errors"]:
            lines.append(f"  - line {e['line']}:{e['column']} [{e['code']}] {e['message']}")
    if total:
        lines.append("\nFix these problems, then verify again.")
    return "\n".join(lines)


def tool_verify_code(args: Dict[str, Any]) -> Dict[str, Any]:
    path = args.get("path")
    res = _verify(args["code"], args["language"], args.get("file_name") or (os.path.basename(path) if path else None),
                  file_path=os.path.abspath(path) if path else None)
    return {"text": _report([res]), "data": res, "is_error": False}


def tool_check_path(args: Dict[str, Any]) -> Dict[str, Any]:
    from assay.compiler.security_sentry import is_test_path

    root = os.path.abspath(args["path"])
    files: List[str] = []
    if os.path.isfile(root):
        files = [root]
    elif os.path.isdir(root):
        skip = {"venv", ".venv", "node_modules", "bin", "obj", "dist", "__pycache__"}
        for base, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in skip]
            files += [os.path.join(base, n) for n in names if os.path.splitext(n)[1].lower() in EXTENSIONS]
    else:
        return {"text": f"Path not found: {args['path']}", "data": None, "is_error": True}

    results = []
    for path in sorted(files):
        lang = EXTENSIONS.get(os.path.splitext(path)[1].lower())
        if not lang:
            continue
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            code = fh.read()
        rel = os.path.relpath(path, root) if os.path.isdir(root) else os.path.basename(path)
        results.append(_verify(code, lang, rel, scan_secrets=not is_test_path(path), file_path=path))
    if not results:
        return {"text": "No supported source files found.", "data": {"files": []}, "is_error": False}
    return {"text": _report(results), "data": {"files": results}, "is_error": False}


def tool_run_tests(args: Dict[str, Any]) -> Dict[str, Any]:
    from assay.core.test_runner import format_report, run_tests

    run = run_tests(args["path"], test_filter=args.get("filter"), timeout=args.get("timeout"))
    return {"text": format_report(run), "data": run.to_dict(), "is_error": False}


HANDLERS = {"verify_code": tool_verify_code, "check_path": tool_check_path, "run_tests": tool_run_tests}


class Server:
    def __init__(self, out):
        self.out = out

    def send(self, message: Dict[str, Any]) -> None:
        self.out.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.out.flush()

    def reply(self, msg_id, result=None, error=None) -> None:
        body: Dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id}
        if error is not None:
            body["error"] = error
        else:
            body["result"] = result
        self.send(body)

    def handle(self, msg: Dict[str, Any]) -> None:
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}
        if msg_id is None:  # bildirim (notifications/initialized vb.): yanıt verilmez
            return
        if method == "initialize":
            asked = params.get("protocolVersion")
            version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
            self.reply(msg_id, {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "title": "Softably Assay", "version": __version__},
                "instructions": (
                    "Use verify_code on every piece of code you write before saving it, and fix "
                    "everything it reports until it returns PASS. Use check_path for existing files. "
                    "After a change compiles, use run_tests to run the project's tests and fix what fails."
                ),
            })
        elif method == "ping":
            self.reply(msg_id, {})
        elif method == "tools/list":
            self.reply(msg_id, {"tools": TOOLS})
        elif method == "tools/call":
            name = params.get("name")
            handler = HANDLERS.get(name)
            if not handler:
                self.reply(msg_id, error={"code": -32602, "message": f"Unknown tool: {name}"})
                return
            try:
                # Araçların print çıktıları protokol kanalına (stdout) karışmasın.
                with contextlib.redirect_stdout(io.StringIO()):
                    out = handler(params.get("arguments") or {})
                result = {"content": [{"type": "text", "text": out["text"]}], "isError": out["is_error"]}
                if out.get("data") is not None:
                    result["structuredContent"] = out["data"]
                self.reply(msg_id, result)
            except Exception as exc:  # aracın hatası, protokol hatası değil
                traceback.print_exc(file=sys.stderr)
                self.reply(msg_id, {"content": [{"type": "text", "text": f"Assay error: {exc}"}], "isError": True})
        else:
            self.reply(msg_id, error={"code": -32601, "message": f"Method not found: {method}"})


def main() -> None:
    out = sys.stdout
    sys.stdout = sys.stderr  # her türlü dağınık print stderr'e gider
    if hasattr(out, "reconfigure"):
        out.reconfigure(encoding="utf-8")
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    server = Server(out)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            server.send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue
        server.handle(msg)


if __name__ == "__main__":
    main()
