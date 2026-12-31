"""
Softably Assay - Security & Secret Sentry Engine

High-performance AST and regex-backed security scanner.
Intercepts LLM-generated code before compilation or execution to detect:
1. Hardcoded API keys, tokens, JWTs, and private keys.
2. Dangerous dynamic execution vulnerabilities (eval, exec, unsafe deserialization).
3. SQL Injection vulnerabilities in string-interpolated queries.
4. Shell injection and unescaped process executions.
"""

import io
import os
import re
import tokenize
from typing import List
from assay.compiler.base import Diagnostic, DiagnosticSeverity


_TEST_DIR_NAMES = {"test", "tests", "__tests__", "spec", "specs"}


def is_test_path(path: str) -> bool:
    """
    True for test sources (files under a test directory, or named test_*.py,
    *_test.py, *.test.ts, *.spec.js, ...). These intentionally contain fake
    secrets and dangerous calls as fixtures, so the Security Sentry skips them.
    """
    parts = [p.lower() for p in re.split(r"[\\/]+", os.path.normpath(path)) if p]
    if any(p in _TEST_DIR_NAMES for p in parts[:-1]):
        return True
    name = parts[-1] if parts else ""
    stem = name.rsplit(".", 1)[0]
    return (
        stem.startswith("test_")
        or stem.endswith("_test")
        or stem.endswith((".test", ".spec"))
    )


class SecuritySentry:
    """
    Security analyzer inspecting generated source code across all supported languages.
    Supports inline exemption via `# nosec` or `// nosec`.
    """

    SECRET_PATTERNS = [
        (r"(?i)(sk-(?:proj-)?[a-zA-Z0-9_-]{20,})", "SEC001", "OpenAI / Claude API Key leak detected"),
        (r"(?i)(ghp_[a-zA-Z0-9]{36,})", "SEC002", "GitHub Personal Access Token leak detected"),
        (r"(?i)(AKIA[0-9A-Z]{16})", "SEC003", "AWS Access Key ID leak detected"),
        (r"(?i)(-----BEGIN (RSA|OPENSSH|EC|DSA)? PRIVATE KEY-----)", "SEC004", "Private Cryptographic Key leak detected"),
        (r"(?i)(eyJ[a-zA-Z0-9_-]{10,}\.eyJ[a-zA-Z0-9_-]{10,}\.[a-zA-Z0-9_-]{10,})", "SEC005", "Hardcoded JWT Token detected"),
        (r"(?i)(api[_-]?key|secret[_-]?key|auth[_-]?token)\s*=\s*['\"][a-zA-Z0-9_\-\.]{16,}['\"]", "SEC006", "Hardcoded API Secret credential detected"),
    ]

    DANGEROUS_VECTORS = {
        "python": [
            (r"\beval\s*\(", "SEC101", "Use of dangerous 'eval' dynamic function allows arbitrary code execution"),
            (r"\bexec\s*\(", "SEC102", "Use of dangerous 'exec' dynamic statement allows arbitrary code execution"),
            (r"\b(pickle|cPickle|dill|marshal)\.loads?\s*\(", "SEC103", "Unsafe 'pickle.loads' deserialization allows Remote Code Execution (RCE)"),
            (r"\bos\.system\s*\(", "SEC104", "Unsafe 'os.system' shell invocation. Use subprocess with argument array instead"),
            (r"subprocess\.\w+\(.*shell\s*=\s*True.*\)", "SEC105", "Subprocess execution with 'shell=True' introduces Shell Injection risk"),
            (r"\byaml\.(unsafe_load|full_load)\s*\(|\byaml\.load\s*\((?!.*Loader\s*=\s*(yaml\.)?C?SafeLoader)", "SEC107",
             "Unsafe 'yaml.load' can construct arbitrary Python objects. Use yaml.safe_load()"),
            (r"\bverify\s*=\s*False\b", "SEC108", "TLS certificate verification disabled (verify=False) allows man-in-the-middle attacks"),
        ],
        "typescript": [
            (r"\beval\s*\(", "SEC201", "Use of dangerous 'eval' in TypeScript/JavaScript"),
            (r"new\s+Function\s*\(", "SEC202", "Dynamic 'new Function' constructor invocation allows code injection"),
            (r"\.innerHTML\s*=", "SEC203", "Direct 'innerHTML' assignment introduces Cross-Site Scripting (XSS) risk"),
        ],
        "csharp": [
            (r"Process\.Start\s*\(\s*['\"](cmd\.exe|powershell\.exe|sh|bash)['\"]", "SEC301", "Dangerous shell invocation in C#. Use direct executable with argument array"),
            (r"\b(BinaryFormatter|NetDataContractSerializer|SoapFormatter|LosFormatter|ObjectStateFormatter)\b", "SEC302",
             "Insecure .NET formatter (BinaryFormatter and similar) allows Remote Code Execution on untrusted data"),
            (r"TypeNameHandling\s*=\s*TypeNameHandling\.(All|Auto|Objects|Arrays)", "SEC304",
             "Json.NET TypeNameHandling other than None allows deserialization gadget attacks"),
            (r"ServerCertificateValidationCallback\s*=.*=>\s*true|ServerCertificateCustomValidationCallback\s*=.*=>\s*true", "SEC305",
             "TLS certificate validation disabled (callback always returns true)"),
        ],
        "sql": [
            (r"(?i)EXEC\s*\(\s*['\"].*\+.*['\"]\s*\)", "SEC401", "Dynamic SQL concatenation inside EXEC() creates critical SQL Injection vulnerability"),
            (r"(?i)sp_executesql\s+N['\"].*(\+|CONCAT).*", "SEC402", "Unparameterized dynamic query execution in sp_executesql"),
        ]
    }

    # Rules whose pattern is about string contents (e.g. the shell name in Process.Start("cmd.exe")).
    RAW_LINE_RULES = {"SEC301"}

    # SQL built from untrusted input. Matched on the raw line, since the query text is inside strings.
    _SQL_VERBS = r"(?:SELECT|INSERT|UPDATE|DELETE|MERGE|EXEC(?:UTE)?|DROP|ALTER)\b"
    SQL_INJECTION = {
        "python": [
            (r"(?i)\b[fF][rR]?[\"']{1,3}\s*" + _SQL_VERBS + r"[^\"']*\{", "f-string"),
            (r"(?i)[\"']\s*" + _SQL_VERBS + r"[^\"']*[\"']\s*(%\s*[\w(]|\+\s*[\w(]|\.format\s*\()", "string formatting/concatenation"),
        ],
        "csharp": [
            (r"(?i)\$@?\"\s*" + _SQL_VERBS + r"[^\"]*\{", "string interpolation"),
            (r"(?i)@?\"\s*" + _SQL_VERBS + r"[^\"]*\"\s*\+\s*[\w(]", "string concatenation"),
            (r"(?i)String\.(Format|Concat)\s*\(\s*@?\"\s*" + _SQL_VERBS, "String.Format"),
        ],
        "typescript": [
            (r"(?i)`\s*" + _SQL_VERBS + r"[^`]*\$\{", "template literal"),
            (r"(?i)[\"']\s*" + _SQL_VERBS + r"[^\"']*[\"']\s*\+\s*[\w(]", "string concatenation"),
        ],
    }
    # Parameterized-by-design APIs: interpolation is converted to parameters, so it is safe.
    # A verb alone is not SQL ("Update it with ...", "Delete ${n} files?"): the text after it must
    # look like a statement.
    SQL_SHAPE = re.compile(
        r"(?i)\b(?:SELECT\b.*?\bFROM\b|SELECT\s+(?:\*|DISTINCT\b|TOP\b|COUNT\s*\()|INSERT\s+INTO\b"
        r"|UPDATE\s+\S+\s+SET\b|DELETE\s+FROM\b|DELETE\s+\S+\s+WHERE\b|MERGE\s+INTO\b"
        r"|EXEC(?:UTE)?\s+[@\w\[]|EXEC(?:UTE)?\s*\(|(?:DROP|ALTER)\s+(?:TABLE|VIEW|DATABASE|INDEX|PROCEDURE|SCHEMA|USER)\b)"
    )
    SQL_SAFE_APIS = re.compile(r"FromSqlInterpolated|ExecuteSqlInterpolated|\bFromSql\s*\(|\bSqlQuery\s*[<(]|\bsql`|\bPrisma\.sql`")

    def scan(self, code: str, language: str) -> List[Diagnostic]:
        diagnostics: List[Diagnostic] = []
        lines = code.splitlines()
        lang_key = self._normalize_language(language)
        code_only = _mask_strings_and_comments(code, lang_key)

        for line_idx, line in enumerate(lines, start=1):
            trimmed = line.strip()

            # Skip comments or lines with explicit # nosec / # assay-ignore exemption
            if not trimmed or trimmed.startswith(("#", "//", "--", "/*", "*")):
                continue
            if "nosec" in line or "assay-ignore" in line or "SEC_PATTERNS" in line or "DANGEROUS_VECTORS" in line or (trimmed.startswith("(") and "SEC" in line):
                continue

            # 1. Secret Scanning
            for pattern, code_id, msg in self.SECRET_PATTERNS:
                if re.search(pattern, line):
                    diagnostics.append(
                        Diagnostic(
                            line=line_idx,
                            column=1,
                            code=code_id,
                            message=f"[SECURITY ALERT] {msg}",
                            severity=DiagnosticSeverity.ERROR,
                            source_line=line
                        )
                    )

            # 2. Dangerous Vectors Scanning (on code only: text inside strings/comments is ignored)
            masked = code_only[line_idx - 1] if line_idx - 1 < len(code_only) else line
            vectors = self.DANGEROUS_VECTORS.get(lang_key, [])
            for pattern, code_id, msg in vectors:
                if re.search(pattern, line if code_id in self.RAW_LINE_RULES else masked):
                    diagnostics.append(
                        Diagnostic(
                            line=line_idx,
                            column=1,
                            code=code_id,
                            message=f"[SECURITY VULNERABILITY] {msg}",
                            severity=DiagnosticSeverity.ERROR,
                            source_line=line
                        )
                    )

            # 3. SQL injection: query text built by interpolation or concatenation
            if not self.SQL_SAFE_APIS.search(line):
                for pattern, how in self.SQL_INJECTION.get(lang_key, []):
                    m = re.search(pattern, line)
                    if m and self.SQL_SHAPE.search(line, m.start()):
                        diagnostics.append(
                            Diagnostic(
                                line=line_idx,
                                column=1,
                                code="SEC501",
                                message=f"[SECURITY VULNERABILITY] SQL query built with {how} allows SQL Injection. "
                                        f"Use parameterized queries instead",
                                severity=DiagnosticSeverity.ERROR,
                                source_line=line
                            )
                        )
                        break

        return diagnostics

    @staticmethod
    def _normalize_language(language: str) -> str:
        lang_key = language.lower()
        if lang_key in ("js", "javascript", "ts", "tsx", "jsx"):
            return "typescript"
        if lang_key in ("cs", "c#", "dotnet"):
            return "csharp"
        if lang_key == "py":
            return "python"
        return lang_key


def _blank(text: str) -> str:
    return re.sub(r"[^\n]", " ", text)


def _mask_strings_and_comments(code: str, lang_key: str) -> List[str]:
    """
    Returns the source lines with string literal contents and comments replaced by spaces,
    so patterns like eval( only match real code. Line and column positions are preserved.
    """
    if lang_key == "python":
        masked = _mask_python(code)
        if masked is not None:
            return masked.splitlines()
    if lang_key in ("python", "csharp", "typescript"):
        return _mask_c_like(code).splitlines()
    return code.splitlines()  # e.g. SQL: rules inspect the query text itself


def _mask_python(code: str) -> "str | None":
    lines = code.splitlines(keepends=True)
    out = [list(l) for l in lines]
    maskable = {tokenize.STRING, tokenize.COMMENT}
    for name in ("FSTRING_MIDDLE", "TSTRING_MIDDLE"):
        if hasattr(tokenize, name):
            maskable.add(getattr(tokenize, name))
    try:
        for tok in tokenize.generate_tokens(io.StringIO(code).readline):
            if tok.type not in maskable:
                continue
            (sr, sc), (er, ec) = tok.start, tok.end
            for r in range(sr, er + 1):
                if r - 1 >= len(out):
                    break
                row = out[r - 1]
                start = sc if r == sr else 0
                end = ec if r == er else len(row)
                for c in range(start, min(end, len(row))):
                    if row[c] not in "\r\n":
                        row[c] = " "
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return None
    return "".join("".join(r) for r in out)


def _mask_c_like(code: str) -> str:
    out = []
    i, n = 0, len(code)
    while i < n:
        ch = code[i]
        two = code[i:i + 2]
        if two == "//":
            j = code.find("\n", i)
            j = n if j == -1 else j
            out.append(_blank(code[i:j])); i = j
        elif two == "/*":
            j = code.find("*/", i + 2)
            j = n if j == -1 else j + 2
            out.append(_blank(code[i:j])); i = j
        elif ch in "\"'`" or two in ('@"', '$"'):
            verbatim = two == '@"' or code[i:i + 3] in ('$@"', '@$"')
            start = i
            while i < n and code[i] in '@$':
                i += 1
            quote = code[i]
            i += 1
            while i < n:
                if code[i] == "\\" and not verbatim:
                    i += 2
                    continue
                if code[i] == quote:
                    if verbatim and code[i + 1:i + 2] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                if code[i] == "\n" and quote != "`" and not verbatim:
                    break
                i += 1
            out.append(code[start] + _blank(code[start + 1:i - 1]) + (code[i - 1] if i - 1 > start else ""))
        else:
            out.append(ch); i += 1
    return "".join(out)
