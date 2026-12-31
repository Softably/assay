"""Tests check Assay's own engines unless a test turns a real tool on itself
(see test_external_checkers.py), so results do not depend on what is installed."""

import os

for _name in ("ASSAY_PYTHON_TYPECHECK", "ASSAY_TS_TYPECHECK", "ASSAY_RUST_CHECK", "ASSAY_GO_CHECK"):
    os.environ[_name] = "off"
os.environ.pop("ASSAY_SQL_CONNECTION", None)
