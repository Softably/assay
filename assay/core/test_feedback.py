"""
Project tests as a check in the synthesize loop.

`ProjectTestVerifier` writes a candidate into its place in the project, runs the project's own
tests (assay.core.test_runner) and turns each failure into a Diagnostic, so the loop sends the
failing test names, messages and short traces back to the model together with compiler errors.

The target file is put back the way it was when the verifier is closed without a passing
candidate (restored, or removed if it did not exist before).
"""

import os
from typing import Callable, List, Optional

from assay.compiler.base import Diagnostic, DiagnosticSeverity
from assay.core.test_runner import TestRun, run_tests

MAX_FAILURES = 8  # failures sent back per attempt; the rest are counted
MAX_TRACE_LINES = 12

TEST_FAILED = "TEST_FAILED"
TEST_RUN_ERROR = "TEST_RUN_ERROR"


def failures_to_diagnostics(run: TestRun) -> List[Diagnostic]:
    """Diagnostics for a failed run; an empty list when the run passed."""
    if run.ok:
        return []
    out: List[Diagnostic] = []
    for failure in run.failures[:MAX_FAILURES]:
        where = f" ({failure.file}:{failure.line})" if failure.file and failure.line else ""
        text = f"Test {failure.name} failed{where}"
        if failure.message:
            text += f": {failure.message.strip()}"
        trace = "\n".join(failure.trace.strip().splitlines()[:MAX_TRACE_LINES]) if failure.trace else ""
        if trace and trace != (failure.message or "").strip():
            text += f"\n{trace}"
        out.append(Diagnostic(line=failure.line or 0, column=0, code=TEST_FAILED, message=text,
                              severity=DiagnosticSeverity.ERROR))
    hidden = run.failed + run.errors - len(out)
    if out and hidden > 0:
        out.append(Diagnostic(0, 0, TEST_FAILED, f"... and {hidden} more failing test(s).", DiagnosticSeverity.ERROR))
    if not out:
        # Nothing parsed (collection error, build error, timeout): send the output tail instead.
        reason = "The tests timed out." if run.timed_out else "The test run failed."
        detail = (run.note + "\n" if run.note else "") + (run.output_tail or "")
        out.append(Diagnostic(0, 0, TEST_RUN_ERROR, f"{reason}\n{detail.strip()}".strip(), DiagnosticSeverity.ERROR))
    return out


class ProjectTestVerifier:
    """Callable for AssayDeterminismLoop(test_verifier=...). Use as a context manager."""

    def __init__(self, project: str, target_file: str, test_filter: Optional[str] = None,
                 timeout: Optional[int] = None, runner: Callable[..., TestRun] = run_tests,
                 log: Optional[Callable[[str], None]] = None):
        self.project = os.path.abspath(project)
        self.target_file = os.path.abspath(target_file)
        self.test_filter = test_filter
        self.timeout = timeout
        self.runner = runner
        self.log = log
        self.last_run: Optional[TestRun] = None
        self.accepted = False
        self._existed = os.path.exists(self.target_file)
        self._original: Optional[bytes] = None
        if self._existed:
            with open(self.target_file, "rb") as fh:
                self._original = fh.read()

    def __call__(self, code: str) -> List[Diagnostic]:
        os.makedirs(os.path.dirname(self.target_file) or ".", exist_ok=True)
        with open(self.target_file, "w", encoding="utf-8", newline="") as fh:
            fh.write(code)
        run = self.runner(self.project, test_filter=self.test_filter, timeout=self.timeout)
        self.last_run = run
        if run.framework == "none":
            raise RuntimeError(run.note or f"No tests found in {self.project}")
        if self.log:
            self.log(f"[tests] {run.framework}: {run.passed} passed, {run.failed} failed"
                     + (f", {run.errors} error(s)" if run.errors else ""))
        diags = failures_to_diagnostics(run)
        self.accepted = not diags
        return diags

    def restore(self) -> None:
        """Put the target file back as it was before the first candidate."""
        if self._existed and self._original is not None:
            with open(self.target_file, "wb") as fh:
                fh.write(self._original)
        elif not self._existed and os.path.exists(self.target_file):
            os.remove(self.target_file)

    def __enter__(self) -> "ProjectTestVerifier":
        return self

    def __exit__(self, *exc) -> None:
        if not self.accepted:
            self.restore()
