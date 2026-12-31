"""
Machine-readable output for `assay check`.

  json   Every file and diagnostic, for scripts.
  sarif  SARIF 2.1.0, for GitHub code scanning and other SARIF viewers.
  audit  A signed-off record of one check: tool version, git commit, policy (with its hash),
         which engine checked each file (e.g. Roslyn or the pattern fallback), a SHA-256 of
         every file and every finding. Two audits with the same hashes checked the same code.

All three are built from the `CheckReport` that `run_local_code_check` returns.
"""

import datetime
import hashlib
import json
import os
import platform
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from astrix import __version__

TOOL_NAME = "Softably Assay"
INFO_URI = "https://docs.softably.tech/en/assay"
SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
SARIF_LEVEL = {"ERROR": "error", "WARNING": "warning", "INFO": "note"}


@dataclass
class CheckReport:
    target: str
    files: List[Dict[str, Any]] = field(default_factory=list)
    policy: Optional[Dict[str, Any]] = None
    passed: bool = True
    errors: int = 0
    warnings: int = 0
    duration_ms: float = 0.0
    started_at: str = ""

    def summary(self) -> Dict[str, Any]:
        return {"passed": self.passed, "files": len(self.files), "errors": self.errors,
                "warnings": self.warnings, "duration_ms": round(self.duration_ms, 1)}


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def _posix(path: str) -> str:
    return path.replace("\\", "/")


# --------------------------------------------------------------------------- json

def to_json(report: CheckReport) -> Dict[str, Any]:
    return {
        "tool": {"name": TOOL_NAME, "version": __version__},
        "target": os.path.abspath(report.target),
        "summary": report.summary(),
        "policy": report.policy,
        "files": report.files,
    }


# --------------------------------------------------------------------------- sarif

def to_sarif(report: CheckReport) -> Dict[str, Any]:
    rules: Dict[str, Dict[str, Any]] = {}
    results = []
    for f in report.files:
        for d in f.get("diagnostics", []):
            code = d["code"] or "ASSAY"
            if code not in rules:
                rules[code] = {
                    "id": code,
                    "name": code,
                    "shortDescription": {"text": d["message"][:200]},
                    "helpUri": INFO_URI,
                    "properties": {"language": f["language"]},
                }
            results.append({
                "ruleId": code,
                "level": SARIF_LEVEL.get(d["severity"], "warning"),
                "message": {"text": d["message"]},
                "locations": [{
                    "physicalLocation": {
                        "artifactLocation": {"uri": _posix(f["file"]), "uriBaseId": "%SRCROOT%"},
                        "region": {"startLine": max(1, int(d.get("line") or 1)),
                                   "startColumn": max(1, int(d.get("column") or 1))},
                    }
                }],
            })
    root_uri = "file:///" + _posix(os.path.abspath(report.target if os.path.isdir(report.target)
                                                   else os.path.dirname(report.target) or ".")).lstrip("/") + "/"
    return {
        "$schema": SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": [{
            "tool": {"driver": {"name": TOOL_NAME, "version": __version__, "semanticVersion": __version__,
                                "informationUri": INFO_URI, "rules": list(rules.values())}},
            "originalUriBaseIds": {"%SRCROOT%": {"uri": root_uri}},
            "results": results,
            "invocations": [{"executionSuccessful": True}],
        }],
    }


# --------------------------------------------------------------------------- audit

def _git(root: str, *args: str) -> Optional[str]:
    try:
        out = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def _engines() -> Dict[str, Any]:
    info: Dict[str, Any] = {"python": platform.python_version()}
    try:
        from astrix.compiler import roslyn_client
        from astrix.env import env as assay_env
        host = roslyn_client.locate_host()
        info["roslyn"] = {"dotnet": roslyn_client.find_dotnet(), "host": str(host) if host else None,
                          "mode": assay_env("CSHARP_ENGINE", "auto")}
    except Exception as exc:  # the audit must not fail because of this
        info["roslyn"] = {"error": str(exc)}
    return info


def to_audit(report: CheckReport) -> Dict[str, Any]:
    root = report.target if os.path.isdir(report.target) else (os.path.dirname(report.target) or ".")
    commit = _git(root, "rev-parse", "HEAD")
    dirty = _git(root, "status", "--porcelain")
    files = [{
        "file": _posix(f["file"]),
        "sha256": f.get("sha256"),
        "language": f["language"],
        "engine": f.get("engine"),
        "errors": f.get("errors", 0),
        "warnings": f.get("warnings", 0),
        "findings": f.get("diagnostics", []),
    } for f in report.files]
    body = {
        "audit_version": 1,
        "tool": {"name": TOOL_NAME, "version": __version__},
        "started_at": report.started_at,
        "finished_at": utc_now(),
        "target": os.path.abspath(report.target),
        "host": {"os": platform.system(), "os_version": platform.release(), "machine": platform.machine()},
        "git": {"commit": commit, "branch": _git(root, "rev-parse", "--abbrev-ref", "HEAD"),
                "dirty": bool(dirty) if dirty is not None else None} if commit else None,
        "policy": report.policy,
        "engines": _engines(),
        "summary": report.summary(),
        "verdict": "PASS" if report.passed else "FAIL",
        "files": files,
    }
    # One hash over all file hashes: the same value means the same code was checked.
    body["content_sha256"] = hashlib.sha256(
        "\n".join(f"{x['file']}:{x['sha256']}" for x in sorted(files, key=lambda x: x["file"])).encode()
    ).hexdigest()
    return body


def to_markdown(audit: Dict[str, Any]) -> str:
    """Readable version of an audit (for PR comments or attaching to a release)."""
    s = audit["summary"]
    lines = [
        f"# Softably Assay audit · {audit['verdict']}",
        "",
        f"- Tool: {audit['tool']['name']} {audit['tool']['version']}",
        f"- Time: {audit['started_at']} → {audit['finished_at']}",
    ]
    if audit.get("git"):
        g = audit["git"]
        lines.append(f"- Commit: `{g['commit']}` ({g['branch']}){' + uncommitted changes' if g['dirty'] else ''}")
    pol = audit.get("policy") or {}
    lines.append(f"- Policy: {pol.get('path') or 'defaults'}" + (f" (sha256 `{pol['sha256'][:12]}`)" if pol.get("sha256") else ""))
    lines.append(f"- Files: {s['files']} · errors: {s['errors']} · warnings: {s['warnings']}")
    lines.append(f"- Content hash: `{audit['content_sha256']}`")
    lines += ["", "| File | Engine | Errors | Warnings | SHA-256 |", "| :--- | :--- | ---: | ---: | :--- |"]
    for f in audit["files"]:
        lines.append(f"| `{f['file']}` | {f['engine'] or '-'} | {f['errors']} | {f['warnings']} | `{(f['sha256'] or '')[:12]}` |")
    findings = [(f["file"], d) for f in audit["files"] for d in f["findings"]]
    if findings:
        lines += ["", "## Findings", ""]
        for file, d in findings:
            lines.append(f"- **{d['severity']}** `{file}:{d['line']}` [{d['code']}] {d['message']}")
    return "\n".join(lines) + "\n"


def write(data: Any, path: Optional[str]) -> None:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    if path in (None, "-"):
        sys.stdout.write(text + ("" if text.endswith("\n") else "\n"))
        sys.stdout.flush()
        return
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
