"""
Astrix AI - Layer 2 C# Compiler Engine

CSharpCompilerEngine compiles C# with the real Roslyn compiler through the Astrix Roslyn
host (see roslyn_client.py). Diagnostics are genuine compiler diagnostics: syntax, binding,
type checking, overload resolution and nullable analysis against the .NET reference assemblies.

When the host is unavailable (no dotnet, or `astrix roslyn build` not run yet) it falls back to
PatternCSharpEngine, the older regex-based heuristic checker, and says so in an INFO diagnostic.

ASTRIX_CSHARP_ENGINE selects the behaviour:
  auto     Roslyn when available, otherwise pattern fallback (default)
  roslyn   Roslyn required; an ERROR diagnostic is reported when it is unavailable
  pattern  always use the pattern-based heuristic checker
"""

from astrix.env import env as assay_env
import os
import re
import time
from typing import Any, Dict, List, Optional, Set, Tuple
from astrix.compiler.base import (
    BaseCompilerEngine,
    CompilationResult,
    Diagnostic,
    DiagnosticSeverity
)

# Standard C# namespaces required for common framework types
CSHARP_KNOWN_TYPES_MAP: Dict[str, str] = {
    "Console": "System",
    "Math": "System",
    "Environment": "System",
    "DateTime": "System",
    "Guid": "System",
    "Exception": "System",
    "ArgumentException": "System",
    "InvalidOperationException": "System",
    "JsonSerializer": "System.Text.Json",
    "JsonDocument": "System.Text.Json",
    "JsonProperty": "System.Text.Json",
    "List": "System.Collections.Generic",
    "Dictionary": "System.Collections.Generic",
    "HashSet": "System.Collections.Generic",
    "IEnumerable": "System.Collections.Generic",
    "KeyValuePair": "System.Collections.Generic",
    "File": "System.IO",
    "Directory": "System.IO",
    "Path": "System.IO",
    "StreamReader": "System.IO",
    "StreamWriter": "System.IO",
    "Task": "System.Threading.Tasks",
    "HttpClient": "System.Net.Http",
    "Enumerable": "System.Linq",
}

CSHARP_KEYWORDS: Set[str] = {
    "abstract", "as", "base", "bool", "break", "byte", "case", "catch", "char", "checked",
    "class", "const", "continue", "decimal", "default", "delegate", "do", "double", "else",
    "enum", "event", "explicit", "extern", "false", "finally", "fixed", "float", "for",
    "foreach", "goto", "if", "implicit", "in", "int", "interface", "internal", "is",
    "lock", "long", "namespace", "new", "null", "object", "operator", "out", "override",
    "params", "private", "protected", "public", "readonly", "ref", "return", "sbyte",
    "sealed", "short", "sizeof", "stackalloc", "static", "string", "struct", "switch",
    "this", "throw", "true", "try", "typeof", "uint", "ulong", "unchecked", "unsafe",
    "ushort", "using", "virtual", "void", "volatile", "while", "var", "async", "await"
}


class PatternCSharpEngine(BaseCompilerEngine):
    """
    Heuristic, regex-based C# checker (brackets, common missing usings, semicolons, undeclared
    names). Not a compiler: expect false positives and missed errors. Used only as a fallback.
    """

    def __init__(self):
        super().__init__("csharp")

    def compile_and_analyze(self, code: str) -> CompilationResult:
        start_time = time.perf_counter()
        lines = code.splitlines()
        diagnostics: List[Diagnostic] = []
        ast_node_count = 0

        # Step 1: Lexical & Syntax Bracket Balance Verification
        brace_stack: List[Tuple[str, int, int]] = []
        for line_idx, line in enumerate(lines, start=1):
            clean_line = re.sub(r'//.*$', '', line)  # Strip inline comments
            clean_line = re.sub(r'".*?"', '""', clean_line)  # Strip string literals
            
            for col_idx, char in enumerate(clean_line, start=1):
                if char in "{([":
                    brace_stack.append((char, line_idx, col_idx))
                    ast_node_count += 1
                elif char in "})]":
                    if not brace_stack:
                        diagnostics.append(
                            Diagnostic(
                                line=line_idx,
                                column=col_idx,
                                code="CS1003",
                                message=f"Syntax error, unexpected closing bracket '{char}'.",
                                severity=DiagnosticSeverity.ERROR,
                                source_line=line
                            )
                        )
                    else:
                        top, top_line, top_col = brace_stack.pop()
                        match_map = {"}": "{", ")": "(", "]": "["}
                        if top != match_map[char]:
                            diagnostics.append(
                                Diagnostic(
                                    line=line_idx,
                                    column=col_idx,
                                    code="CS1003",
                                    message=f"Syntax error, mismatched bracket '{char}'. Expected closing for '{top}' from line {top_line}.",
                                    severity=DiagnosticSeverity.ERROR,
                                    source_line=line
                                )
                            )

        for unclosed_char, unclosed_line, unclosed_col in brace_stack:
            diagnostics.append(
                Diagnostic(
                    line=unclosed_line,
                    column=unclosed_col,
                    code="CS1513",
                    message=f"Syntax error, missing closing bracket for '{unclosed_char}'.",
                    severity=DiagnosticSeverity.ERROR,
                    source_line=lines[unclosed_line - 1] if unclosed_line <= len(lines) else ""
                )
            )

        # Step 2: Extract using directives and namespace declarations
        imported_namespaces: Set[str] = set()
        declared_symbols: Set[str] = set(CSHARP_KEYWORDS)

        # Extract using statements
        for line_idx, line in enumerate(lines, start=1):
            line_str = line.strip()
            using_match = re.match(r"^using\s+([A-Za-z0-9_.]+)\s*;", line_str)
            if using_match:
                imported_namespaces.add(using_match.group(1))
                ast_node_count += 1

        # Extract declared variables (var x =, int y =, string z =, parameters, method names, class names)
        for line_idx, line in enumerate(lines, start=1):
            clean_line = re.sub(r'//.*$', '', line)
            
            # Find class/interface/enum names
            decl_matches = re.findall(r'\b(?:class|struct|interface|enum|namespace)\s+([A-Za-z_][A-Za-z0-9_]*)', clean_line)
            for d in decl_matches:
                declared_symbols.add(d)

            # Find method declarations: e.g. public string ProcessOrder(...)
            method_matches = re.findall(r'\b[A-Za-z0-9_<>]+\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(', clean_line)
            for m in method_matches:
                declared_symbols.add(m)

            # Find variable declarations: var x = ..., int count = ..., string msg = ...
            var_matches = re.findall(r'\b(?:var|[A-Za-z0-9_<>]+)\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:=|,|;|\))', clean_line)
            for v in var_matches:
                if v not in CSHARP_KEYWORDS:
                    declared_symbols.add(v)

        # Step 3: CS0246 Missing Using Directive / Unknown Type Check
        for line_idx, line in enumerate(lines, start=1):
            clean_line = re.sub(r'//.*$', '', line)
            clean_line = re.sub(r'".*?"', '""', clean_line)
            
            # Search for known C# types in source
            tokens = set(re.findall(r'\b[A-Z][A-Za-z0-9_]*\b', clean_line))
            for token in tokens:
                if token in CSHARP_KNOWN_TYPES_MAP:
                    required_ns = CSHARP_KNOWN_TYPES_MAP[token]
                    if required_ns not in imported_namespaces and required_ns != "System":
                        diagnostics.append(
                            Diagnostic(
                                line=line_idx,
                                column=clean_line.find(token) + 1,
                                code="CS0246",
                                message=f"The type or namespace name '{token}' could not be found (are you missing a 'using {required_ns};' directive?)",
                                severity=DiagnosticSeverity.ERROR,
                                source_line=line
                            )
                        )

        # Step 4: CS0103 Undefined Symbol / Identifier Context Check
        for line_idx, line in enumerate(lines, start=1):
            clean_line = re.sub(r'//.*$', '', line)
            clean_line = re.sub(r'".*?"', '""', clean_line)
            
            # Skip using, namespace, class header lines
            if clean_line.strip().startswith(("using ", "namespace ", "class ", "//", "/*")):
                continue

            # Look for identifier references inside method/function bodies
            # (e.g. Console.WriteLine(logMessage); when logMessage is not declared)
            id_matches = re.finditer(r'\b([a-z_][A-Za-z0-9_]*)\b', clean_line)
            for m in id_matches:
                ident = m.group(1)
                # Check if it's preceded by dot (property access like data.Status) or declared
                start_pos = m.start()
                preceding = clean_line[:start_pos].rstrip()
                if preceding.endswith('.'):
                    continue  # Property access, skip
                
                if ident not in declared_symbols and ident not in CSHARP_KEYWORDS:
                    diagnostics.append(
                        Diagnostic(
                            line=line_idx,
                            column=start_pos + 1,
                            code="CS0103",
                            message=f"The name '{ident}' does not exist in the current context.",
                            severity=DiagnosticSeverity.ERROR,
                            source_line=line
                        )
                    )

        # Step 5: CS1002 Missing Semicolon Check
        for line_idx, line in enumerate(lines, start=1):
            clean_line = re.sub(r'//.*$', '', line).strip()
            if not clean_line or clean_line.endswith(("{", "}", ":", ",", ";")):
                continue
            if clean_line.startswith(("using ", "namespace ", "class ", "struct ", "interface ", "enum ", "public ", "private ", "protected ", "internal ")):
                continue
            if re.search(r'(?:=|\breturn\b|\bthrow\b|\bConsole\.|\bint\b|\bstring\b|\bvar\b)', clean_line):
                diagnostics.append(
                    Diagnostic(
                        line=line_idx,
                        column=len(line) + 1,
                        code="CS1002",
                        message="; expected",
                        severity=DiagnosticSeverity.ERROR,
                        source_line=line
                    )
                )

        elapsed_ms = (time.perf_counter() - start_time) * 1000
        has_errors = any(d.severity == DiagnosticSeverity.ERROR for d in diagnostics)

        return CompilationResult(
            is_success=not has_errors,
            diagnostics=diagnostics,
            language="csharp",
            ast_node_count=max(ast_node_count, len(lines) * 2),
            execution_time_ms=elapsed_ms
        )


_SEVERITY_MAP = {
    "Error": DiagnosticSeverity.ERROR,
    "Warning": DiagnosticSeverity.WARNING,
    "Info": DiagnosticSeverity.INFO,
}


class RoslynCSharpEngine(BaseCompilerEngine):
    """Real C# compilation via the Astrix Roslyn host. Raises RoslynUnavailableError if it cannot run."""

    def __init__(self, options: Optional[Dict[str, Any]] = None):
        super().__init__("csharp")
        self.options = options

    def compile_and_analyze(self, code: str) -> CompilationResult:
        return self.analyze_file(code, None)

    def analyze_file(self, code: str, file_path: Optional[str] = None) -> CompilationResult:
        from astrix.compiler.roslyn_client import RoslynHost, RoslynUnavailableError, default_options
        from astrix.compiler.csharp_project import context_for_file

        start_time = time.perf_counter()
        options = self.options if self.options is not None else default_options()
        project = None if self.options is not None else context_for_file(file_path)
        if project is not None:
            project_options = project.host_options(file_path)
            project_options["references"] = list(project_options["references"]) + list(options.get("references", []))
            options = project_options
        response = RoslynHost.shared().analyze(code, options)
        if not response.get("ok"):
            raise RoslynUnavailableError(f"Roslyn host error: {response.get('error', 'unknown')}")

        lines = code.splitlines()
        diagnostics: List[Diagnostic] = []
        for item in response.get("diagnostics", []):
            line = int(item.get("line", 0))
            diagnostics.append(
                Diagnostic(
                    line=line,
                    column=int(item.get("column", 0)),
                    code=str(item.get("id", "CS????")),
                    message=str(item.get("message", "")),
                    severity=_SEVERITY_MAP.get(item.get("severity"), DiagnosticSeverity.INFO),
                    source_line=lines[line - 1] if 0 < line <= len(lines) else None,
                )
            )
        if response.get("truncated"):
            diagnostics.append(
                Diagnostic(line=0, column=0, code="ASTRIX_ROSLYN_TRUNCATED",
                           message=f"Only the first {len(response.get('diagnostics', []))} diagnostics are shown "
                                   f"({response.get('errorCount', 0)} errors in total).",
                           severity=DiagnosticSeverity.INFO)
            )
        for note in (project.notes if project is not None else []):
            diagnostics.append(
                Diagnostic(line=0, column=0, code="ASSAY_PROJECT_CONTEXT", message=note,
                           severity=DiagnosticSeverity.WARNING)
            )
        for missing in response.get("missingReferences", []):
            diagnostics.append(
                Diagnostic(line=0, column=0, code="ASTRIX_REFERENCE_NOT_FOUND",
                           message=f"Reference assembly not found and ignored: {missing}",
                           severity=DiagnosticSeverity.WARNING)
            )

        return CompilationResult(
            is_success=int(response.get("errorCount", 0)) == 0,
            diagnostics=diagnostics,
            language="csharp",
            ast_node_count=int(response.get("syntaxNodeCount", 0)),
            execution_time_ms=(time.perf_counter() - start_time) * 1000,
        )


class CSharpCompilerEngine(BaseCompilerEngine):
    """
    C# engine used by the rest of Astrix. Roslyn first; pattern fallback per ASTRIX_CSHARP_ENGINE.
    `last_backend` tells which one produced the most recent result ("roslyn" or "pattern").
    """

    def __init__(self, mode: Optional[str] = None):
        super().__init__("csharp")
        self.mode = (mode or assay_env("CSHARP_ENGINE", "auto")).strip().lower()
        self.last_backend: Optional[str] = None

    def compile_and_analyze(self, code: str) -> CompilationResult:
        return self.analyze_file(code, None)

    def analyze_file(self, code: str, file_path: Optional[str] = None) -> CompilationResult:
        from astrix.compiler.roslyn_client import RoslynUnavailableError

        if self.mode == "pattern":
            self.last_backend = "pattern"
            return PatternCSharpEngine().compile_and_analyze(code)

        try:
            result = RoslynCSharpEngine().analyze_file(code, file_path)
            self.last_backend = "roslyn"
            return result
        except RoslynUnavailableError as exc:
            reason = str(exc)

        if self.mode == "roslyn":
            self.last_backend = None
            return CompilationResult(
                is_success=False,
                diagnostics=[Diagnostic(line=0, column=0, code="ASTRIX_ROSLYN_UNAVAILABLE",
                                        message=f"Roslyn C# compiler unavailable: {reason}",
                                        severity=DiagnosticSeverity.ERROR)],
                language="csharp",
            )

        self.last_backend = "pattern"
        result = PatternCSharpEngine().compile_and_analyze(code)
        result.diagnostics.insert(
            0,
            Diagnostic(line=0, column=0, code="ASTRIX_ROSLYN_FALLBACK",
                       message=f"Roslyn unavailable: {reason.rstrip('.')}. Using heuristic pattern checks; "
                               f"results are approximate. Run 'astrix roslyn build' to enable the real compiler.",
                       severity=DiagnosticSeverity.INFO),
        )
        return result
