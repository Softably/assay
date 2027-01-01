"""
Softably Assay - Local-First Codebase Checker Engine

Executes zero-latency in-memory AST and compiler inspections on local CPU
across C#, Python, TypeScript, and SQL files in a directory or file path.
Zero server calls, zero data leakage, $0 hosting cost.
"""

import fnmatch
import os
import subprocess
import sys
import time
from typing import List, Dict, Any, Optional, Tuple

from assay import __version__
from assay.compiler import external_checkers
from assay.compiler.factory import CompilerEngineFactory
from assay.compiler.base import CompilationResult, DiagnosticSeverity
from assay.compiler.security_sentry import SecuritySentry, is_test_path

SUPPORTED_EXTENSIONS = {
    ".cs": "csharp",
    ".py": "python",
    ".ts": "typescript",
    ".js": "typescript",
    ".sql": "sql",
    ".go": "go",
    ".rs": "rust"
}


IGNORE_FILE = ".assayignore"


def load_ignore_patterns(root: str) -> List[str]:
    """`.assayignore`: one glob per line (paths relative to the root, `/` separators, `#` comments).
    A pattern ending in `/` skips that whole folder."""
    path = os.path.join(root, IGNORE_FILE)
    if not os.path.isfile(path):
        return []
    with open(path, "r", encoding="utf-8") as fh:
        return [ln.strip() for ln in fh if ln.strip() and not ln.lstrip().startswith("#")]


def is_ignored(rel_path: str, patterns: List[str]) -> bool:
    rel = rel_path.replace(os.sep, "/")
    while rel.startswith("./"):
        rel = rel[2:]
    for pat in patterns:
        if pat.endswith("/"):
            if rel.startswith(pat) or ("/" + pat) in ("/" + rel):
                return True
        elif fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(os.path.basename(rel), pat):
            return True
    return False


def staged_files(root: str = ".") -> Optional[List[str]]:
    """Files added, copied or modified in the git index (what the next commit will contain).
    Returns None when this is not a git repository."""
    try:
        out = subprocess.run(
            ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM", "-z"],
            cwd=root, capture_output=True, check=True,
        ).stdout.decode("utf-8", errors="replace")
    except (OSError, subprocess.CalledProcessError):
        return None
    return [os.path.join(root, p) for p in out.split("\0") if p]


def _diag_dict(d) -> Dict[str, Any]:
    return {"line": d.line, "column": d.column, "code": d.code,
            "severity": getattr(d.severity, "value", str(d.severity)), "message": d.message}


def run_check(
    target_path: str, verbose: bool = False, files: Optional[List[str]] = None, policy=None, policy_path: Optional[str] = None,
    fail_on: Optional[str] = None,
):
    """
    Checks a file or folder recursively (or only `files`, e.g. the staged ones) and returns a
    `CheckReport` with every file's diagnostics, SHA-256 and engine. The team policy
    (`.assay.toml`, see assay.core.policy) decides rule severities and when the check fails.
    Paths listed in `.assayignore` or the policy's `ignore` are skipped.
    """
    from assay.core import policy as policy_mod
    from assay.core.report import CheckReport, sha256_text, utc_now

    if policy is None:
        policy = policy_mod.load(target_path, explicit=policy_path)
    if fail_on:
        policy.fail_on = fail_on  # command-line override of the policy's fail_on
    report = CheckReport(target=target_path, policy=policy.to_dict(), started_at=utc_now())
    start_time = time.perf_counter()
    files_to_scan: List[Tuple[str, str]] = []
    base = target_path if os.path.isdir(target_path) else os.path.dirname(target_path) or "."
    ignore = load_ignore_patterns(base) + list(policy.ignore)

    def keep(full_path: str) -> bool:
        return not is_ignored(os.path.relpath(full_path, base), ignore)

    if files is not None:
        for full_p in files:
            ext = os.path.splitext(full_p)[1].lower()
            if ext in SUPPORTED_EXTENSIONS and os.path.isfile(full_p) and keep(full_p):
                files_to_scan.append((full_p, SUPPORTED_EXTENSIONS[ext]))
    elif os.path.isfile(target_path):
        ext = os.path.splitext(target_path)[1].lower()
        if ext in SUPPORTED_EXTENSIONS:
            files_to_scan.append((target_path, SUPPORTED_EXTENSIONS[ext]))
    elif os.path.isdir(target_path):
        for root, dirs, names in os.walk(target_path):
            # Skip hidden folders, venv, node_modules, build outputs, private web public/storage
            dirs[:] = [d for d in dirs if not d.startswith('.') and d not in ('venv', 'node_modules', 'bin', 'obj', 'dist', '__pycache__', 'public', 'storage')]
            for file in names:
                ext = os.path.splitext(file)[1].lower()
                if ext in SUPPORTED_EXTENSIONS:
                    full_p = os.path.join(root, file)
                    if keep(full_p):
                        files_to_scan.append((full_p, SUPPORTED_EXTENSIONS[ext]))

    if not files_to_scan:
        print(f"[!] No supported code files found in: {target_path}")
        return report

    total_scanned = len(files_to_scan)
    print(f"\nSoftably Assay v{__version__} · local code check")
    print(f"================================================================================")
    print(f"[*] Target Path: {os.path.abspath(target_path)}")
    print(f"[*] Files: {total_scanned} | Runs on this machine, no code leaves it")
    if policy.path:
        print(f"[*] Policy: {policy.path}")
    print("")

    security_sentry = SecuritySentry()
    from assay.core.license_manager import AssayLicenseManager
    is_pro = AssayLicenseManager.has_pro_access()

    # Each project-wide tool (mypy, tsc, cargo) runs once for all files instead of once per file.
    with external_checkers.batch([p for p, _ in files_to_scan]):
        for file_path, lang in files_to_scan:
            rel_path = os.path.relpath(file_path, target_path) if os.path.isdir(target_path) else os.path.basename(file_path)

            # Only reachable when license enforcement is switched back on (see license_manager.LICENSE_ENFORCED).
            if lang in ("csharp", "sql") and not is_pro:
                print(f"  [locked] {rel_path} ({lang.upper()}): C# and SQL checks need a Pro license.")
                print("           Activate one with: assay license activate <LICENSE_KEY>")
                report.files.append({"file": rel_path, "language": lang, "is_success": False, "duration_ms": 0.0,
                                     "errors": 1, "warnings": 0, "locked": True, "diagnostics": []})
                report.errors += 1
                continue

            try:
                with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                    code_content = f.read()

                engine = CompilerEngineFactory.get_engine(lang)
                comp_res: CompilationResult = engine.analyze_file(code_content, file_path)
                sec_diags = security_sentry.scan(code_content, lang) if (is_pro and not is_test_path(file_path)) else []
                diagnostics = policy.apply(list(comp_res.diagnostics) + list(sec_diags))

                errs = [d for d in diagnostics if d.severity == DiagnosticSeverity.ERROR]
                warns = [d for d in diagnostics if d.severity == DiagnosticSeverity.WARNING]

                if errs:
                    print(f"  [✘] {rel_path} ({lang.upper()}) → {len(errs)} Error(s) | {comp_res.execution_time_ms:.1f}ms")
                    for d in errs:
                        print(f"      • Line {d.line}:{d.column} [{d.code}] {d.message}")
                elif warns:
                    print(f"  [!] {rel_path} ({lang.upper()}) → {len(warns)} Warning(s) | {comp_res.execution_time_ms:.1f}ms")
                    if verbose:
                        for d in warns:
                            print(f"      • Line {d.line}:{d.column} [{d.code}] {d.message}")
                else:
                    print(f"  [✔] {rel_path} ({lang.upper()}) → Verified Clean ({comp_res.execution_time_ms:.1f}ms)")

                report.errors += len(errs)
                report.warnings += len(warns)
                report.files.append({
                    "file": rel_path.replace(os.sep, "/"),
                    "language": lang,
                    "engine": getattr(engine, "last_backend", None) or type(engine).__name__.replace("CompilerEngine", "").lower(),
                    "sha256": sha256_text(code_content),
                    "is_success": not errs,
                    "duration_ms": round(comp_res.execution_time_ms, 1),
                    "errors": len(errs),
                    "warnings": len(warns),
                    "diagnostics": [_diag_dict(d) for d in diagnostics],
                })

            except Exception as err:
                print(f"  [!] Error reading file '{rel_path}': {err}")

    report.duration_ms = (time.perf_counter() - start_time) * 1000
    report.passed = not policy.failed(report.errors, report.warnings)

    print(f"\n================================================================================")
    if report.passed:
        extra = f", {report.errors} error(s) reported only (fail_on = never)" if report.errors else ""
        print(f"✔ Assay check passed: {total_scanned} file(s) ({report.duration_ms:.1f} ms){extra}.")
    elif report.errors:
        print(f"✘ Assay check failed: {report.errors} error(s) in {total_scanned} file(s).")
    else:
        print(f"✘ Assay check failed: {report.warnings} warning(s) in {total_scanned} file(s) (policy: {policy.path}).")
    return report


def run_local_code_check(
    target_path: str, verbose: bool = False, files: Optional[List[str]] = None
) -> Tuple[bool, int, int, List[Dict[str, Any]]]:
    """Older API: (is_all_clean, total_files_scanned, total_errors_found, report_results)."""
    report = run_check(target_path, verbose=verbose, files=files)
    return report.passed, len(report.files), report.errors, report.files
