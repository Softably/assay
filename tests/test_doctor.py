"""`assay doctor`: language detection and per-language checker status."""

import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest import mock

from assay.cli import doctor


class DoctorTest(unittest.TestCase):
    def setUp(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ASSAY_")}
        self._env = mock.patch.dict(os.environ, env, clear=True)
        self._env.start()
        self.addCleanup(self._env.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        for rel in ("app/main.py", "app/util.py", "web/index.ts", "node_modules/x/skip.ts", "db/q.sql"):
            path = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w").close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_detects_languages_and_skips_node_modules(self):
        self.assertEqual(doctor.detect_languages(self.root), {"python": 2, "typescript": 1, "sql": 1})

    def test_missing_tsc_is_degraded_with_a_fix(self):
        with mock.patch("assay.compiler.external_checkers.find_tool", return_value=None):
            check = doctor.check_typescript(self.root)
        self.assertEqual(check.status, doctor.DEGRADED)
        self.assertTrue(any("typescript" in step for step in check.fix))

    def test_switched_off_checker_is_not_a_failure(self):
        with mock.patch.dict(os.environ, {"ASSAY_TS_TYPECHECK": "off"}):
            self.assertEqual(doctor.check_typescript(self.root).status, doctor.OFF)

    def test_configured_mypy_is_ok(self):
        with open(os.path.join(self.root, "pyproject.toml"), "w") as fh:
            fh.write("[tool.mypy]\nstrict = true\n")
        with mock.patch("assay.compiler.external_checkers.find_tool",
                        side_effect=lambda name, near=None: "/bin/mypy" if name == "mypy" else None):
            check = doctor.check_python(self.root)
        self.assertEqual((check.status, check.checker), (doctor.OK, "mypy"))

    def test_json_report_and_exit_code(self):
        ok = doctor.Check("python", doctor.OK, "mypy")
        bad = doctor.Check("typescript", doctor.DEGRADED, "syntax checks", fix=["npm install --save-dev typescript"])
        fake = {"python": lambda r: ok, "typescript": lambda r: bad, "sql": lambda r: doctor.Check("sql", doctor.OK, "rules")}
        with mock.patch.dict(doctor._CHECKS, fake, clear=True), \
                mock.patch.object(doctor, "docker_status", return_value={"available": "no", "detail": "none"}):
            out = StringIO()
            with redirect_stdout(out):
                code = doctor.run_doctor(self.root, as_json=True)
        data = json.loads(out.getvalue())
        self.assertEqual(code, 1)
        self.assertFalse(data["ok"])
        self.assertEqual([c["language"] for c in data["checks"]], ["python", "typescript", "sql"])


if __name__ == "__main__":
    unittest.main()
