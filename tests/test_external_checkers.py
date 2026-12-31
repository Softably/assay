"""
Real tools behind the Python, TypeScript, Rust and Go engines, and the SQL engine's statement checks.

Parser and decision tests always run. Tests that start mypy, pyright, tsc, rustc, cargo or go run
only when that tool is installed (on PATH), so CI without them still passes.
"""

import json
import os
import tempfile
import unittest
from unittest import mock

from assay.compiler import external_checkers as ec
from assay.compiler.base import DiagnosticSeverity
from assay.compiler.factory import CompilerEngineFactory
from assay.compiler.sql_engine import SQLCompilerEngine

ALL_ON = {"ASSAY_PYTHON_TYPECHECK": "auto", "ASSAY_TS_TYPECHECK": "auto", "ASSAY_RUST_CHECK": "auto", "ASSAY_GO_CHECK": "auto"}


def codes(result, severity=None):
    return [d.code for d in result.diagnostics if severity is None or d.severity == severity]


def write(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return path


class ParserTests(unittest.TestCase):
    def test_mypy_lines(self):
        out = ('pkg/a.py:2:12: error: Incompatible return value type (got "int", expected "str")  [return-value]\n'
               'pkg/a.py:3:1: error: Name "y" is not defined  [name-defined]\n'
               'pkg/a.py:4:1: note: See https://mypy.readthedocs.io\n')
        found = ec._parse_mypy(out, "/proj")
        (raw,) = found.values()
        self.assertEqual(raw, [(2, 12, "mypy:return-value", 'Incompatible return value type (got "int", expected "str")',
                                DiagnosticSeverity.ERROR)])  # name-defined is Assay's own check; notes dropped

    def test_tsc_lines_and_snippet_environment_codes(self):
        out = ("src/a.ts(1,5): error TS2322: Type 'string' is not assignable to type 'number'.\n"
               "src/a.ts(2,15): error TS2307: Cannot find module 'nope'.\n")
        project = list(ec._parse_tsc(out, "/p", snippet=False).values())[0]
        snippet = list(ec._parse_tsc(out, "/p", snippet=True).values())[0]
        self.assertEqual([r[4] for r in project], [DiagnosticSeverity.ERROR, DiagnosticSeverity.ERROR])
        self.assertEqual([r[4] for r in snippet], [DiagnosticSeverity.ERROR, DiagnosticSeverity.WARNING])

    def test_rust_json(self):
        msg = {"reason": "compiler-message", "message": {
            "level": "error", "message": "mismatched types", "code": {"code": "E0308"},
            "spans": [{"is_primary": True, "file_name": "src/main.rs", "line_start": 2, "column_start": 29}]}}
        summary = {"level": "error", "message": "aborting due to 1 previous error", "code": None, "spans": []}
        found = ec._parse_rust(json.dumps(msg) + "\n" + json.dumps(summary), "/crate", snippet=False)
        self.assertEqual(list(found.values()), [[(2, 29, "E0308", "mismatched types", DiagnosticSeverity.ERROR)]])

    def test_go_lines(self):
        build = "# demo\n.\\main.go:6:17: cannot use util.Two() (value of type int) as string value\n"
        vet = "vet.exe: main.go:3:2: fmt.Printf format %d has arg \"s\" of wrong type string\n"
        self.assertEqual(list(ec._parse_go(build, "/m", False, "go_build").values())[0][0][2:],
                         ("go_build", "cannot use util.Two() (value of type int) as string value", DiagnosticSeverity.ERROR))
        self.assertEqual(list(ec._parse_go(vet, "/m", False, "go_vet").values())[0][0][4], DiagnosticSeverity.WARNING)


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_python_config_detection(self):
        plain = write(self.root, "plain/pkg/a.py", "x = 1\n")
        write(self.root, "plain/pyproject.toml", "[project]\nname = 'x'\n")
        typed = write(self.root, "typed/a.py", "x = 1\n")
        write(self.root, "typed/pyproject.toml", "[tool.mypy]\nstrict = true\n")
        pyr = write(self.root, "pyr/a.py", "x = 1\n")
        write(self.root, "pyr/pyrightconfig.json", "{}")
        self.assertEqual(ec._python_config(plain)[0], None)
        self.assertEqual(ec._python_config(typed)[0], "mypy")
        self.assertEqual(ec._python_config(pyr)[0], "pyright")

    def test_projects_without_a_type_checker_are_left_alone(self):
        path = write(self.root, "plain/a.py", "x: int = 'a'\n")
        write(self.root, "plain/pyproject.toml", "[project]\nname = 'x'\n")
        with mock.patch.dict(os.environ, ALL_ON), mock.patch.object(ec, "_mypy", side_effect=AssertionError("ran")):
            self.assertIsNone(ec.python_check("x: int = 'a'\n", path))

    def test_off_switches(self):
        with mock.patch.dict(os.environ, {k: "off" for k in ALL_ON}):
            self.assertIsNone(ec.python_check("x = 1\n", None))
            self.assertIsNone(ec.typescript_check("let a = 1;\n", None))
            self.assertIsNone(ec.rust_check("fn main() {}\n", None))
            self.assertIsNone(ec.go_check("package main\n", None))

    def test_missing_tool_keeps_builtin_engine(self):
        with mock.patch.dict(os.environ, ALL_ON), mock.patch.object(ec, "find_tool", return_value=None):
            engine = CompilerEngineFactory.get_engine("ts")
            result = engine.compile_and_analyze("const a = [1, 2;\n")
            self.assertEqual(engine.last_backend, "brackets")
            self.assertIn("TS1005", codes(result))


class SqlStatementTests(unittest.TestCase):
    def check(self, sql):
        return SQLCompilerEngine().compile_and_analyze(sql)

    def test_strings_and_comments_do_not_count(self):
        self.assertEqual(codes(self.check("SELECT name FROM users WHERE note = '(x' -- (\n;")), [])

    def test_delete_without_where_is_found_per_statement(self):
        result = self.check("UPDATE t SET x = 1 WHERE id = 1;\nDELETE FROM logs;")
        self.assertEqual(codes(result), ["SQL004"])
        self.assertEqual(result.diagnostics[0].line, 2)

    def test_join_using_and_on_next_line(self):
        self.assertEqual(codes(self.check("SELECT * FROM a JOIN b USING (id);")), [])
        self.assertEqual(codes(self.check("SELECT a.id FROM a JOIN b\n  ON a.id = b.id;")), [])
        self.assertEqual(codes(self.check("SELECT * FROM a CROSS JOIN b;")), [])

    def test_dangling_comma(self):
        self.assertEqual(codes(self.check("SELECT a, b, FROM t;")), ["SQL005"])

    def test_no_connection_without_setting(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ASSAY_SQL_CONNECTION", None)
            with mock.patch("assay.compiler.sql_engine._live_check", side_effect=AssertionError("connected")):
                self.assertTrue(self.check("SELECT 1;").is_success)


@unittest.skipUnless(ec.find_tool("mypy"), "mypy not installed")
class MypyTests(unittest.TestCase):
    def test_snippet_and_project_with_unsaved_buffer(self):
        with mock.patch.dict(os.environ, ALL_ON):
            engine = CompilerEngineFactory.get_engine("py")
            result = engine.compile_and_analyze("def f(x: int) -> str:\n    return x\n")
            self.assertEqual(engine.last_backend, "mypy")
            self.assertIn("mypy:return-value", codes(result))
            with tempfile.TemporaryDirectory() as root:
                write(root, "pyproject.toml", "[tool.mypy]\n")
                write(root, "pkg/__init__.py", "")
                write(root, "pkg/util.py", "def two() -> int:\n    return 2\n")
                main = write(root, "pkg/main.py", "from pkg.util import two\n")
                result = engine.analyze_file("from pkg.util import two\nname: str = two()\n", main)  # unsaved
                self.assertEqual(codes(result), ["mypy:assignment"])


@unittest.skipUnless(ec.find_tool("tsc"), "tsc not installed")
class TscTests(unittest.TestCase):
    def test_snippet_and_project(self):
        with mock.patch.dict(os.environ, ALL_ON):
            engine = CompilerEngineFactory.get_engine("ts")
            result = engine.compile_and_analyze('let n: number = "s";\nimport x from "nope";\n')
            self.assertEqual(codes(result, DiagnosticSeverity.ERROR), ["TS2322"])
            self.assertEqual(codes(result, DiagnosticSeverity.WARNING), ["TS2307"])
            with tempfile.TemporaryDirectory() as root:
                write(root, "tsconfig.json", '{"compilerOptions":{"strict":true,"noEmit":true},"include":["src"]}')
                write(root, "src/lib.ts", "export function add(a: number, b: number) { return a + b; }\n")
                code = 'import { add } from "./lib";\nconst s: string = add(1, 2);\n'
                main = write(root, "src/main.ts", code)
                self.assertEqual(codes(engine.analyze_file(code, main)), ["TS2322"])
                # Unsaved: compiled on its own (./lib cannot be resolved there), with a note.
                unsaved = engine.analyze_file(code + 'const n: number = "x";\n', main)
                self.assertEqual(codes(unsaved, DiagnosticSeverity.ERROR), ["TS2322"])
                self.assertEqual(unsaved.diagnostics[[d.code for d in unsaved.diagnostics].index("TS2322")].line, 3)
                self.assertIn("ASSAY_TS_ON_SAVE", codes(unsaved, DiagnosticSeverity.INFO))


@unittest.skipUnless(ec.find_tool("rustc"), "rustc not installed")
class RustTests(unittest.TestCase):
    def test_snippet(self):
        with mock.patch.dict(os.environ, ALL_ON):
            engine = CompilerEngineFactory.get_engine("rs")
            result = engine.compile_and_analyze("use serde::Serialize;\nfn main() { let c = '{'; let x: i32 = \"s\"; }\n")
            self.assertEqual(engine.last_backend, "rustc")
            self.assertEqual(codes(result, DiagnosticSeverity.ERROR), ["E0308"])
            self.assertIn("E0432", codes(result, DiagnosticSeverity.WARNING))


@unittest.skipUnless(ec.find_tool("go"), "go not installed")
class GoTests(unittest.TestCase):
    def test_snippet(self):
        with mock.patch.dict(os.environ, ALL_ON):
            engine = CompilerEngineFactory.get_engine("go")
            result = engine.compile_and_analyze('package main\n\nfunc main() {\n\tvar x int = "s"\n\t_ = x\n}\n')
            self.assertEqual(engine.last_backend, "go")
            self.assertEqual(codes(result, DiagnosticSeverity.ERROR), ["go_build"])


if __name__ == "__main__":
    unittest.main()
