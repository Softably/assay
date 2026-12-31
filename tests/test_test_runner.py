import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

from astrix.core import test_runner
from astrix.core.test_runner import TestRun, detect, format_report, run_tests


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(textwrap.dedent(text))


def _python_project(root, code="def add(a, b):\n    return a - b\n"):
    _write(os.path.join(root, "pyproject.toml"), '[project]\nname = "x"\n')
    _write(os.path.join(root, "calc.py"), code)
    _write(os.path.join(root, "conftest.py"), "import os, sys\nsys.path.insert(0, os.path.dirname(__file__))\n")
    _write(os.path.join(root, "tests", "__init__.py"), "")
    _write(os.path.join(root, "tests", "test_calc.py"), """\
        import unittest
        from calc import add

        class CalcTest(unittest.TestCase):
            def test_add(self):
                self.assertEqual(add(2, 3), 5)

            def test_ok(self):
                self.assertTrue(True)
        """)


HAS_PYTEST = subprocess.run([sys.executable, "-c", "import pytest"], capture_output=True).returncode == 0


class DetectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="assay-rt-")
        os.makedirs(os.path.join(self.tmp, ".git"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_python_project(self):
        _python_project(self.tmp)
        found = detect(os.path.join(self.tmp, "calc.py"))
        self.assertEqual(found["framework"], "python")
        self.assertEqual(os.path.normcase(found["root"]), os.path.normcase(self.tmp))

    def test_csproj_from_cs_file(self):
        _write(os.path.join(self.tmp, "App", "App.csproj"), "<Project Sdk=\"Microsoft.NET.Sdk\" />")
        _write(os.path.join(self.tmp, "App", "Foo.cs"), "class Foo {}")
        found = detect(os.path.join(self.tmp, "App", "Foo.cs"))
        self.assertEqual(found["framework"], "dotnet")
        self.assertTrue(found["target"].endswith("App.csproj"))

    def test_package_json_needs_real_test_script(self):
        _write(os.path.join(self.tmp, "package.json"),
               '{"scripts": {"test": "echo \\"Error: no test specified\\" && exit 1"}}')
        self.assertIsNone(detect(self.tmp))
        _write(os.path.join(self.tmp, "package.json"), '{"scripts": {"test": "vitest run"}}')
        self.assertEqual(detect(self.tmp)["framework"], "npm")

    def test_nothing_found(self):
        run = run_tests(self.tmp)
        self.assertEqual(run.framework, "none")
        self.assertIn("No test setup found", format_report(run))


class PythonRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="assay-rt-")
        os.makedirs(os.path.join(self.tmp, ".git"))
        _python_project(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    @unittest.skipUnless(HAS_PYTEST, "pytest not installed")
    def test_pytest_failure_has_file_line_and_message(self):
        run = run_tests(self.tmp)
        self.assertEqual(run.framework, "pytest")
        self.assertFalse(run.ok)
        self.assertEqual((run.passed, run.failed), (1, 1))
        failure = run.failures[0]
        self.assertIn("test_add", failure.name)
        self.assertEqual(failure.file, "tests/test_calc.py")
        self.assertEqual(failure.line, 6)
        self.assertIn("-1", failure.message)
        self.assertTrue(format_report(run).startswith("FAIL · pytest · 1 passed, 1 failed"))

    @unittest.skipUnless(HAS_PYTEST, "pytest not installed")
    def test_pytest_pass_and_filter(self):
        run = run_tests(self.tmp, test_filter="test_ok")
        self.assertTrue(run.ok, format_report(run))
        self.assertEqual((run.passed, run.failed), (1, 0))

    def test_unittest_fallback(self):
        original = test_runner._has_pytest
        test_runner._has_pytest = lambda python: False
        try:
            run = run_tests(self.tmp)
        finally:
            test_runner._has_pytest = original
        self.assertEqual(run.framework, "unittest")
        self.assertEqual((run.passed, run.failed), (1, 1))
        self.assertEqual(run.failures[0].name, "tests.test_calc.CalcTest.test_add")
        self.assertEqual((run.failures[0].file, run.failures[0].line), ("tests/test_calc.py", 6))

    def test_unittest_pass(self):
        _write(os.path.join(self.tmp, "calc.py"), "def add(a, b):\n    return a + b\n")
        original = test_runner._has_pytest
        test_runner._has_pytest = lambda python: False
        try:
            run = run_tests(self.tmp)
        finally:
            test_runner._has_pytest = original
        self.assertTrue(run.ok, format_report(run))
        self.assertEqual(run.passed, 2)


TRX = """<?xml version="1.0" encoding="utf-8"?>
<TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010">
  <Results>
    <UnitTestResult testName="App.Tests.Adds" outcome="Failed">
      <Output><ErrorInfo>
        <Message>Assert.Equal() Failure: Values differ</Message>
        <StackTrace>   at App.Tests.Adds() in C:\\src\\App.Tests\\CalcTests.cs:line 12
   at System.RuntimeMethodHandle.InvokeMethod(Object target)</StackTrace>
      </ErrorInfo></Output>
    </UnitTestResult>
    <UnitTestResult testName="App.Tests.Works" outcome="Passed" />
    <UnitTestResult testName="App.Tests.Later" outcome="NotExecuted" />
  </Results>
</TestRun>
"""


class DotnetParseTest(unittest.TestCase):
    def test_trx(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "r.trx")
            _write(path, TRX)
            run = TestRun("dotnet", "C:\\src", [])
            test_runner._parse_trx(path, run)
        self.assertEqual((run.passed, run.failed, run.skipped), (1, 1, 1))
        failure = run.failures[0]
        self.assertEqual(failure.name, "App.Tests.Adds")
        self.assertEqual(failure.line, 12)
        self.assertTrue(failure.file.endswith("CalcTests.cs"))
        self.assertNotIn("System.RuntimeMethodHandle", failure.trace)

    def test_build_error_pattern(self):
        line = r"C:\src\App\Foo.cs(11,30): error CS0117: 'Calc' does not contain a definition for 'Missing' [C:\src\App\App.csproj]"
        match = test_runner._BUILD_ERROR.search(line)
        self.assertEqual(match.group(4), "CS0117")
        self.assertEqual(match.group(2), "11")
        self.assertTrue(match.group(5).endswith("'Missing'"))


class McpToolTest(unittest.TestCase):
    def test_run_tests_tool_is_listed_and_works(self):
        from astrix import mcp_server

        self.assertIn("run_tests", [t["name"] for t in mcp_server.TOOLS])
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, ".git"))
            out = mcp_server.tool_run_tests({"path": tmp})
        self.assertFalse(out["is_error"])
        self.assertEqual(out["data"]["framework"], "none")


if __name__ == "__main__":
    unittest.main()
