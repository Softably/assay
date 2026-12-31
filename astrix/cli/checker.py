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

from astrix import __version__
from astrix.compiler.factory import CompilerEngineFactory
from astrix.compiler.base import CompilationResult, DiagnosticSeverity
from astrix.compiler.security_sentry import SecuritySentry, is_test_path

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


def run_local_code_check(
    target_path: str, verbose: bool = False, files: Optional[List[str]] = None
) -> Tuple[bool, int, int, List[Dict[str, Any]]]:
    """
    Scans file or folder recursively (or only `files`, e.g. the staged ones), executes local
    compiler/AST analysis, returns (is_all_clean, total_files_scanned, total_errors_found, report_results).
    Paths listed in `.assayignore` under target_path are skipped.
    """
    start_time = time.perf_counter()
    files_to_scan: List[Tuple[str, str]] = []
    ignore = load_ignore_patterns(target_path if os.path.isdir(target_path) else os.path.dirname(target_path) or ".")

    def keep(full_path: str) -> bool:
        base = target_path if os.path.isdir(target_path) else os.path.dirname(target_path) or "."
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
        for root, dirs, files in os.walk(target_path):
            # Skip hidden folders, venv, node_modules, build outputs, private web public/storage
            dirs[:] = [d for d in dirs if not d.startswith('.') and d not in ('venv', 'node_modules', 'bin', 'obj', 'dist', '__pycache__', 'public', 'storage')]
            for file in files:
                ext = os.path.splitext(file)[1].lower()
                if ext in SUPPORTED_EXTENSIONS:
                    full_p = os.path.join(root, file)
                    if keep(full_p):
                        files_to_scan.append((full_p, SUPPORTED_EXTENSIONS[ext]))

    if not files_to_scan:
        print(f"[!] No supported code files found in: {target_path}")
        return True, 0, 0, []

    total_scanned = len(files_to_scan)
    total_errors = 0
    results: List[Dict[str, Any]] = []

    print(f"\nSoftably Assay v{__version__} · local code check")
    print(f"================================================================================")
    print(f"[*] Target Path: {os.path.abspath(target_path)}")
    print(f"[*] Files: {total_scanned} | Runs on this machine, no code leaves it\n")

    security_sentry = SecuritySentry()
    from astrix.core.license_manager import AstrixLicenseManager
    is_pro = AstrixLicenseManager.has_pro_access()

    for file_path, lang in files_to_scan:
        rel_path = os.path.relpath(file_path, target_path) if os.path.isdir(target_path) else os.path.basename(file_path)
        
        # Free Community Tier gates: C# Roslyn and SQL Compiler checks require Developer Pro
        if lang in ("csharp", "sql") and not is_pro:
            print(f"  [🔒 PRO] {rel_path} ({lang.upper()}) → C# Roslyn & SQL derin denetimi Developer Pro lisansı gerektirir.")
            print(f"           Aktifleştirmek için: assay license activate <LISANS_ANAHTARI>")
            results.append({
                "file": rel_path,
                "language": lang,
                "is_success": False,
                "duration_ms": 0.0,
                "errors": 1,
                "locked": True
            })
            total_errors += 1
            continue

        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                code_content = f.read()

            engine = CompilerEngineFactory.get_engine(lang)
            comp_res: CompilationResult = engine.analyze_file(code_content, file_path)
            sec_diags = security_sentry.scan(code_content, lang) if (is_pro and not is_test_path(file_path)) else []
            comp_res.diagnostics.extend(sec_diags)

            error_count = sum(1 for d in comp_res.diagnostics if d.severity == DiagnosticSeverity.ERROR)
            warning_count = sum(1 for d in comp_res.diagnostics if d.severity == DiagnosticSeverity.WARNING)

            if error_count > 0:
                total_errors += error_count
                print(f"  [✘] {rel_path} ({lang.upper()}) → {error_count} Error(s) | {comp_res.execution_time_ms:.1f}ms")
                for d in comp_res.diagnostics:
                    if d.severity == DiagnosticSeverity.ERROR:
                        print(f"      • Line {d.line}:{d.column} [{d.code}] {d.message}")
            elif warning_count > 0:
                print(f"  [!] {rel_path} ({lang.upper()}) → {warning_count} Warning(s) | {comp_res.execution_time_ms:.1f}ms")
                if verbose:
                    for d in comp_res.diagnostics:
                        print(f"      • Line {d.line}:{d.column} [{d.code}] {d.message}")
            else:
                print(f"  [✔] {rel_path} ({lang.upper()}) → Verified Clean ({comp_res.execution_time_ms:.1f}ms)")

            results.append({
                "file": rel_path,
                "language": lang,
                "is_success": comp_res.is_success,
                "duration_ms": comp_res.execution_time_ms,
                "errors": error_count,
                "warnings": warning_count
            })

        except Exception as err:
            print(f"  [!] Error reading file '{rel_path}': {err}")

    elapsed_total = (time.perf_counter() - start_time) * 1000

    print(f"\n================================================================================")
    if total_errors == 0:
        print(f"✔ Assay check passed: {total_scanned} file(s) clean ({elapsed_total:.1f} ms).")
        return True, total_scanned, 0, results
    else:
        print(f"✘ Assay check failed: {total_errors} error(s) in {total_scanned} file(s).")
        return False, total_scanned, total_errors, results
