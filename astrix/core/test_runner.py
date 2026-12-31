"""
Runs a project's own tests and returns only what an AI needs to fix them.

    run_tests("path/inside/project", filter="test_add")

Finds the project around the path and picks the runner:

  Python   pytest (JUnit XML report), or unittest when pytest is not installed
  C#       dotnet test (TRX report)
  JS/TS    npm test (the script in package.json; raw output only)

The result lists each failing test with its file, line, message and a short trace, plus
pass/fail counts. Full logs are cut to the tail so they fit in an AI's context.

The tests are the project's own code and run on this machine with the user's rights, the same
as running them by hand.
"""

import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional

from astrix.env import env as assay_env

DEFAULT_TIMEOUT = 300
MAX_FAILURES = 20
TRACE_LINES = 12
OUTPUT_TAIL = 4000
MAX_DEPTH = 12

PY_MARKERS = ("pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini", "setup.py", "conftest.py")


@dataclass
class TestFailure:
    __test__ = False  # not a pytest test class
    name: str
    file: Optional[str] = None
    line: Optional[int] = None
    message: str = ""
    trace: str = ""


@dataclass
class TestRun:
    __test__ = False
    framework: str
    root: str
    command: List[str]
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    duration_s: float = 0.0
    exit_code: Optional[int] = None
    timed_out: bool = False
    failures: List[TestFailure] = field(default_factory=list)
    output_tail: str = ""
    note: str = ""

    @property
    def ok(self) -> bool:
        return not self.timed_out and self.failed == 0 and self.errors == 0 and self.exit_code in (0, None)

    def to_dict(self) -> Dict:
        data = asdict(self)
        data["ok"] = self.ok
        return data


# --------------------------------------------------------------------------- detection

def _walk_up(start: str):
    cur = os.path.abspath(start if os.path.isdir(start) else os.path.dirname(start))
    for _ in range(MAX_DEPTH):
        yield cur
        if os.path.isdir(os.path.join(cur, ".git")):
            return
        parent = os.path.dirname(cur)
        if parent == cur:
            return
        cur = parent


def _has_package_test_script(folder: str) -> bool:
    try:
        with open(os.path.join(folder, "package.json"), encoding="utf-8") as fh:
            script = (json.load(fh).get("scripts") or {}).get("test", "")
    except (OSError, ValueError):
        return False
    return bool(script) and "no test specified" not in script


def detect(path: str) -> Optional[Dict[str, str]]:
    """Return {"framework", "root", "target"} for the nearest project, or None."""
    path = os.path.abspath(path)
    is_cs_file = path.lower().endswith(".cs")
    for folder in _walk_up(path):
        names = set(os.listdir(folder)) if os.path.isdir(folder) else set()
        csproj = sorted(n for n in names if n.endswith(".csproj"))
        sln = sorted(n for n in names if n.endswith((".sln", ".slnx")))
        if csproj and (is_cs_file or not any(n in names for n in PY_MARKERS)):
            return {"framework": "dotnet", "root": folder, "target": os.path.join(folder, csproj[0])}
        if sln:
            return {"framework": "dotnet", "root": folder, "target": os.path.join(folder, sln[0])}
        if any(n in names for n in PY_MARKERS) or ("tests" in names and _looks_python(folder)):
            return {"framework": "python", "root": folder, "target": folder}
        if "package.json" in names and _has_package_test_script(folder):
            return {"framework": "npm", "root": folder, "target": folder}
    if path.endswith(".py"):
        folder = os.path.dirname(path)
        return {"framework": "python", "root": folder, "target": folder}
    return None


def _looks_python(folder: str) -> bool:
    return bool(glob.glob(os.path.join(folder, "tests", "*.py")))


def _project_python(root: str) -> str:
    explicit = assay_env("TEST_PYTHON")
    if explicit:
        return explicit
    for venv in (".venv", "venv", "env"):
        for rel in (("Scripts", "python.exe"), ("bin", "python")):
            candidate = os.path.join(root, venv, *rel)
            if os.path.isfile(candidate):
                return candidate
    return sys.executable


def _has_pytest(python: str) -> bool:
    try:
        probe = subprocess.run([python, "-c", "import pytest"], capture_output=True, timeout=30)
        return probe.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# --------------------------------------------------------------------------- helpers

def _tail(text: str, limit: int = OUTPUT_TAIL) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else "...\n" + text[-limit:]


def _short_trace(text: str) -> str:
    lines = [l for l in (text or "").strip().splitlines() if l.strip()]
    return "\n".join(lines[-TRACE_LINES:])


def _rel(path: Optional[str], root: str) -> Optional[str]:
    if not path:
        return path
    try:
        rel = os.path.relpath(path, root)
    except ValueError:
        return path
    return path if rel.startswith("..") else rel.replace("\\", "/")


def _run(cmd: List[str], cwd: str, timeout: int, env: Optional[Dict[str, str]] = None):
    started = time.time()
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, env=env)
        return proc.returncode, (proc.stdout or "") + (proc.stderr or ""), time.time() - started, False
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        return None, out, time.time() - started, True


# --------------------------------------------------------------------------- python

_PY_LOC = re.compile(r'^\s*(?:File "([^"]+)", line (\d+)|([^\s:][^:]*\.py):(\d+):)', re.M)


def _py_location(trace: str, root: str):
    """Last frame inside the project (not site-packages) from a pytest/unittest trace."""
    best = None
    for m in _PY_LOC.finditer(trace or ""):
        path, line = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        if "site-packages" in path or "/lib/python" in path.replace("\\", "/").lower():
            continue
        full = path if os.path.isabs(path) else os.path.join(root, path)
        best = (_rel(os.path.normpath(full), root), int(line))
    return best


def _parse_junit(xml_path: str, run: TestRun) -> None:
    tree = ET.parse(xml_path)
    for case in tree.iter("testcase"):
        bad = case.find("failure")
        if bad is None:
            bad = case.find("error")
        if case.find("skipped") is not None:
            run.skipped += 1
            continue
        if bad is None:
            run.passed += 1
            continue
        if bad.tag == "failure":
            run.failed += 1
        else:
            run.errors += 1
        if len(run.failures) >= MAX_FAILURES:
            continue
        classname = case.get("classname", "")
        name = f"{classname}::{case.get('name')}" if classname else case.get("name", "?")
        trace = bad.text or ""
        loc = _py_location(trace, run.root)
        file = case.get("file") or (loc[0] if loc else None)
        line = loc[1] if loc else (int(case.get("line")) + 1 if case.get("line", "").isdigit() else None)
        run.failures.append(TestFailure(
            name=name, file=_rel(file, run.root) if file else None, line=line,
            message=(bad.get("message") or "").strip()[:500], trace=_short_trace(trace)))


_UNITTEST_BLOCK = re.compile(r"^(FAIL|ERROR): (\S+) \(([^)]+)\)\n-+\n(.*?)(?=^={10,}|^-{10,}\nRan )", re.M | re.S)
_UNITTEST_RAN = re.compile(r"^Ran (\d+) tests?", re.M)
_UNITTEST_RESULT = re.compile(r"^FAILED \((.*)\)", re.M)


def _parse_unittest(output: str, run: TestRun) -> None:
    for kind, test, where, body in _UNITTEST_BLOCK.findall(output):
        if len(run.failures) >= MAX_FAILURES:
            break
        loc = _py_location(body, run.root)
        last = [l for l in body.strip().splitlines() if l.strip()]
        # Python 3.11+ prints the full id in the brackets: "test_x (pkg.mod.Class.test_x)".
        name = where if where.endswith("." + test) else f"{where}.{test}"
        run.failures.append(TestFailure(name=name, file=loc[0] if loc else None,
                                        line=loc[1] if loc else None,
                                        message=(last[-1] if last else kind)[:500], trace=_short_trace(body)))
    ran = _UNITTEST_RAN.search(output)
    total = int(ran.group(1)) if ran else 0
    summary = _UNITTEST_RESULT.search(output)
    counts = dict(re.findall(r"(\w+)=(\d+)", summary.group(1))) if summary else {}
    run.failed = int(counts.get("failures", 0))
    run.errors = int(counts.get("errors", 0))
    run.skipped = int(counts.get("skipped", 0))
    m = re.search(r"^OK \(skipped=(\d+)\)", output, re.M)
    if m:
        run.skipped = int(m.group(1))
    run.passed = max(0, total - run.failed - run.errors - run.skipped)


def _run_python(root: str, target: str, test_filter: Optional[str], timeout: int) -> TestRun:
    python = _project_python(root)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    if _has_pytest(python):
        with tempfile.TemporaryDirectory(prefix="assay-tests-") as tmp:
            report = os.path.join(tmp, "junit.xml")
            cmd = [python, "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider", f"--junitxml={report}"]
            if test_filter:
                cmd += ["-k", test_filter]
            if os.path.isfile(target):
                cmd.append(target)
            run = TestRun("pytest", root, cmd)
            run.exit_code, out, run.duration_s, run.timed_out = _run(cmd, root, timeout, env)
            if os.path.isfile(report):
                _parse_junit(report, run)
            if run.exit_code == 5:  # pytest: no tests collected
                run.exit_code, run.note = 0, "pytest collected no tests."
    else:
        cmd = [python, "-m", "unittest", "discover"]
        if os.path.isdir(os.path.join(root, "tests")):
            cmd += ["-s", "tests", "-t", "."]
        if test_filter:
            cmd += ["-k", test_filter]
        run = TestRun("unittest", root, cmd)
        run.exit_code, out, run.duration_s, run.timed_out = _run(cmd, root, timeout, env)
        _parse_unittest(out, run)
        run.note = "pytest is not installed in this environment; ran unittest."
    if not run.ok and not run.failures:
        run.output_tail = _tail(out)
    return run


# --------------------------------------------------------------------------- dotnet

_TRX_NS = {"t": "http://microsoft.com/schemas/VisualStudio/TeamTest/2010"}
_CS_FRAME = re.compile(r" in (.+?):line (\d+)")


_FRAMEWORK_FRAME = re.compile(r"^\s*at (System|Microsoft|Xunit|NUnit|MSTest)\.")


def _cs_trace(stack: str) -> str:
    """Stack trace without .NET / test framework frames."""
    kept = [l for l in (stack or "").splitlines() if l.strip() and not _FRAMEWORK_FRAME.match(l)]
    return "\n".join(l.strip() for l in kept[:TRACE_LINES])


def _parse_trx(trx_path: str, run: TestRun) -> None:
    tree = ET.parse(trx_path)
    for res in tree.iter("{%s}UnitTestResult" % _TRX_NS["t"]):
        outcome = res.get("outcome", "")
        if outcome == "Passed":
            run.passed += 1
            continue
        if outcome in ("NotExecuted", "Inconclusive"):
            run.skipped += 1
            continue
        run.failed += 1
        if len(run.failures) >= MAX_FAILURES:
            continue
        message = res.findtext("t:Output/t:ErrorInfo/t:Message", default="", namespaces=_TRX_NS)
        stack = res.findtext("t:Output/t:ErrorInfo/t:StackTrace", default="", namespaces=_TRX_NS)
        frames = _CS_FRAME.findall(stack)
        file, line = (frames[0][0], int(frames[0][1])) if frames else (None, None)
        run.failures.append(TestFailure(name=res.get("testName", "?"), file=_rel(file, run.root), line=line,
                                        message=message.strip()[:500], trace=_cs_trace(stack)))


_BUILD_ERROR = re.compile(r"^(.+?)\((\d+),(\d+)\): error (\w+): (.+?)(?: \[.+\])?$", re.M)


def _run_dotnet(root: str, target: str, test_filter: Optional[str], timeout: int) -> TestRun:
    dotnet = assay_env("DOTNET") or shutil.which("dotnet")
    if not dotnet:
        run = TestRun("dotnet", root, ["dotnet", "test"])
        run.errors, run.exit_code, run.note = 1, 1, "The .NET SDK (dotnet) is not installed."
        return run
    with tempfile.TemporaryDirectory(prefix="assay-tests-") as tmp:
        cmd = [dotnet, "test", target, "--nologo", "--logger", "trx;LogFileName=assay.trx",
               "--results-directory", tmp]
        if test_filter:
            cmd += ["--filter", test_filter]
        run = TestRun("dotnet", root, cmd)
        env = dict(os.environ, DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_NOLOGO="1")
        run.exit_code, out, run.duration_s, run.timed_out = _run(cmd, root, timeout, env)
        for trx in glob.glob(os.path.join(tmp, "**", "*.trx"), recursive=True):
            _parse_trx(trx, run)
    if not run.failures:
        seen = set()
        for file, line, _col, code, message in _BUILD_ERROR.findall(out):
            key = (file, line, code)
            if key in seen or len(run.failures) >= MAX_FAILURES:
                continue
            seen.add(key)
            run.failures.append(TestFailure(name=f"build {code}", file=_rel(file.strip(), root),
                                            line=int(line), message=message.strip()))
        if run.failures:
            run.errors = len(run.failures)
            run.note = "The test project did not build."
    if not run.ok and not run.failures:
        run.output_tail = _tail(out)
    return run


# --------------------------------------------------------------------------- npm

def _run_npm(root: str, test_filter: Optional[str], timeout: int) -> TestRun:
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    cmd = [npm or "npm", "test", "--silent"]
    if test_filter:
        cmd += ["--", test_filter]
    run = TestRun("npm", root, cmd)
    if not npm:
        run.errors, run.exit_code, run.note = 1, 1, "npm is not installed."
        return run
    env = dict(os.environ, CI="1")  # no watch mode
    run.exit_code, out, run.duration_s, run.timed_out = _run(cmd, root, timeout, env)
    if run.exit_code:
        run.failed = 1
        run.output_tail = _tail(out)
    run.note = "npm test output is not parsed; see the output tail."
    return run


# --------------------------------------------------------------------------- entry points

def run_tests(path: str = ".", test_filter: Optional[str] = None, timeout: Optional[int] = None,
              framework: Optional[str] = None) -> TestRun:
    timeout = int(timeout or assay_env("TEST_TIMEOUT") or DEFAULT_TIMEOUT)
    path = os.path.abspath(path)
    if not os.path.exists(path):
        run = TestRun("none", path, [])
        run.errors, run.exit_code, run.note = 1, 1, f"Path not found: {path}"
        return run
    found = detect(path)
    if framework:
        root = found["root"] if found else (path if os.path.isdir(path) else os.path.dirname(path))
        target = found["target"] if found and found["framework"] == framework else root
        found = {"framework": framework, "root": root, "target": target}
    if not found:
        run = TestRun("none", path, [])
        run.note = "No test setup found (pytest/unittest, a .csproj/.sln, or package.json with a test script)."
        return run
    kind, root, target = found["framework"], found["root"], found["target"]
    if kind in ("python", "pytest", "unittest"):
        if os.path.isfile(path) and path.endswith(".py") and os.path.basename(path).startswith("test"):
            target = path
        return _run_python(root, target, test_filter, timeout)
    if kind == "dotnet":
        return _run_dotnet(root, target, test_filter, timeout)
    if kind == "npm":
        return _run_npm(root, test_filter, timeout)
    raise ValueError(f"Unknown test framework: {kind}")


def format_report(run: TestRun) -> str:
    """Short plain-text report for an AI agent or a terminal."""
    if run.framework == "none":
        return run.note
    counts = f"{run.passed} passed, {run.failed} failed"
    if run.errors:
        counts += f", {run.errors} error(s)"
    if run.skipped:
        counts += f", {run.skipped} skipped"
    head = "PASS" if run.ok else "FAIL"
    lines = [f"{head} · {run.framework} · {counts} · {run.duration_s:.1f}s"]
    if run.timed_out:
        lines.append("Timed out; the tests were stopped.")
    if run.note:
        lines.append(run.note)
    for f in run.failures:
        where = f" ({f.file}:{f.line})" if f.file and f.line else (f" ({f.file})" if f.file else "")
        lines.append(f"\n✘ {f.name}{where}")
        if f.message:
            lines.append(f"  {f.message}")
        if f.trace and f.trace.strip() != f.message.strip():
            lines.extend("    " + l for l in f.trace.splitlines())
    hidden = run.failed + run.errors - len(run.failures)
    if run.failures and hidden > 0:
        lines.append(f"\n... and {hidden} more failure(s).")
    if run.output_tail:
        lines.append("\nOutput (tail):\n" + run.output_tail)
    if not run.ok:
        lines.append("\nFix the code (not the tests, unless a test is wrong), then run the tests again.")
    return "\n".join(lines)
