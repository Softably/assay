"""
`assay doctor`: which languages a project uses, which checker Assay will run for each,
and what to install when a checker is missing.

Nothing is installed or changed; the command only looks. Exit code 0 when every language
found in the project gets its full checker, 1 when at least one falls back to a weaker check.
"""

import importlib.util
import json
import os
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from assay.env import env as assay_env

OK = "ok"
DEGRADED = "degraded"  # a weaker check runs (syntax only, pattern fallback, built-in SQL rules)
OFF = "off"  # switched off on purpose with an ASSAY_* variable

_SKIP_DIRS = {"venv", "node_modules", "bin", "obj", "dist", "build", "target", "__pycache__"}
_EXTENSIONS = {".cs": "csharp", ".py": "python", ".ts": "typescript", ".tsx": "typescript",
               ".js": "typescript", ".go": "go", ".rs": "rust", ".sql": "sql"}
_MAX_FILES = 20000


@dataclass
class Check:
    language: str
    status: str
    checker: str
    detail: str = ""
    fix: List[str] = field(default_factory=list)


def detect_languages(root: str) -> Dict[str, int]:
    """File count per language, skipping the folders `assay check` skips."""
    counts: Dict[str, int] = {}
    seen = 0
    if os.path.isfile(root):
        lang = _EXTENSIONS.get(os.path.splitext(root)[1].lower())
        return {lang: 1} if lang else {}
    for _dir, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _SKIP_DIRS]
        for name in names:
            lang = _EXTENSIONS.get(os.path.splitext(name)[1].lower())
            if lang:
                counts[lang] = counts.get(lang, 0) + 1
            seen += 1
            if seen >= _MAX_FILES:
                return counts
    return counts


def _switched_off(var: str) -> bool:
    return (assay_env(var, "auto") or "auto").strip().lower() == "off"


def check_csharp(root: str) -> Check:
    from assay.compiler import roslyn_client as rc

    mode = (assay_env("CSHARP_ENGINE", "auto") or "auto").strip().lower()
    if mode == "pattern":
        return Check("csharp", OFF, "pattern checker", "ASSAY_CSHARP_ENGINE=pattern")
    dotnet = rc.find_dotnet()
    if not dotnet:
        return Check("csharp", DEGRADED, "pattern checker", "dotnet not found",
                     ["Install the .NET 8 SDK or newer: https://dotnet.microsoft.com/download",
                      "Then run: assay roslyn build"])
    host = rc.locate_host()
    if not host:
        return Check("csharp", DEGRADED, "pattern checker", f"dotnet: {dotnet}; Roslyn host not built",
                     ["Run: assay roslyn build"])
    return Check("csharp", OK, "Roslyn", f"dotnet: {dotnet}")


def check_python(root: str) -> Check:
    from assay.compiler.external_checkers import _python_config, find_tool

    if _switched_off("PYTHON_TYPECHECK"):
        return Check("python", OFF, "syntax and AST checks", "ASSAY_PYTHON_TYPECHECK=off")
    probe = os.path.join(os.path.abspath(root), "__assay_doctor__.py")
    configured, _project = _python_config(probe)
    forced = (assay_env("PYTHON_TYPECHECK", "auto") or "auto").strip().lower()
    wanted = forced if forced in ("mypy", "pyright") else configured
    found = {name: find_tool(name, probe) for name in ("mypy", "pyright")}
    if wanted and found.get(wanted):
        return Check("python", OK, wanted, found[wanted] or "")
    if wanted:
        return Check("python", DEGRADED, "syntax and AST checks", f"{wanted} is configured but not installed",
                     [f"pip install {wanted}" if wanted == "mypy" else "npm install -g pyright"])
    if found["mypy"] or found["pyright"]:
        tool = "mypy" if found["mypy"] else "pyright"
        return Check("python", DEGRADED, "syntax and AST checks",
                     f"{tool} is installed, but the project does not configure a type checker",
                     [f"Add a [tool.{tool}] section to pyproject.toml, or set ASSAY_PYTHON_TYPECHECK={tool}"])
    return Check("python", DEGRADED, "syntax and AST checks", "no type checker found",
                 ["pip install mypy", "Then add a [tool.mypy] section to pyproject.toml"])


def check_typescript(root: str) -> Check:
    from assay.compiler.external_checkers import find_tool, find_upwards

    if _switched_off("TS_TYPECHECK"):
        return Check("typescript", OFF, "syntax checks", "ASSAY_TS_TYPECHECK=off")
    probe = os.path.join(os.path.abspath(root), "index.ts")
    tsc = find_tool("tsc", probe)
    if not tsc:
        return Check("typescript", DEGRADED, "syntax checks", "tsc not found",
                     ["npm install --save-dev typescript"])
    config = find_upwards(probe, ("tsconfig.json", "jsconfig.json"))
    if not config:
        return Check("typescript", OK, "tsc (per file)", f"{tsc}; no tsconfig.json, files are checked one by one",
                     ["Optional: npx tsc --init, so imports between files are checked"])
    return Check("typescript", OK, "tsc", f"{tsc}; {config}")


def check_go(root: str) -> Check:
    from assay.compiler.external_checkers import find_tool

    if _switched_off("GO_CHECK"):
        return Check("go", OFF, "syntax checks", "ASSAY_GO_CHECK=off")
    exe = find_tool("go", os.path.join(os.path.abspath(root), "main.go"))
    if not exe:
        return Check("go", DEGRADED, "syntax checks", "go not found", ["Install Go: https://go.dev/dl/"])
    return Check("go", OK, "go build / go vet", exe)


def check_rust(root: str) -> Check:
    if _switched_off("RUST_CHECK"):
        return Check("rust", OFF, "syntax checks", "ASSAY_RUST_CHECK=off")
    cargo, rustc = shutil.which("cargo"), shutil.which("rustc")
    if cargo:
        return Check("rust", OK, "cargo check", cargo)
    if rustc:
        return Check("rust", OK, "rustc (per file)", rustc)
    return Check("rust", DEGRADED, "syntax checks", "cargo and rustc not found",
                 ["Install Rust: https://rustup.rs"])


def check_sql(root: str) -> Check:
    connection = assay_env("SQL_CONNECTION")
    has_pyodbc = importlib.util.find_spec("pyodbc") is not None
    if connection and has_pyodbc:
        return Check("sql", OK, "built-in rules + SQL Server (NOEXEC)", "ASSAY_SQL_CONNECTION is set")
    if connection:
        return Check("sql", DEGRADED, "built-in rules", "ASSAY_SQL_CONNECTION is set but pyodbc is missing",
                     ['pip install "softably-assay[database]"'])
    return Check("sql", OK, "built-in rules", "optional: set ASSAY_SQL_CONNECTION for a live SQL Server check")


_CHECKS = {"csharp": check_csharp, "python": check_python, "typescript": check_typescript,
           "go": check_go, "rust": check_rust, "sql": check_sql}


def docker_status() -> Dict[str, Optional[str]]:
    from assay.compiler.sandbox_runner import _docker_status

    binary, reason = _docker_status()
    return {"available": "yes" if binary else "no", "detail": binary or reason}


def run_doctor(root: str = ".", all_languages: bool = False, as_json: bool = False) -> int:
    from assay import __version__

    root = root or "."
    found = detect_languages(root)
    languages = list(_CHECKS) if all_languages else [lang for lang in _CHECKS if lang in found]
    checks = [_CHECKS[lang](root) for lang in languages]
    docker = docker_status()
    # Only languages the project actually contains decide the exit code.
    failing = [c for c in checks if c.status == DEGRADED and c.language in found]

    if as_json:
        print(json.dumps({"version": __version__, "root": str(Path(root).resolve()), "files": found,
                          "checks": [asdict(c) for c in checks], "docker": docker,
                          "ok": not failing}, indent=2))
        return 1 if failing else 0

    print(f"Softably Assay {__version__} - {Path(root).resolve()}")
    if not checks:
        print("No supported source files found (C#, Python, TypeScript/JavaScript, Go, Rust, SQL).")
        print("Run with --all to see every checker anyway.")
    marks = {OK: "[ok]  ", DEGRADED: "[warn]", OFF: "[off] "}
    for c in checks:
        count = found.get(c.language)
        files = f" ({count} file{'s' if count != 1 else ''})" if count else ""
        print(f"{marks[c.status]} {c.language}{files}: {c.checker}")
        if c.detail:
            print(f"         {c.detail}")
        for step in c.fix:
            print(f"         -> {step}")
    print(f"[info] Docker sandbox (assay test, synthesize): "
          f"{'available' if docker['available'] == 'yes' else docker['detail']}")
    if failing:
        print(f"\n{len(failing)} language(s) run a weaker check than they could. Follow the steps above.")
    else:
        print("\nEvery language in this project gets its full check.")
    return 1 if failing else 0
