"""Unit tests for the Python bridge to the Lean checker (aipm.checker)."""

import json
import stat
from pathlib import Path

import pytest

from aipm import oracle
from aipm.checker import (
    CheckerError,
    checker_bin,
    malformed_request,
    normal_path_request,
    run_checker,
)
from aipm.models import (
    Candidate,
    CheckerRequest,
    Reason,
    SnapshotManifest,
    load_portfolio_config,
)

FIXTURES = Path(__file__).parent / "fixtures"
BUILT = checker_bin().exists()
needs_bin = pytest.mark.skipif(not BUILT, reason="Lean checker not built")

# Same times as tests/fixtures/build_fixtures.py
VALIDATE_AT = 1_795_262_400  # 2026-11-21T12:00:00Z
PUBLISH_AT = VALIDATE_AT + 60


def _manifest() -> SnapshotManifest:
    return SnapshotManifest.model_validate_json((FIXTURES / "snapshot_min" / "manifest.json").read_text())


def _candidate() -> Candidate:
    return Candidate.model_validate_json((FIXTURES / "valid_candidate.json").read_text())


def test_fixture_times_match_builder():
    req = json.loads((FIXTURES / "checker_request_valid.json").read_text())
    assert req["events"][2]["validate"]["now"] == VALIDATE_AT
    assert req["events"][3]["publish"]["now"] == PUBLISH_AT


def test_normal_path_request_reproduces_fixture():
    req = normal_path_request(load_portfolio_config(), _manifest(), _candidate(), VALIDATE_AT, PUBLISH_AT)
    fixture = CheckerRequest.model_validate_json((FIXTURES / "checker_request_valid.json").read_text())
    assert req.model_dump(by_alias=True) == fixture.model_dump(by_alias=True)


def test_malformed_request_shape():
    req = malformed_request(load_portfolio_config(), _manifest())
    wire = json.loads(req.model_dump_json(by_alias=True))
    assert [list(e) for e in wire["events"]] == [["collected"], ["fail"]]
    assert wire["events"][1]["fail"]["reason"] == "MalformedCandidate"


@needs_bin
def test_run_checker_publishes_valid_request():
    req = normal_path_request(load_portfolio_config(), _manifest(), _candidate(), VALIDATE_AT, PUBLISH_AT)
    res = run_checker(req)
    assert res.published
    assert res.response.reasons == []
    assert res.latency_ms > 0


@needs_bin
def test_run_checker_rejects_tampered_request():
    req = CheckerRequest.model_validate_json((FIXTURES / "checker_request_tampered.json").read_text())
    res = run_checker(req)
    assert not res.published
    assert res.response.reasons == [Reason.CandidateChanged]


@needs_bin
def test_run_checker_records_malformed_candidate():
    res = run_checker(malformed_request(load_portfolio_config(), _manifest()))
    assert res.response.final_state == "rejected"
    assert res.response.reasons == [Reason.MalformedCandidate]


@needs_bin
def test_publish_after_expiry_is_rejected():
    day = 86400
    req = normal_path_request(load_portfolio_config(), _manifest(), _candidate(), VALIDATE_AT, VALIDATE_AT + 5 * day)
    res = run_checker(req)
    assert res.response.final_state == "rejected"
    assert res.response.reasons[0] == Reason.ExpiredAtPublish


@needs_bin
@pytest.mark.parametrize("name", ["checker_request_valid.json", "checker_request_tampered.json"])
def test_lean_and_oracle_agree_on_fixtures(name):
    req = CheckerRequest.model_validate_json((FIXTURES / name).read_text())
    assert run_checker(req).response == oracle.run(req)


def test_missing_binary_raises(monkeypatch, tmp_path):
    monkeypatch.setenv("AIPM_CHECKER_BIN", str(tmp_path / "nope"))
    req = CheckerRequest.model_validate_json((FIXTURES / "checker_request_valid.json").read_text())
    with pytest.raises(CheckerError, match="not found"):
        run_checker(req)


def _fake_bin(tmp_path: Path, script: str) -> Path:
    p = tmp_path / "fake-check"
    p.write_text("#!/bin/sh\n" + script + "\n")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return p


@pytest.mark.parametrize(
    "script, match",
    [
        ("cat >/dev/null; echo 'bad request' >&2; exit 2", "exited 2"),
        ("cat >/dev/null; echo 'not json'", "invalid response"),
        ("cat >/dev/null; echo '{\"final_state\": \"approved!\", \"reasons\": [], \"trace\": []}'", "invalid response"),
        ("cat >/dev/null; sleep 5", "timed out"),
    ],
)
def test_checker_failures_raise(monkeypatch, tmp_path, script, match):
    monkeypatch.setenv("AIPM_CHECKER_BIN", str(_fake_bin(tmp_path, script)))
    req = CheckerRequest.model_validate_json((FIXTURES / "checker_request_valid.json").read_text())
    with pytest.raises(CheckerError, match=match):
        run_checker(req, timeout=1)
