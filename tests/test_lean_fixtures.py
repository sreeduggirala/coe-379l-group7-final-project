"""Runs the Lean `aipm-check` binary on the contract fixtures.

Skipped when the binary has not been built (`cd lean && lake build`).
The full Python bridge and differential tests arrive in PR 6.
"""

import json
import subprocess
from pathlib import Path

import pytest

from aipm.models import CheckerResponse

ROOT = Path(__file__).parents[1]
BIN = ROOT / "lean" / ".lake" / "build" / "bin" / "aipm-check"
FIXTURES = Path(__file__).parent / "fixtures"

pytestmark = pytest.mark.skipif(not BIN.exists(), reason="Lean checker not built")


def _run(stdin: str) -> subprocess.CompletedProcess:
    return subprocess.run([str(BIN)], input=stdin, capture_output=True, text=True, timeout=30)


@pytest.mark.parametrize("name", ["checker_request_valid.json", "checker_request_tampered.json"])
def test_lean_output_matches_expected(name):
    proc = _run((FIXTURES / name).read_text())
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout)
    CheckerResponse.model_validate(got)
    assert got == json.loads((FIXTURES / "expected.json").read_text())[name]


def test_malformed_request_exits_2():
    proc = _run('{"config": {}}')
    assert proc.returncode == 2
    assert proc.stdout == ""
