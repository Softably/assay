import os
import subprocess

import pytest

from astrix.cli.checker import is_ignored, load_ignore_patterns, run_local_code_check, staged_files


def test_ignore_patterns(tmp_path):
    (tmp_path / ".assayignore").write_text("# comment\nvendor/\n*.gen.py\n", encoding="utf-8")
    pats = load_ignore_patterns(str(tmp_path))
    assert pats == ["vendor/", "*.gen.py"]
    assert is_ignored("vendor/a.py", pats)
    assert is_ignored("./pkg/x.gen.py", pats)
    assert not is_ignored(".github/a.py", pats)
    assert not is_ignored("src/a.py", pats)


def test_walk_skips_ignored(tmp_path):
    (tmp_path / ".assayignore").write_text("skip/\n", encoding="utf-8")
    (tmp_path / "skip").mkdir()
    (tmp_path / "skip" / "bad.py").write_text("print(undefined_name)\n", encoding="utf-8")
    (tmp_path / "ok.py").write_text("x = 1\nprint(x)\n", encoding="utf-8")
    clean, scanned, errors, _ = run_local_code_check(str(tmp_path))
    assert clean and scanned == 1 and errors == 0


@pytest.mark.skipif(subprocess.run(["git", "--version"], capture_output=True).returncode != 0, reason="git missing")
def test_staged_only(tmp_path):
    run = lambda *a: subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)
    run("init", "-q")
    (tmp_path / "bad.py").write_text("print(undefined_name)\n", encoding="utf-8")
    (tmp_path / "ok.py").write_text("x = 1\nprint(x)\n", encoding="utf-8")
    run("add", "ok.py")
    files = staged_files(str(tmp_path))
    assert [os.path.basename(f) for f in files] == ["ok.py"]
    clean, scanned, _, _ = run_local_code_check(str(tmp_path), files=files)
    assert clean and scanned == 1


def test_staged_files_outside_git(tmp_path):
    assert staged_files(str(tmp_path)) is None
