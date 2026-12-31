"""
Softably Assay - Layer 2 Python AST Compiler Engine

Analyzes Python source code in-memory using standard `ast` parsing and a custom
symbol-table pass (stdlib `symtable`) for scope resolution and undefined identifier detection.
"""

import ast
import builtins
import symtable
import time
from typing import Dict, FrozenSet, List, Optional, Set
from assay.compiler.external_checkers import python_check
from assay.compiler.base import (
    BaseCompilerEngine,
    CompilationResult,
    Diagnostic,
    DiagnosticSeverity
)

# Names kept explicitly so results do not depend on the interpreter running the
# checker (e.g. newer builtins checked under an older Python).
_EXTRA_PYTHON_NAMES: Set[str] = {
    "abs", "aiter", "all", "anext", "any", "ascii", "bin", "bool", "breakpoint",
    "bytearray", "bytes", "callable", "chr", "classmethod", "compile", "complex",
    "delattr", "dict", "dir", "divmod", "enumerate", "eval", "exec", "filter",
    "float", "format", "frozenset", "getattr", "globals", "hasattr", "hash",
    "help", "hex", "id", "input", "int", "isinstance", "issubclass", "iter",
    "len", "list", "locals", "map", "max", "memoryview", "min", "next", "object",
    "oct", "open", "ord", "pow", "print", "property", "range", "repr", "reversed",
    "round", "set", "setattr", "slice", "sorted", "staticmethod", "str", "sum",
    "super", "tuple", "type", "vars", "zip", "__import__", "__name__", "__file__",
    "__doc__", "True", "False", "None", "Exception", "ValueError", "TypeError",
    "KeyError", "IndexError", "AttributeError", "RuntimeError", "StopIteration",
    "FileNotFoundError", "ZeroDivisionError", "IOError", "ImportError"
}

# Implicit module-level names available in every module.
_MODULE_DUNDERS: Set[str] = {
    "__name__", "__file__", "__doc__", "__package__", "__spec__", "__loader__",
    "__builtins__", "__path__", "__annotations__", "__debug__",
}

# Every name the running interpreter exposes from `builtins` (all exception
# classes such as NotImplementedError, OSError, ExceptionGroup, etc.).
PYTHON_BUILTINS: Set[str] = set(dir(builtins)) | _EXTRA_PYTHON_NAMES | _MODULE_DUNDERS


_SCOPE_TABLE_NAMES = {
    ast.Lambda: "lambda",
    ast.GeneratorExp: "genexpr",
    ast.ListComp: "listcomp",
    ast.SetComp: "setcomp",
    ast.DictComp: "dictcomp",
}


def _resolves_globally(sym: symtable.Symbol) -> bool:
    # Some CPython versions report parameters/locals as both local and global; local wins.
    return sym.is_global() and not sym.is_local() and not sym.is_free()


_DYNAMIC_NAMESPACE_CALLS = {"globals", "vars", "exec"}


def _has_dynamic_namespace(tree: ast.Module) -> bool:
    """Module namespace cannot be known statically (star import, globals() writes, exec, ...)."""
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names):
            return True
        if isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Name) and f.id in _DYNAMIC_NAMESPACE_CALLS:
                if f.id != "vars" or not n.args:
                    return True
            if isinstance(f, ast.Attribute) and f.attr == "_convert_":
                return True  # enum.IntEnum._convert_ injects members into module globals
        if isinstance(n, ast.ClassDef):
            for dec in n.decorator_list:
                name = dec.attr if isinstance(dec, ast.Attribute) else getattr(dec, "id", None)
                if name == "global_enum":
                    return True  # enum.global_enum exports members as module globals
    return False


class PythonScopeVisitor:
    """
    Detects names that are read but can never be resolved: not bound anywhere at module level,
    not imported, not a builtin, and not local/free in the scope that reads them.

    Scope resolution comes from Python's own compiler symbol table (`symtable`), so
    comprehensions, lambdas, keyword-only/positional-only arguments, match/case captures,
    walrus targets, `global`/`nonlocal` and forward references inside functions all resolve
    exactly like CPython does. The AST is only used to report line/column positions.

    Module-level code that reads a name before it is assigned is not reported (like pyflakes).
    A star import, globals()/exec() use or Enum._convert_ makes the module namespace
    unknowable, so undefined-name checks are skipped for that module.
    """

    def __init__(self, source_lines: List[str]):
        self.source_lines = source_lines
        self.diagnostics: List[Diagnostic] = []
        self.ast_node_count = 0
        self.star_import = False
        self._undefined: Set[str] = set()
        self._used_children: Dict[int, Set[int]] = {}

    # -- symbol table pass -------------------------------------------------
    def _collect(self, code: str, tree: ast.Module) -> Optional[symtable.SymbolTable]:
        try:
            module = symtable.symtable(code, "<assay_in_memory_python>", "exec")
        except SyntaxError:
            return None

        bound: Set[str] = set(PYTHON_BUILTINS)
        referenced: Set[str] = set()
        # Walrus targets bind in the enclosing (non-comprehension) scope. Since Python 3.12
        # comprehensions are inlined and symtable does not always mark those as assigned.
        bound.update(
            n.target.id for n in ast.walk(tree)
            if isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name)
        )

        def walk(table: symtable.SymbolTable, is_module: bool) -> None:
            for sym in table.get_symbols():
                name = sym.get_name()
                if is_module:
                    if sym.is_assigned() or sym.is_imported() or sym.is_namespace():
                        bound.add(name)
                    if sym.is_referenced():
                        referenced.add(name)
                elif _resolves_globally(sym):
                    # `global x; x = ...` inside a function binds a module-level name.
                    if sym.is_assigned() or sym.is_imported() or sym.is_namespace():
                        bound.add(name)
                    if sym.is_referenced():
                        referenced.add(name)
            for child in table.get_children():
                walk(child, False)

        walk(module, True)
        self._undefined = referenced - bound
        return module

    # -- AST position pass ---------------------------------------------------
    def _child_table(self, table: symtable.SymbolTable, name: str, lineno: int) -> Optional[symtable.SymbolTable]:
        used = self._used_children.setdefault(id(table), set())
        candidates = [
            (i, c) for i, c in enumerate(table.get_children())
            if i not in used and c.get_name() == name
        ]
        if not candidates:
            return None  # e.g. comprehensions inlined into the parent scope (Python 3.12+)
        i, child = next(((i, c) for i, c in candidates if c.get_lineno() == lineno), candidates[0])
        used.add(i)
        return child

    def _report(self, node: ast.Name) -> None:
        line_idx = node.lineno - 1
        source_line = self.source_lines[line_idx] if 0 <= line_idx < len(self.source_lines) else ""
        self.diagnostics.append(
            Diagnostic(
                line=node.lineno,
                column=node.col_offset + 1,  # 1-based, like Roslyn and SyntaxError.offset
                code="PY_UNDEFINED_SYMBOL",
                message=f"Undefined symbol or variable '{node.id}' referenced without declaration or import.",
                severity=DiagnosticSeverity.ERROR,
                source_line=source_line,
            )
        )

    def _visit_all(self, nodes, table, local: FrozenSet[str] = frozenset()) -> None:
        for n in nodes:
            if n is not None:
                self._visit(n, table, local)

    def _visit_arguments(self, args: ast.arguments, table, local: FrozenSet[str]) -> None:
        # Defaults and annotations are evaluated in the enclosing scope.
        self._visit_all(args.defaults, table, local)
        self._visit_all(args.kw_defaults, table, local)
        every = list(getattr(args, "posonlyargs", [])) + args.args + args.kwonlyargs
        every += [a for a in (args.vararg, args.kwarg) if a is not None]
        self._visit_all([a.annotation for a in every], table, local)

    def _visit(self, node: ast.AST, table: symtable.SymbolTable, local: FrozenSet[str] = frozenset()) -> None:
        """`local` holds comprehension variables of inlined comprehensions (no own symtable)."""
        self.ast_node_count += 1

        if isinstance(node, ast.Name):
            if (isinstance(node.ctx, ast.Load) and node.id in self._undefined
                    and node.id not in local and not self.star_import):
                try:
                    sym = table.lookup(node.id)
                    is_global = table.get_type() == "module" or _resolves_globally(sym)
                except KeyError:
                    is_global = True
                if is_global:
                    self._report(node)
            return

        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self._visit_all(node.decorator_list, table, local)
            self._visit_arguments(node.args, table, local)
            self._visit_all([node.returns], table, local)
            inner = self._child_table(table, node.name, node.lineno)
            self._visit_all(node.body, inner or table, frozenset() if inner else local)
            return

        if isinstance(node, ast.ClassDef):
            self._visit_all(node.decorator_list, table, local)
            self._visit_all(node.bases, table, local)
            self._visit_all([k.value for k in node.keywords], table, local)
            inner = self._child_table(table, node.name, node.lineno)
            self._visit_all(node.body, inner or table, frozenset() if inner else local)
            return

        if isinstance(node, ast.Lambda):
            self._visit_arguments(node.args, table, local)
            inner = self._child_table(table, "lambda", node.lineno)
            self._visit(node.body, inner or table, frozenset() if inner else local)
            return

        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            # The first iterable is evaluated in the enclosing scope.
            self._visit(node.generators[0].iter, table, local)
            inner = self._child_table(table, _SCOPE_TABLE_NAMES[type(node)], node.lineno)
            if inner is None:
                inner_table = table
                inner_local = local | frozenset(
                    n.id for g in node.generators for n in ast.walk(g.target) if isinstance(n, ast.Name)
                )
            else:
                inner_table, inner_local = inner, frozenset()
            for i, gen in enumerate(node.generators):
                self._visit(gen.target, inner_table, inner_local)
                if i > 0:
                    self._visit(gen.iter, inner_table, inner_local)
                self._visit_all(gen.ifs, inner_table, inner_local)
            if isinstance(node, ast.DictComp):
                self._visit_all([node.key, node.value], inner_table, inner_local)
            else:
                self._visit(node.elt, inner_table, inner_local)
            return

        for child in ast.iter_child_nodes(node):
            self._visit(child, table, local)

    def analyze(self, code: str, tree: ast.Module) -> None:
        self.star_import = _has_dynamic_namespace(tree)
        module = self._collect(code, tree)
        if module is None:
            return
        self._visit(tree, module)
        if self.star_import:
            self.diagnostics.append(
                Diagnostic(
                    line=0, column=0, code="PY_DYNAMIC_NAMESPACE",
                    message="Star import or dynamic globals() / exec() at module level: "
                            "undefined-name checks were skipped for this module.",
                    severity=DiagnosticSeverity.INFO,
                )
            )


class PythonCompilerEngine(BaseCompilerEngine):
    """
    Python Compiler Engine using `ast.parse` and AST symbol verification.
    """

    def __init__(self):
        super().__init__("python")
        self.last_backend: Optional[str] = None

    def compile_and_analyze(self, code: str) -> CompilationResult:
        return self.analyze_file(code, None)

    def analyze_file(self, code: str, file_path: Optional[str] = None) -> CompilationResult:
        start_time = time.perf_counter()
        own = self._builtin_check(code)
        external = None if not own.is_success and any(d.code == "PY_SYNTAX_ERROR" for d in own.diagnostics) else python_check(code, file_path)
        if external is None:
            self.last_backend = "python"
            return own
        self.last_backend = external.tool
        diagnostics = list(own.diagnostics) + external.diagnostics
        return CompilationResult(
            is_success=not any(d.severity == DiagnosticSeverity.ERROR for d in diagnostics),
            diagnostics=diagnostics,
            language="python",
            ast_node_count=own.ast_node_count,
            execution_time_ms=(time.perf_counter() - start_time) * 1000,
        )

    def _builtin_check(self, code: str) -> CompilationResult:
        start_time = time.perf_counter()
        source_lines = code.splitlines()
        diagnostics: List[Diagnostic] = []

        # Step 1: Syntax Check via ast.parse
        try:
            tree = ast.parse(code, filename="<assay_in_memory_python>")
        except SyntaxError as se:
            elapsed_ms = (time.perf_counter() - start_time) * 1000
            line = se.lineno or 1
            col = se.offset or 0
            src_line = source_lines[line - 1] if 0 <= line - 1 < len(source_lines) else ""
            diagnostics.append(
                Diagnostic(
                    line=line,
                    column=col,
                    code="PY_SYNTAX_ERROR",
                    message=f"SyntaxError: {se.msg}",
                    severity=DiagnosticSeverity.ERROR,
                    source_line=src_line
                )
            )
            return CompilationResult(
                is_success=False,
                diagnostics=diagnostics,
                language="python",
                ast_node_count=0,
                execution_time_ms=elapsed_ms
            )

        # Step 2: AST Scope and Symbol Analysis
        visitor = PythonScopeVisitor(source_lines)
        visitor.analyze(code, tree)
        diagnostics.extend(visitor.diagnostics)

        elapsed_ms = (time.perf_counter() - start_time) * 1000
        has_errors = any(d.severity == DiagnosticSeverity.ERROR for d in diagnostics)

        return CompilationResult(
            is_success=not has_errors,
            diagnostics=diagnostics,
            language="python",
            ast_node_count=visitor.ast_node_count,
            execution_time_ms=elapsed_ms
        )
