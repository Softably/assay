"""
Astrix AI - Roslyn C# engine tests

The Roslyn tests need the .NET 8+ runtime and a built host (`astrix roslyn build`); they are
skipped otherwise. The fallback tests always run.
"""

import os
import unittest
from unittest import mock

from astrix.compiler import roslyn_client
from astrix.compiler.base import DiagnosticSeverity
from astrix.compiler.csharp_engine import CSharpCompilerEngine, RoslynCSharpEngine
from astrix.compiler.roslyn_client import RoslynHost


def _roslyn_available() -> bool:
    return bool(roslyn_client.find_dotnet() and roslyn_client.locate_host())


ROSLYN = _roslyn_available()


def codes(result, severity=DiagnosticSeverity.ERROR):
    return [d.code for d in result.diagnostics if d.severity == severity]


@unittest.skipUnless(ROSLYN, "Roslyn host not built (run: astrix roslyn build)")
class TestRoslynCSharpEngine(unittest.TestCase):

    def setUp(self):
        self.engine = RoslynCSharpEngine(options={})

    def test_valid_program_compiles(self):
        code = (
            "using System;\n"
            "using System.Text.Json;\n\n"
            "namespace TestApp\n{\n"
            "    public class Program\n    {\n"
            "        public static void Main()\n        {\n"
            "            string message = JsonSerializer.Serialize(new { Text = \"Hello Astrix\" });\n"
            "            Console.WriteLine(message);\n"
            "        }\n"
            "    }\n}\n"
        )
        res = self.engine.compile_and_analyze(code)
        self.assertTrue(res.is_success, res.get_error_log())
        self.assertEqual(codes(res), [])
        self.assertGreater(res.ast_node_count, 10)

    def test_missing_using_is_reported_by_compiler(self):
        code = (
            "namespace TestApp\n{\n"
            "    public class Program\n    {\n"
            "        public string Process() => JsonSerializer.Serialize(new { Id = 1 });\n"
            "    }\n}\n"
        )
        res = self.engine.compile_and_analyze(code)
        self.assertFalse(res.is_success)
        # Roslyn reports a missing type used as an expression as CS0103 (name not in context).
        self.assertIn("CS0103", codes(res))
        self.assertTrue(any("JsonSerializer" in d.message for d in res.diagnostics))
        diag = next(d for d in res.diagnostics if d.code == "CS0103")
        self.assertEqual(diag.line, 5)
        self.assertIn("JsonSerializer", diag.source_line)

    def test_type_error_that_patterns_cannot_see(self):
        code = "public class A { public int Count() { int n = \"three\"; return n; } }\n"
        res = self.engine.compile_and_analyze(code)
        self.assertEqual(codes(res), ["CS0029"])

    def test_wrong_method_and_argument_errors(self):
        code = (
            "using System.Collections.Generic;\n"
            "public class A {\n"
            "    public void Run() {\n"
            "        var items = new List<int>();\n"
            "        items.Push(1);\n"           # CS1061: no Push on List<int>
            "        Helper(\"x\");\n"           # CS1503: string -> int
            "    }\n"
            "    private void Helper(int value) { }\n"
            "}\n"
        )
        res = self.engine.compile_and_analyze(code)
        self.assertEqual(sorted(codes(res)), ["CS1061", "CS1503"])

    def test_syntax_error(self):
        res = self.engine.compile_and_analyze("public class A { void M() { int x = 1 } }\n")
        self.assertIn("CS1002", codes(res))

    def test_top_level_statements(self):
        res = self.engine.compile_and_analyze("System.Console.WriteLine(\"hi\");\n")
        self.assertTrue(res.is_success, res.get_error_log())

    def test_implicit_usings_option(self):
        code = "public class A { public List<int> Items { get; } = new(); }\n"
        self.assertIn("CS0246", codes(self.engine.compile_and_analyze(code)))
        with_usings = RoslynCSharpEngine(options={"implicitUsings": True})
        self.assertTrue(with_usings.compile_and_analyze(code).is_success)

    def test_nullable_warnings_do_not_fail(self):
        code = "public class A { public string Name() { string? s = null; return s; } }\n"
        res = self.engine.compile_and_analyze(code)
        self.assertTrue(res.is_success)
        self.assertIn("CS8603", codes(res, DiagnosticSeverity.WARNING))

    def test_aspnetcore_framework_reference(self):
        code = (
            "using Microsoft.AspNetCore.Mvc;\n"
            "[ApiController]\n"
            "public class OrdersController : ControllerBase {\n"
            "    [HttpGet] public IActionResult Get() => Ok(new[] { 1, 2 });\n"
            "}\n"
        )
        res = self.engine.compile_and_analyze(code)
        if "CS0234" in codes(res) or "CS0246" in codes(res):
            self.skipTest("ASP.NET Core shared framework not installed")
        self.assertTrue(res.is_success, res.get_error_log())

    def test_auto_engine_uses_roslyn(self):
        engine = CSharpCompilerEngine(mode="auto")
        res = engine.compile_and_analyze("public class A { int M() => \"x\"; }\n")
        self.assertEqual(engine.last_backend, "roslyn")
        self.assertIn("CS0029", codes(res))


class TestCSharpEngineFallback(unittest.TestCase):

    def setUp(self):
        RoslynHost.reset_shared()
        self.env = mock.patch.dict(os.environ, {"ASTRIX_ROSLYN_HOST": os.path.join("no", "such", "Astrix.Roslyn.dll")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        RoslynHost.reset_shared()

    def test_auto_falls_back_to_pattern_engine(self):
        engine = CSharpCompilerEngine(mode="auto")
        res = engine.compile_and_analyze("public class A { void M() { Console.WriteLine(logMessage); } }\n")
        self.assertEqual(engine.last_backend, "pattern")
        self.assertIn("ASTRIX_ROSLYN_FALLBACK", codes(res, DiagnosticSeverity.INFO))
        self.assertIn("CS0103", codes(res))

    def test_roslyn_mode_reports_unavailable(self):
        engine = CSharpCompilerEngine(mode="roslyn")
        res = engine.compile_and_analyze("public class A { }\n")
        self.assertFalse(res.is_success)
        self.assertEqual(codes(res), ["ASTRIX_ROSLYN_UNAVAILABLE"])

    def test_pattern_mode_never_starts_roslyn(self):
        engine = CSharpCompilerEngine(mode="pattern")
        engine.compile_and_analyze("public class A { }\n")
        self.assertEqual(engine.last_backend, "pattern")
        self.assertIsNone(RoslynHost._shared)


if __name__ == "__main__":
    unittest.main()
