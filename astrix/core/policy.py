"""
Team policy for `assay check`: which rules count, and when a check fails.

Assay looks for `.assay.toml` (or `[tool.assay]` in `pyproject.toml`) in the checked folder and
its parents, up to the git root:

    # .assay.toml
    fail_on = "error"          # "error" (default), "warning", or "never" (report only)
    max_warnings = 50          # optional: fail when there are more warnings than this
    ignore = ["generated/", "*.Designer.cs"]   # same globs as .assayignore

    [rules]                    # per rule code; globs work ("SEC*", "CS86*")
    CS8618 = "off"             # "off", "warning" or "error"
    SEC006 = "warning"

Exact codes win over globs; among globs, the longest pattern wins.
"""

import fnmatch
import hashlib
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from astrix.compiler.base import Diagnostic, DiagnosticSeverity

POLICY_FILE = ".assay.toml"
FAIL_ON = ("error", "warning", "never")
RULE_LEVELS = ("off", "warning", "error", "info")
MAX_DEPTH = 12


class PolicyError(ValueError):
    pass


@dataclass
class Policy:
    fail_on: str = "error"
    max_warnings: Optional[int] = None
    ignore: List[str] = field(default_factory=list)
    rules: Dict[str, str] = field(default_factory=dict)
    path: Optional[str] = None
    sha256: Optional[str] = None

    def level_for(self, code: str) -> Optional[str]:
        if code in self.rules:
            return self.rules[code]
        matches = [p for p in self.rules if any(c in p for c in "*?[") and fnmatch.fnmatchcase(code, p)]
        if not matches:
            return None
        return self.rules[max(matches, key=len)]

    def apply(self, diagnostics: List[Diagnostic]) -> List[Diagnostic]:
        """Drop rules that are off and change severities as the policy says."""
        out = []
        for d in diagnostics:
            level = self.level_for(d.code)
            if level == "off":
                continue
            if level:
                d.severity = DiagnosticSeverity[level.upper()]
            out.append(d)
        return out

    def failed(self, errors: int, warnings: int) -> bool:
        if self.fail_on == "never":
            return False
        if errors:
            return True
        if self.fail_on == "warning" and warnings:
            return True
        return self.max_warnings is not None and warnings > self.max_warnings

    def to_dict(self) -> Dict:
        return {"path": self.path, "sha256": self.sha256, "fail_on": self.fail_on,
                "max_warnings": self.max_warnings, "ignore": list(self.ignore), "rules": dict(self.rules)}


def _toml_loads(text: str) -> Dict:
    try:
        import tomllib  # Python 3.11+
    except ImportError:
        try:
            import tomli as tomllib  # type: ignore
        except ImportError as exc:
            raise PolicyError("Reading .assay.toml on Python < 3.11 needs the 'tomli' package.") from exc
    try:
        return tomllib.loads(text)
    except Exception as exc:
        raise PolicyError(f"Invalid TOML: {exc}") from exc


def parse(data: Dict, path: Optional[str] = None, raw: bytes = b"") -> Policy:
    where = path or "policy"
    known = {"fail_on", "max_warnings", "ignore", "rules"}
    unknown = sorted(set(data) - known)
    if unknown:
        raise PolicyError(f"{where}: unknown setting(s): {', '.join(unknown)}")
    fail_on = str(data.get("fail_on", "error")).lower()
    if fail_on not in FAIL_ON:
        raise PolicyError(f"{where}: fail_on must be one of {', '.join(FAIL_ON)}")
    max_warnings = data.get("max_warnings")
    if max_warnings is not None and (not isinstance(max_warnings, int) or max_warnings < 0):
        raise PolicyError(f"{where}: max_warnings must be a whole number >= 0")
    ignore = data.get("ignore", [])
    if not isinstance(ignore, list) or not all(isinstance(p, str) for p in ignore):
        raise PolicyError(f"{where}: ignore must be a list of strings")
    rules = {}
    for code, level in (data.get("rules") or {}).items():
        level = str(level).lower()
        if level not in RULE_LEVELS:
            raise PolicyError(f"{where}: rule {code} must be one of {', '.join(RULE_LEVELS)}")
        rules[str(code)] = level
    return Policy(fail_on=fail_on, max_warnings=max_warnings, ignore=ignore, rules=rules, path=path,
                  sha256=hashlib.sha256(raw).hexdigest() if raw else None)


def load_file(path: str) -> Policy:
    with open(path, "rb") as fh:
        raw = fh.read()
    data = _toml_loads(raw.decode("utf-8"))
    if os.path.basename(path) == "pyproject.toml":
        data = (data.get("tool") or {}).get("assay") or {}
    return parse(data, path=os.path.abspath(path), raw=raw)


def find(start: str) -> Optional[str]:
    cur = os.path.abspath(start if os.path.isdir(start) else (os.path.dirname(start) or "."))
    for _ in range(MAX_DEPTH):
        candidate = os.path.join(cur, POLICY_FILE)
        if os.path.isfile(candidate):
            return candidate
        pyproject = os.path.join(cur, "pyproject.toml")
        if os.path.isfile(pyproject):
            try:
                with open(pyproject, "rb") as fh:
                    if b"[tool.assay" in fh.read():
                        return pyproject
            except OSError:
                pass
        if os.path.isdir(os.path.join(cur, ".git")):
            return None
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent
    return None


def load(start: str, explicit: Optional[str] = None) -> Policy:
    """The policy for `start` (explicit file, else the nearest one, else the defaults)."""
    path = explicit or find(start)
    return load_file(path) if path else Policy()
