"""
Real type checkers and compilers that Assay runs when they are installed:
mypy or pyright (Python), tsc (TypeScript/JavaScript), cargo or rustc (Rust), go build + go vet (Go).

Each `*_check` returns `None` when the tool is off, not installed or not wanted for this file, so
the engine keeps its own built-in checks; otherwise an `ExternalResult` with the tool's diagnostics.

When they run:
  Python      a file in a project that configures mypy or pyright (mypy.ini, .mypy.ini, setup.cfg
              [mypy], pyproject [tool.mypy] / [tool.pyright], pyrightconfig.json) uses that tool;
              code without a file path (MCP verify_code) uses mypy, else pyright, when installed.
              Projects that never chose a type checker are not suddenly held to one.
  TypeScript  tsc, with the project's tsconfig.json/jsconfig.json when there is one.
  Rust        cargo check inside a Cargo project, otherwise rustc on the single file.
  Go          go build and go vet for the whole module (go.mod), otherwise for the single file.

Tools are looked up next to the file first (node_modules/.bin, .venv, venv), then on PATH, so the
project's own versions and settings are used.

Code that is not on disk yet (MCP verify_code, an unsaved editor buffer) is checked in a temp
directory, where imports the project would resolve are warnings, not errors. mypy checks unsaved
buffers in place (--shadow-file); tsc, cargo and go only read files from disk, so in a tsconfig,
Cargo or Go module project an unsaved buffer is compiled on its own (imports of the project's other
files become warnings) with an INFO note, and gets the full project check on save.

`batch()` (used by `assay check`) runs each tool once per project instead of once per file.

Settings (environment variables):
  ASSAY_PYTHON_TYPECHECK  auto | mypy | pyright | off   (mypy/pyright: run on every file)
  ASSAY_TS_TYPECHECK      auto | off
  ASSAY_RUST_CHECK        auto | off
  ASSAY_GO_CHECK          auto | off
  ASSAY_TOOL_TIMEOUT      seconds per tool run (default 300)
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from assay.compiler.base import Diagnostic, DiagnosticSeverity
from assay.env import env as assay_env

# (line, column, code, message, severity), both 1-based; source lines are added per file later.
Raw = Tuple[int, int, str, str, DiagnosticSeverity]


@dataclass
class ExternalResult:
    tool: str                                   # "mypy", "pyright", "tsc", "cargo", "rustc"
    diagnostics: List[Diagnostic] = field(default_factory=list)


# ------------------------------------------------------------------------------------- helpers

def _timeout() -> float:
    try:
        return float(assay_env("TOOL_TIMEOUT", "300"))
    except ValueError:
        return 300.0


def _parents(start: Optional[str]) -> List[Path]:
    if not start:
        return []
    p = Path(start).resolve()
    if p.is_file() or not p.exists():
        p = p.parent
    return [p, *p.parents]


def find_upwards(start: Optional[str], names: Sequence[str]) -> Optional[Path]:
    """Nearest file called one of `names` in the directory of `start` or above it."""
    for d in _parents(start):
        for name in names:
            candidate = d / name
            if candidate.is_file():
                return candidate
    return None


def find_tool(name: str, near: Optional[str] = None) -> Optional[str]:
    """The project's copy of a tool (node_modules/.bin, .venv, venv) if there is one, else PATH."""
    for d in _parents(near):
        for sub in ("node_modules/.bin", ".venv/Scripts", ".venv/bin", "venv/Scripts", "venv/bin"):
            folder = d / sub
            if folder.is_dir():
                found = shutil.which(name, path=str(folder))
                if found:
                    return found
    return shutil.which(name)


def _run(cmd: List[str], cwd: Optional[str]) -> Optional[subprocess.CompletedProcess]:
    try:
        return subprocess.run(
            cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=_timeout(), stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _key(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _on_disk_unchanged(code: str, path: Optional[str]) -> bool:
    if not path or not os.path.isfile(path):
        return False
    try:
        with open(path, "r", encoding="utf-8", newline="") as f:
            disk = f.read()
    except (OSError, UnicodeDecodeError):
        return False
    return disk.replace("\r\n", "\n") == code.replace("\r\n", "\n")


def _severity(level: str) -> Optional[DiagnosticSeverity]:
    level = level.lower()
    if level == "error":
        return DiagnosticSeverity.ERROR
    if level == "warning":
        return DiagnosticSeverity.WARNING
    if level in ("note", "information", "info", "message"):
        return DiagnosticSeverity.INFO
    return None


def _materialize(raw: Iterable[Raw], code: str) -> List[Diagnostic]:
    lines = code.splitlines()
    return [Diagnostic(line=line, column=col, code=c, message=msg, severity=sev,
                       source_line=lines[line - 1] if 0 < line <= len(lines) else "")
            for line, col, c, msg, sev in raw]


def _info(code: str, message: str) -> Diagnostic:
    return Diagnostic(line=0, column=0, code=code, message=message, severity=DiagnosticSeverity.INFO)


def _snippet_dir(code: str, suffix: str) -> tempfile.TemporaryDirectory:
    tmp = tempfile.TemporaryDirectory(prefix="assay-check-")
    with open(os.path.join(tmp.name, "snippet" + suffix), "w", encoding="utf-8", newline="") as f:
        f.write(code)
    return tmp


def _with_note(result: Optional[ExternalResult], code_id: str, tool: str) -> Optional[ExternalResult]:
    """A buffer that differs from disk was checked on its own; say the project check comes on save."""
    if result is None:
        return None
    result.diagnostics.append(_info(code_id, f"Checked this file on its own: {tool} reads the project as saved "
                                             "on disk, so save the file for the full project check."))
    return result


# Whole-project results while `batch()` is active: (tool, project) -> {file key: [Raw]}.
_batch: Optional[Dict[Tuple[str, str], Dict[str, List[Raw]]]] = None


@contextmanager
def batch(files: Sequence[str] = ()) -> Iterator[None]:
    """Within this block each project-wide tool runs once; mypy is pre-run for all `files` together."""
    global _batch
    previous, _batch = _batch, {}
    try:
        _prefetch_mypy([f for f in files if f.endswith((".py", ".pyi"))])
        yield
    finally:
        _batch = previous


# ---------------------------------------------------------------------------------------- Python

# Assay's own scope check already reports undefined names; skip the checkers' copies.
_PY_DUPLICATE_CODES = {"mypy:name-defined", "pyright:reportUndefinedVariable"}
_PY_IMPORT_CODES = {"pyright:reportMissingImports", "pyright:reportMissingModuleSource"}
_MYPY_LINE = re.compile(r"^(?P<file>.+?):(?P<line>\d+):(?P<col>\d+): (?P<level>error|warning|note): "
                        r"(?P<msg>.*?)(?:  \[(?P<code>[\w-]+)\])?$")
_MYPY_BASE = ["--show-column-numbers", "--show-error-codes", "--no-pretty", "--no-error-summary",
              "--no-color-output", "--ignore-missing-imports", "--follow-imports=silent"]


def _python_config(path: Optional[str]) -> Tuple[Optional[str], Optional[Path]]:
    """('mypy' | 'pyright' | None, project root) from the nearest Python project config."""
    for d in _parents(path):
        if (d / "mypy.ini").is_file() or (d / ".mypy.ini").is_file():
            return "mypy", d
        if (d / "pyrightconfig.json").is_file():
            return "pyright", d
        for name, markers in (("pyproject.toml", (("[tool.mypy", "mypy"), ("[tool.pyright", "pyright"))),
                              ("setup.cfg", (("[mypy", "mypy"),))):
            f = d / name
            if f.is_file():
                try:
                    text = f.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                for marker, tool in markers:
                    if marker in text:
                        return tool, d
                return None, d  # the project root, with no type checker configured
    return None, (Path(path).resolve().parent if path else None)


def _parse_mypy(stdout: str, cwd: str) -> Dict[str, List[Raw]]:
    found: Dict[str, List[Raw]] = {}
    for raw in stdout.splitlines():
        m = _MYPY_LINE.match(raw.strip())
        if not m:
            continue
        sev = _severity(m.group("level"))
        code = "mypy:" + (m.group("code") or "error")
        if sev in (None, DiagnosticSeverity.INFO) or code in _PY_DUPLICATE_CODES:
            continue
        found.setdefault(_key(os.path.join(cwd, m.group("file"))), []).append(
            (int(m.group("line")), int(m.group("col")), code, m.group("msg"), sev))
    return found


def _prefetch_mypy(files: Sequence[str]) -> None:
    mode = (assay_env("PYTHON_TYPECHECK", "auto") or "auto").lower()
    if mode not in ("auto", "mypy") or _batch is None:
        return
    groups: Dict[str, List[str]] = {}
    for f in files:
        tool, root = _python_config(f)
        if root is not None and (mode == "mypy" or tool == "mypy"):
            groups.setdefault(str(root), []).append(os.path.abspath(f))
    for root, members in groups.items():
        exe = find_tool("mypy", root)
        if not exe:
            continue
        proc = _run([exe, *_MYPY_BASE, *members], root)
        if proc is not None and proc.returncode in (0, 1):
            results = _parse_mypy(proc.stdout, root)
            _batch[("mypy", root)] = {_key(m): results.get(_key(m), []) for m in members}


def _mypy(code: str, path: Optional[str], root: Optional[Path]) -> Optional[ExternalResult]:
    exe = find_tool("mypy", path)
    if not exe:
        return None
    if path and _batch is not None and root is not None and _on_disk_unchanged(code, path):
        cached = _batch.get(("mypy", str(root)), {}).get(_key(path))
        if cached is not None:
            return ExternalResult("mypy", _materialize(cached, code))
    tmp = _snippet_dir(code, ".py")
    try:
        shadow = os.path.join(tmp.name, "snippet.py")
        if path and os.path.isfile(path):
            target, cwd = os.path.abspath(path), str(root or Path(path).resolve().parent)
            cmd = [exe, *_MYPY_BASE, "--shadow-file", target, shadow, target]
        else:
            target, cwd = shadow, tmp.name
            cmd = [exe, *_MYPY_BASE, target]
        proc = _run(cmd, cwd)
        if proc is None or proc.returncode not in (0, 1):
            return None  # crashed or timed out: keep Assay's own result
        found = _parse_mypy(proc.stdout, cwd).get(_key(target), [])
    finally:
        tmp.cleanup()
    return ExternalResult("mypy", _materialize(found, code))


def _pyright(code: str, path: Optional[str], root: Optional[Path]) -> Optional[ExternalResult]:
    exe = find_tool("pyright", path)
    if not exe:
        return None
    in_place = _on_disk_unchanged(code, path)
    tmp = None if in_place else _snippet_dir(code, ".py")
    try:
        target = os.path.abspath(path) if in_place else os.path.join(tmp.name, "snippet.py")
        proc = _run([exe, "--outputjson", target], str(root) if in_place and root else os.path.dirname(target))
        if proc is None:
            return None
        try:
            report = json.loads(proc.stdout)
        except ValueError:
            return None
        target_key = _key(target)
        entries = [d for d in report.get("generalDiagnostics", []) if _key(d.get("file", "")) == target_key]
    finally:
        if tmp:
            tmp.cleanup()
    raw: List[Raw] = []
    for d in entries:
        code_id = "pyright:" + (d.get("rule") or "error")
        sev = _severity(d.get("severity", ""))
        if sev in (None, DiagnosticSeverity.INFO) or code_id in _PY_DUPLICATE_CODES:
            continue
        if not in_place and code_id in _PY_IMPORT_CODES:
            continue  # the temp copy cannot see the project's packages
        start = d.get("range", {}).get("start", {})
        raw.append((int(start.get("line", 0)) + 1, int(start.get("character", 0)) + 1, code_id,
                    (d.get("message") or "").splitlines()[0] if d.get("message") else "", sev))
    return ExternalResult("pyright", _materialize(raw, code))


def python_check(code: str, path: Optional[str]) -> Optional[ExternalResult]:
    mode = (assay_env("PYTHON_TYPECHECK", "auto") or "auto").lower()
    if mode == "off":
        return None
    configured, root = _python_config(path)
    if mode == "auto":
        if path and not configured:
            return None  # this project has not chosen a type checker
        if configured == "pyright":
            return _pyright(code, path, root)
        result = _mypy(code, path, root)
        return result if result is not None or configured == "mypy" else _pyright(code, path, root)
    return _mypy(code, path, root) if mode == "mypy" else _pyright(code, path, root)


# ------------------------------------------------------------------------------------ TypeScript

_TSC_LINE = re.compile(r"^(?P<file>.+?)\((?P<line>\d+),(?P<col>\d+)\): (?P<level>error|warning|message) "
                       r"(?P<code>TS\d+): (?P<msg>.*)$")
# Missing packages or Node/DOM type definitions: real in a project, noise for a lone snippet.
_TS_ENVIRONMENT_CODES = {"TS2307", "TS2792", "TS7016", "TS2580", "TS2591", "TS2584", "TS2582"}
_TS_SNIPPET_OPTIONS = ["--noEmit", "--pretty", "false", "--target", "es2022", "--module", "esnext",
                       "--moduleResolution", "bundler", "--skipLibCheck", "--jsx", "preserve", "--strict"]


def _parse_tsc(output: str, cwd: str, snippet: bool) -> Dict[str, List[Raw]]:
    found: Dict[str, List[Raw]] = {}
    for raw in output.splitlines():
        m = _TSC_LINE.match(raw.strip())
        if not m:
            continue
        sev = _severity(m.group("level")) or DiagnosticSeverity.ERROR
        if snippet and m.group("code") in _TS_ENVIRONMENT_CODES and sev == DiagnosticSeverity.ERROR:
            sev = DiagnosticSeverity.WARNING
        found.setdefault(_key(os.path.join(cwd, m.group("file"))), []).append(
            (int(m.group("line")), int(m.group("col")), m.group("code"), m.group("msg"), sev))
    return found


def typescript_check(code: str, path: Optional[str]) -> Optional[ExternalResult]:
    if (assay_env("TS_TYPECHECK", "auto") or "auto").lower() == "off":
        return None
    exe = find_tool("tsc", path)
    if not exe:
        return None
    tsconfig = find_upwards(path, ("tsconfig.json", "jsconfig.json")) if path else None

    if tsconfig and not _on_disk_unchanged(code, path):
        return _with_note(_tsc_single(exe, code, path), "ASSAY_TS_ON_SAVE", "tsc")
    if tsconfig:
        cache_key = ("tsc", str(tsconfig))
        results = _batch.get(cache_key) if _batch is not None else None
        if results is None:
            proc = _run([exe, "--noEmit", "--pretty", "false", "-p", str(tsconfig)], str(tsconfig.parent))
            if proc is None:
                return None
            results = _parse_tsc(proc.stdout + proc.stderr, str(tsconfig.parent), snippet=False)
            if _batch is not None:
                _batch[cache_key] = results
        return ExternalResult("tsc", _materialize(results.get(_key(path), []), code))
    return _tsc_single(exe, code, path)


def _tsc_single(exe: str, code: str, path: Optional[str]) -> Optional[ExternalResult]:
    suffix = Path(path).suffix if path else ".ts"
    tmp = _snippet_dir(code, suffix or ".ts")
    try:
        target = os.path.join(tmp.name, "snippet" + (suffix or ".ts"))
        options = list(_TS_SNIPPET_OPTIONS)
        if suffix in (".js", ".jsx", ".mjs", ".cjs"):
            options.append("--allowJs")  # syntax only: plain JS is not type-checked without checkJs
        proc = _run([exe, *options, target], tmp.name)
        if proc is None:
            return None
        found = _parse_tsc(proc.stdout + proc.stderr, tmp.name, snippet=True).get(_key(target), [])
    finally:
        tmp.cleanup()
    return ExternalResult("tsc", _materialize(found, code))


# ------------------------------------------------------------------------------------------ Rust

# Paths and crates a lone file cannot resolve (`use serde::...`, `crate::other_module`).
_RUST_RESOLVE_CODES = {"E0432", "E0433", "E0463", "E0412", "E0425", "E0583"}


def _parse_rust(stream: str, base_dir: str, snippet: bool) -> Dict[str, List[Raw]]:
    found: Dict[str, List[Raw]] = {}
    for raw in stream.splitlines():
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        if msg.get("reason") == "compiler-message":
            msg = msg.get("message") or {}
        sev = _severity(msg.get("level", "")) if isinstance(msg, dict) else None
        if sev not in (DiagnosticSeverity.ERROR, DiagnosticSeverity.WARNING):
            continue
        spans = [s for s in msg.get("spans", []) if s.get("is_primary")]
        if not spans:
            continue  # "aborting due to N previous errors" and similar summaries
        span = spans[0]
        code = (msg.get("code") or {}).get("code") or ("rustc_warning" if sev == DiagnosticSeverity.WARNING else "rustc")
        if snippet and code in _RUST_RESOLVE_CODES and sev == DiagnosticSeverity.ERROR:
            sev = DiagnosticSeverity.WARNING
        found.setdefault(_key(os.path.join(base_dir, span.get("file_name", ""))), []).append(
            (int(span.get("line_start", 0)), int(span.get("column_start", 0)), code, msg.get("message", ""), sev))
    return found


def rust_check(code: str, path: Optional[str]) -> Optional[ExternalResult]:
    if (assay_env("RUST_CHECK", "auto") or "auto").lower() == "off":
        return None
    manifest = find_upwards(path, ("Cargo.toml",)) if path else None
    cargo = find_tool("cargo", path) if manifest else None

    if manifest and cargo and not _on_disk_unchanged(code, path):
        return _with_note(_rustc_single(code, path), "ASSAY_RUST_ON_SAVE", "cargo")
    if manifest and cargo:
        cache_key = ("cargo", str(manifest))
        results = _batch.get(cache_key) if _batch is not None else None
        if results is None:
            proc = _run([cargo, "check", "--message-format=json", "--quiet", "--manifest-path", str(manifest)],
                        str(manifest.parent))
            if proc is None:
                return None
            results = _parse_rust(proc.stdout, str(manifest.parent), snippet=False)
            if _batch is not None:
                _batch[cache_key] = results
        return ExternalResult("cargo", _materialize(results.get(_key(path), []), code))
    return _rustc_single(code, path)


def _rustc_single(code: str, path: Optional[str]) -> Optional[ExternalResult]:
    rustc = find_tool("rustc", path)
    if not rustc:
        return None
    tmp = _snippet_dir(code, ".rs")
    try:
        target = os.path.join(tmp.name, "snippet.rs")
        proc = _run([rustc, "--edition", "2021", "--crate-type", "lib", "--emit=metadata", "--error-format=json",
                     "-A", "dead_code", "-A", "unused", "-o", os.path.join(tmp.name, "out.rmeta"), target], tmp.name)
        if proc is None:
            return None
        found = _parse_rust(proc.stderr, tmp.name, snippet=True).get(_key(target), [])
    finally:
        tmp.cleanup()
    return ExternalResult("rustc", _materialize(found, code))


# -------------------------------------------------------------------------------------------- Go

_GO_LINE = re.compile(r"^(?:vet(?:\.exe)?: )?(?P<file>[^:\s][^:]*?\.go):(?P<line>\d+):(?P<col>\d+): (?P<msg>.+)$")
# Imports a lone file cannot resolve without its module.
_GO_RESOLVE = re.compile(r"is not in std|no required module provides package|cannot find package|could not import")


def _parse_go(output: str, cwd: str, snippet: bool, code_id: str) -> Dict[str, List[Raw]]:
    found: Dict[str, List[Raw]] = {}
    for raw in output.splitlines():
        m = _GO_LINE.match(raw.strip())
        if not m:
            continue
        sev = DiagnosticSeverity.ERROR if code_id == "go_build" else DiagnosticSeverity.WARNING
        if snippet and _GO_RESOLVE.search(m.group("msg")):
            sev = DiagnosticSeverity.WARNING
        found.setdefault(_key(os.path.join(cwd, m.group("file"))), []).append(
            (int(m.group("line")), int(m.group("col")), code_id, m.group("msg"), sev))
    return found


def _go_run(exe: str, cwd: str, targets: List[str], snippet: bool) -> Optional[Dict[str, List[Raw]]]:
    """`go build` (all compile errors), then `go vet` when it compiles. None if go could not run."""
    with tempfile.TemporaryDirectory(prefix="assay-go-out-") as out_dir:
        build = _run([exe, "build", "-gcflags=-e", "-o", out_dir, *targets], cwd)
    if build is None:
        return None
    results = _parse_go(build.stdout + build.stderr, cwd, snippet, "go_build")
    if build.returncode == 0:
        vet = _run([exe, "vet", *targets], cwd)
        if vet is not None:
            for k, v in _parse_go(vet.stdout + vet.stderr, cwd, snippet, "go_vet").items():
                results.setdefault(k, []).extend(v)
    return results


def go_check(code: str, path: Optional[str]) -> Optional[ExternalResult]:
    if (assay_env("GO_CHECK", "auto") or "auto").lower() == "off":
        return None
    exe = find_tool("go", path)
    if not exe:
        return None
    module = find_upwards(path, ("go.mod",)) if path else None

    if module and not _on_disk_unchanged(code, path):
        return _with_note(_go_single(exe, code), "ASSAY_GO_ON_SAVE", "go build")
    if module:
        cache_key = ("go", str(module))
        results = _batch.get(cache_key) if _batch is not None else None
        if results is None:
            results = _go_run(exe, str(module.parent), ["./..."], snippet=False)
            if results is None:
                return None
            if _batch is not None:
                _batch[cache_key] = results
        return ExternalResult("go", _materialize(results.get(_key(path), []), code))
    return _go_single(exe, code)


def _go_single(exe: str, code: str) -> Optional[ExternalResult]:
    tmp = _snippet_dir(code, ".go")
    try:
        target = os.path.join(tmp.name, "snippet.go")
        results = _go_run(exe, tmp.name, ["snippet.go"], snippet=True)
        if results is None:
            return None
        found = results.get(_key(target), [])
    finally:
        tmp.cleanup()
    return ExternalResult("go", _materialize(found, code))
