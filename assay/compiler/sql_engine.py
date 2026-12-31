"""
Softably Assay - SQL engine

Built-in checks (any dialect), run per statement on the SQL with comments and string literals
blanked out, so a '(' or 'JOIN' inside a string never counts:
  SQL001  unbalanced parentheses
  SQL002  JOIN without ON or USING (CROSS and NATURAL joins excepted)
  SQL004  UPDATE or DELETE without WHERE
  SQL005  comma right before FROM or WHERE

Live check against a real SQL Server (T-SQL only, opt-in): set ASSAY_SQL_CONNECTION to an ODBC
connection string and install pyodbc. Each batch is compiled with SET NOEXEC ON (syntax, and
columns of tables that exist), and each SELECT is described with sys.sp_describe_first_result_set
(missing tables and columns); nothing is executed. Without the setting no connection is made.
  SQL006  error reported by SQL Server
"""

import re
import time
from typing import List, Optional, Tuple

from assay.compiler.base import BaseCompilerEngine, CompilationResult, Diagnostic, DiagnosticSeverity
from assay.env import env as assay_env


def blank_comments_and_strings(sql: str) -> str:
    """Same length and line breaks as `sql`; comments and string/quoted-identifier contents become spaces."""
    out = list(sql)
    i, n = 0, len(sql)
    while i < n:
        two = sql[i:i + 2]
        if two == "--":
            while i < n and sql[i] != "\n":
                out[i] = " "
                i += 1
        elif two == "/*":
            end = sql.find("*/", i + 2)
            end = n if end < 0 else end + 2
            for j in range(i, end):
                if sql[j] != "\n":
                    out[j] = " "
            i = end
        elif sql[i] in "'\"[`":
            close = {"'": "'", '"': '"', "[": "]", "`": "`"}[sql[i]]
            j = i + 1
            while j < n:
                if sql[j] == close:
                    if close in "'\"" and j + 1 < n and sql[j + 1] == close:  # '' escape
                        j += 2
                        continue
                    break
                j += 1
            for k in range(i + 1, min(j, n)):
                if sql[k] != "\n":
                    out[k] = " "
            i = j + 1
        else:
            i += 1
    return "".join(out)


def _statements(clean: str) -> List[Tuple[int, str]]:
    """(start offset, text) of each statement, split on ';' and on T-SQL GO lines."""
    parts: List[Tuple[int, str]] = []
    start = 0
    for m in re.finditer(r";|^[ \t]*GO[ \t]*$", clean, flags=re.MULTILINE | re.IGNORECASE):
        parts.append((start, clean[start:m.start()]))
        start = m.end()
    parts.append((start, clean[start:]))
    return [(s, t) for s, t in parts if t.strip()]


class SQLCompilerEngine(BaseCompilerEngine):
    def __init__(self):
        super().__init__("sql")
        self.last_backend: Optional[str] = None

    def compile_and_analyze(self, code: str) -> CompilationResult:
        start_time = time.perf_counter()
        lines = code.splitlines()
        clean = blank_comments_and_strings(code)
        diagnostics: List[Diagnostic] = []

        def at(offset: int, code_id: str, message: str, severity=DiagnosticSeverity.ERROR) -> None:
            line = clean.count("\n", 0, offset) + 1
            column = offset - (clean.rfind("\n", 0, offset) + 1) + 1
            diagnostics.append(Diagnostic(line=line, column=column, code=code_id, message=message, severity=severity,
                                          source_line=lines[line - 1] if 0 < line <= len(lines) else ""))

        # SQL001: parentheses
        stack: List[int] = []
        for i, ch in enumerate(clean):
            if ch == "(":
                stack.append(i)
            elif ch == ")":
                if stack:
                    stack.pop()
                else:
                    at(i, "SQL001", "Unexpected closing parenthesis ')'.")
        for i in stack:
            at(i, "SQL001", "Missing closing parenthesis for '('.")

        for offset, stmt in _statements(clean):
            upper = stmt.upper()

            # SQL002: JOIN needs ON/USING before the next JOIN or clause
            for m in re.finditer(r"\b(CROSS\s+|NATURAL\s+(?:\w+\s+)?)?JOIN\s+([A-Za-z_][\w.]*)", upper):
                if m.group(1):
                    continue
                rest = upper[m.end():]
                stop = re.search(r"\bJOIN\b|\bWHERE\b|\bGROUP\s+BY\b|\bORDER\s+BY\b|\bHAVING\b|\bLIMIT\b|\bUNION\b", rest)
                segment = rest[:stop.start()] if stop else rest
                if not re.search(r"\bON\b|\bUSING\b", segment):
                    at(offset + m.start(), "SQL002", f"JOIN {m.group(2).lower()} has no ON or USING condition.")

            # SQL004: UPDATE/DELETE without WHERE (a WITH ... CTE prefix is allowed)
            m = re.match(r"\s*(?:WITH\b.*?\)\s*)?(UPDATE|DELETE)\b", upper, flags=re.DOTALL)
            if m and not re.search(r"\bWHERE\b", upper[m.end():]):
                at(offset + m.start(1), "SQL004", f"{m.group(1)} without WHERE changes every row of the table.")

            # SQL005: dangling comma
            for c in re.finditer(r",\s*\b(FROM|WHERE)\b", upper):
                at(offset + c.start(), "SQL005", f"Comma right before {c.group(1)}.")

        self.last_backend = "sql"
        connection = assay_env("SQL_CONNECTION")
        if connection and not any(d.severity == DiagnosticSeverity.ERROR for d in diagnostics):
            live = _live_check(code, connection)
            if live is None:
                diagnostics.append(Diagnostic(line=0, column=0, code="SQL_LIVE_UNAVAILABLE", severity=DiagnosticSeverity.INFO,
                                              message="ASSAY_SQL_CONNECTION is set but SQL Server could not be reached "
                                                      "(or pyodbc is not installed); only the built-in SQL checks ran."))
            else:
                self.last_backend = "sqlserver"
                for message in live:
                    diagnostics.append(Diagnostic(line=1, column=1, code="SQL006", message=f"SQL Server: {message}",
                                                  severity=DiagnosticSeverity.ERROR, source_line=lines[0] if lines else ""))

        return CompilationResult(
            is_success=not any(d.severity == DiagnosticSeverity.ERROR for d in diagnostics),
            diagnostics=diagnostics,
            language="sql",
            ast_node_count=len(lines) * 2,
            execution_time_ms=(time.perf_counter() - start_time) * 1000,
        )


def _clean_error(exc: Exception) -> str:
    text = str(exc.args[1] if len(getattr(exc, "args", ())) > 1 else exc)
    parts = re.findall(r"\[SQL Server\]([^\[]+?)(?:\s*\(\d+\)|$)", text)
    return parts[0].strip() if parts else text.strip()  # the first message is the cause


# Connection strings that failed in this process: not retried for every file (each try waits).
_unreachable: set = set()


def _live_check(code: str, connection: str) -> Optional[List[str]]:
    """Error messages from SQL Server, or None when it cannot be reached."""
    if connection in _unreachable:
        return None
    try:
        import pyodbc  # optional: pip install softably-assay[database]
    except ImportError:
        _unreachable.add(connection)
        return None
    try:
        conn = pyodbc.connect(connection, timeout=5, autocommit=True)
    except Exception:
        _unreachable.add(connection)
        return None
    errors: List[str] = []
    try:
        cursor = conn.cursor()
        batches = [b for b in re.split(r"^[ \t]*GO[ \t]*$", code, flags=re.MULTILINE | re.IGNORECASE) if b.strip()]
        for batch_sql in batches:
            try:
                cursor.execute("SET NOEXEC ON")
                cursor.execute(batch_sql)
            except Exception as exc:
                errors.append(_clean_error(exc))
            finally:
                try:
                    cursor.execute("SET NOEXEC OFF")
                except Exception:
                    pass
        clean = blank_comments_and_strings(code)
        for offset, stmt in _statements(clean):
            if not re.match(r"\s*(SELECT|WITH)\b", stmt, flags=re.IGNORECASE):
                continue
            original = code[offset:offset + len(stmt)]
            try:
                cursor.execute("EXEC sys.sp_describe_first_result_set ?", original)
                cursor.fetchall()
            except Exception as exc:
                message = _clean_error(exc)
                if message not in errors:
                    errors.append(message)
    finally:
        conn.close()
    return errors
