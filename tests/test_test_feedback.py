"""Failing project tests are fed back into the synthesize loop (assay.core.test_feedback)."""

import os
import tempfile
import textwrap
import unittest

from assay.agent.generator import AssayGeneratedCode
from assay.core.config import AssayConfig
from assay.core.correction_loop import AssayDeterminismLoop
from assay.core.test_feedback import (TEST_FAILED, TEST_RUN_ERROR, ProjectTestVerifier,
                                      failures_to_diagnostics)
from assay.core.test_runner import TestFailure, TestRun

WRONG = "def add(a: int, b: int) -> int:\n    return a - b\n"
RIGHT = "def add(a: int, b: int) -> int:\n    return a + b\n"
TESTS = textwrap.dedent("""
    import unittest
    from calc import add

    class AddTest(unittest.TestCase):
        def test_add(self):
            self.assertEqual(add(2, 3), 5)
""")


class ScriptedGenerator:
    """Returns the given candidates in order and keeps the error logs it was sent."""

    def __init__(self, *candidates):
        self.candidates = list(candidates)
        self.error_logs = []

    def _next(self):
        return AssayGeneratedCode("calc.py", "python", self.candidates.pop(0), "", 10)

    def generate_initial(self, user_request, target_language):
        return self._next()

    def generate_corrected(self, error_log, attempt):
        self.error_logs.append(error_log)
        return self._next()


class FailuresToDiagnostics(unittest.TestCase):
    def test_passing_run_gives_nothing(self):
        self.assertEqual(failures_to_diagnostics(TestRun("pytest", ".", [], passed=3, exit_code=0)), [])

    def test_failures_become_errors(self):
        run = TestRun("pytest", ".", [], passed=1, failed=1, exit_code=1,
                      failures=[TestFailure("test_add", "tests/test_calc.py", 7, "assert -1 == 5", "trace line")])
        diags = failures_to_diagnostics(run)
        self.assertEqual(len(diags), 1)
        self.assertEqual(diags[0].code, TEST_FAILED)
        self.assertIn("test_add", diags[0].message)
        self.assertIn("assert -1 == 5", diags[0].message)
        self.assertIn("tests/test_calc.py:7", diags[0].message)

    def test_unparsed_failure_sends_output_tail(self):
        run = TestRun("pytest", ".", [], errors=1, exit_code=2, output_tail="ImportError: no module named calc")
        diags = failures_to_diagnostics(run)
        self.assertEqual(diags[0].code, TEST_RUN_ERROR)
        self.assertIn("ImportError", diags[0].message)


class LoopWithProjectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        with open(os.path.join(self.root, "test_calc.py"), "w", encoding="utf-8") as fh:
            fh.write(TESTS)
        with open(os.path.join(self.root, "pyproject.toml"), "w", encoding="utf-8") as fh:
            fh.write("[project]\nname = 'calc'\nversion = '0'\n")
        self.target = os.path.join(self.root, "calc.py")

    def tearDown(self):
        self.tmp.cleanup()

    def test_failing_test_is_sent_back_and_fixed(self):
        gen = ScriptedGenerator(WRONG, RIGHT)
        with ProjectTestVerifier(self.root, self.target) as verifier:
            loop = AssayDeterminismLoop(gen, AssayConfig(max_retries=3, target_language="python"),
                                        test_verifier=verifier)
            result = loop.execute("add two numbers", target_language="python")
        self.assertTrue(result.is_success, result.failure_reason)
        self.assertEqual(result.total_attempts, 2)
        self.assertEqual(len(gen.error_logs), 1)
        self.assertIn("test_add", gen.error_logs[0])
        with open(self.target, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), RIGHT)

    def test_file_is_restored_when_no_candidate_passes(self):
        with open(self.target, "w", encoding="utf-8") as fh:
            fh.write("# original\n")
        gen = ScriptedGenerator(WRONG, WRONG)
        with ProjectTestVerifier(self.root, self.target) as verifier:
            loop = AssayDeterminismLoop(gen, AssayConfig(max_retries=2, target_language="python"),
                                        test_verifier=verifier)
            result = loop.execute("add two numbers", target_language="python")
        self.assertFalse(result.is_success)
        with open(self.target, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "# original\n")

    def test_new_file_is_removed_when_no_candidate_passes(self):
        gen = ScriptedGenerator(WRONG)
        with ProjectTestVerifier(self.root, self.target) as verifier:
            AssayDeterminismLoop(gen, AssayConfig(max_retries=1, target_language="python"),
                                 test_verifier=verifier).execute("add", target_language="python")
        self.assertFalse(os.path.exists(self.target))


if __name__ == "__main__":
    unittest.main()
