"""The evaluation's injected failure cases and valid cases (eval/).

- Committed case files match eval/build_cases.py (no hand-edited drift).
- Every failure case is rejected by Lean with exactly its expected reasons
  (double_publish: published, second publish recorded as InvalidTransition).
- Every valid case is published.
- Without the checker, a case is published iff the model output parses.
- The Python oracle agrees with Lean on every case.
"""

import importlib.util
from pathlib import Path

import pytest

from aipm import oracle
from aipm.checker import checker_bin, run_checker
from aipm.models import CheckerRequest, Publish

ROOT = Path(__file__).parents[1]
needs_bin = pytest.mark.skipif(not checker_bin().exists(), reason="Lean checker not built")


def _load_module(name: str):
    spec = importlib.util.spec_from_file_location(f"aipm_eval_{name}", ROOT / "eval" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


build_cases = _load_module("build_cases")
run_eval = _load_module("run_eval")

FAILURES = run_eval.load_cases(run_eval.FAILURE_DIR)
VALID = run_eval.load_cases(run_eval.VALID_DIR)


def test_case_counts_and_categories():
    assert len(FAILURES) == 30
    assert len({c["id"] for c in FAILURES}) == 30
    assert {c["category"] for c in FAILURES} == {"allocation", "freshness", "integrity", "malformed"}
    assert len(VALID) >= 10
    assert all(c["expected"]["final_state"] == "published" for c in VALID)


def test_committed_cases_match_generator():
    files = build_cases.build_all()
    on_disk = set(run_eval.FAILURE_DIR.glob("*.json")) | set(run_eval.VALID_DIR.glob("*.json"))
    assert on_disk == set(files), "eval case files differ from eval/build_cases.py; regenerate"
    for path, obj in files.items():
        assert path.read_text() == build_cases.render(obj), f"{path.name} is stale; regenerate"


def _check(resp, exp):
    assert resp.final_state == exp["final_state"]
    assert [r.value for r in resp.reasons] == exp["reasons"]
    if "last_trace_reasons" in exp:
        assert [r.value for r in resp.trace[-1].reasons] == exp["last_trace_reasons"]


@pytest.mark.parametrize("case", FAILURES + VALID, ids=lambda c: c["id"])
def test_oracle_matches_expected(case):
    _check(oracle.run(CheckerRequest.model_validate(case["request"])), case["expected"])


@needs_bin
@pytest.mark.parametrize("case", FAILURES + VALID, ids=lambda c: c["id"])
def test_lean_matches_expected_and_oracle(case):
    req = CheckerRequest.model_validate(case["request"])
    got = run_checker(req).response
    _check(got, case["expected"])
    assert got.model_dump() == oracle.run(req).model_dump()


@pytest.mark.parametrize("case", FAILURES + VALID, ids=lambda c: c["id"])
def test_baseline_publishes_iff_output_parses(case):
    parses = run_eval.parses(case["model_output"])
    assert parses == (case["category"] != "malformed")
    req = CheckerRequest.model_validate(case["request"])
    # Unparseable output goes down the controller's [collected, fail] path.
    assert any(isinstance(e, Publish) for e in req.events) == parses


@needs_bin
def test_no_invalid_publication_with_checker():
    rows = [run_eval.evaluate_case(c, "failure") for c in FAILURES]
    rows += [run_eval.evaluate_case(c, "valid") for c in VALID]
    assert all(r["invalid_with_checker"] == 0 for r in rows)
    assert all(r["matches_expected"] and r["oracle_agrees"] for r in rows)
    assert sum(r["invalid_without_checker"] > 0 for r in rows if r["set"] == "failure") > 0
    assert all(r["checker_state"] == "published" for r in rows if r["set"] == "valid")
