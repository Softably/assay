import json
import os
import subprocess
import sys
import tempfile
import unittest

from astrix.cli.checker import run_check
from astrix.compiler.base import Diagnostic, DiagnosticSeverity
from astrix.core import policy as policy_mod
from astrix.core import report as report_mod
from astrix.core.policy import Policy, PolicyError

BAD_PY = "import os\n\ndef run(cmd):\n    os.system(cmd)\n    return undefined_name\n"


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _diag(code, severity=DiagnosticSeverity.ERROR):
    return Diagnostic(line=1, column=1, code=code, message=code, severity=severity)


class PolicyTest(unittest.TestCase):
    def test_rules_exact_beats_glob_and_longest_glob_wins(self):
        pol = policy_mod.parse({"rules": {"SEC*": "warning", "SEC1*": "error", "SEC104": "off", "CS8618": "warning"}})
        out = pol.apply([_diag("SEC104"), _diag("SEC105"), _diag("SEC006"), _diag("CS8618"), _diag("CS0103")])
        self.assertEqual([(d.code, d.severity.value) for d in out],
                         [("SEC105", "ERROR"), ("SEC006", "WARNING"), ("CS8618", "WARNING"), ("CS0103", "ERROR")])

    def test_failed(self):
        self.assertTrue(Policy().failed(1, 0))
        self.assertFalse(Policy().failed(0, 5))
        self.assertTrue(Policy(fail_on="warning").failed(0, 1))
        self.assertFalse(Policy(fail_on="never").failed(3, 3))
        self.assertTrue(Policy(max_warnings=2).failed(0, 3))
        self.assertFalse(Policy(max_warnings=2).failed(0, 2))

    def test_invalid_settings_are_rejected(self):
        for bad in ({"fail_on": "sometimes"}, {"max_warnings": -1}, {"rules": {"X": "loud"}},
                    {"ignore": "src"}, {"typo": 1}):
            with self.assertRaises(PolicyError):
                policy_mod.parse(bad)

    def test_found_in_pyproject_and_stops_at_git_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, ".git"))
            _write(os.path.join(tmp, "pyproject.toml"), '[project]\nname="x"\n\n[tool.assay]\nfail_on = "warning"\n')
            _write(os.path.join(tmp, "src", "a.py"), "x = 1\n")
            pol = policy_mod.load(os.path.join(tmp, "src", "a.py"))
            self.assertEqual(pol.fail_on, "warning")
            self.assertTrue(pol.path.endswith("pyproject.toml"))
            self.assertEqual(len(pol.sha256), 64)
            os.remove(os.path.join(tmp, "pyproject.toml"))
            self.assertIsNone(policy_mod.load(os.path.join(tmp, "src")).path)


class CheckWithPolicyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="assay-pol-")
        os.makedirs(os.path.join(self.tmp, ".git"))
        _write(os.path.join(self.tmp, "src", "a.py"), BAD_PY)
        _write(os.path.join(self.tmp, "src", "b.py"), "x = 1\n")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_default_policy_fails_on_errors(self):
        rep = run_check(self.tmp)
        self.assertFalse(rep.passed)
        self.assertEqual(rep.errors, 2)
        a = next(f for f in rep.files if f["file"] == "src/a.py")
        self.assertEqual(a["engine"], "python")
        self.assertEqual(len(a["sha256"]), 64)
        self.assertEqual({d["code"] for d in a["diagnostics"]}, {"PY_UNDEFINED_SYMBOL", "SEC104"})

    def test_policy_changes_outcome(self):
        _write(os.path.join(self.tmp, ".assay.toml"),
               'ignore = ["src/b.py"]\n\n[rules]\n"SEC*" = "warning"\nPY_UNDEFINED_SYMBOL = "off"\n')
        rep = run_check(self.tmp)
        self.assertTrue(rep.passed)
        self.assertEqual((rep.errors, rep.warnings), (0, 1))
        self.assertEqual([f["file"] for f in rep.files], ["src/a.py"])

    def test_sarif(self):
        sarif = report_mod.to_sarif(run_check(self.tmp))
        self.assertEqual(sarif["version"], "2.1.0")
        run = sarif["runs"][0]
        self.assertEqual(run["tool"]["driver"]["name"], "Softably Assay")
        self.assertEqual({r["id"] for r in run["tool"]["driver"]["rules"]}, {"PY_UNDEFINED_SYMBOL", "SEC104"})
        loc = run["results"][0]["locations"][0]["physicalLocation"]
        self.assertEqual(loc["artifactLocation"], {"uri": "src/a.py", "uriBaseId": "%SRCROOT%"})
        self.assertGreaterEqual(loc["region"]["startLine"], 1)
        self.assertTrue(run["originalUriBaseIds"]["%SRCROOT%"]["uri"].startswith("file:///"))

    def test_audit_hashes_are_stable_and_change_with_code(self):
        first = report_mod.to_audit(run_check(self.tmp))
        second = report_mod.to_audit(run_check(self.tmp))
        self.assertEqual(first["verdict"], "FAIL")
        self.assertEqual(first["content_sha256"], second["content_sha256"])
        self.assertIn("roslyn", first["engines"])
        _write(os.path.join(self.tmp, "src", "b.py"), "x = 2\n")
        third = report_mod.to_audit(run_check(self.tmp))
        self.assertNotEqual(first["content_sha256"], third["content_sha256"])
        md = report_mod.to_markdown(third)
        self.assertIn("# Softably Assay audit · FAIL", md)
        self.assertIn("`src/a.py:4` [SEC104]", md)

    def test_cli_json_on_stdout_is_valid(self):
        proc = subprocess.run([sys.executable, "-m", "astrix.cli.main", "check", self.tmp, "--format", "json"],
                              capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        self.assertEqual(data["summary"]["errors"], 2)

    def test_cli_policy_error_exit_code(self):
        _write(os.path.join(self.tmp, ".assay.toml"), 'fail_on = "sometimes"\n')
        proc = subprocess.run([sys.executable, "-m", "astrix.cli.main", "check", self.tmp],
                              capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("Policy error", proc.stdout)

    def test_mcp_verify_code_follows_policy(self):
        from astrix import mcp_server
        _write(os.path.join(self.tmp, ".assay.toml"), '[rules]\nPY_UNDEFINED_SYMBOL = "off"\n"SEC*" = "off"\n')
        out = mcp_server.tool_verify_code({"code": BAD_PY, "language": "python",
                                           "path": os.path.join(self.tmp, "src", "a.py")})
        self.assertTrue(out["data"]["passed"], out["text"])


if __name__ == "__main__":
    unittest.main()
