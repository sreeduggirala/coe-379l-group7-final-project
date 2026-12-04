"""Bridge to the Lean `aipm-check` executable (PR 6).

The Lean binary is the only code that decides workflow transitions. This
module builds `CheckerRequest`s, runs the binary as a subprocess, and parses
its `CheckerResponse`.

Error contract: anything that prevents getting a well-formed response from
Lean (binary missing, timeout, exit code 2 for an unparseable request,
non-JSON or schema-invalid stdout) raises `CheckerError`. The controller
must treat `CheckerError` as a rejection and publish nothing: failing to
obtain Lean's verdict is never an approval.

Binary location: `$AIPM_CHECKER_BIN` if set, else
`<repo>/lean/.lake/build/bin/aipm-check` (built by `cd lean && lake build`).
"""

from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from aipm.config import REPO_ROOT
from aipm.models import (
    Candidate,
    CheckerConfig,
    CheckerRequest,
    CheckerResponse,
    CheckerSnapshot,
    PortfolioConfig,
    Reason,
    SnapshotManifest,
    analyzed,
    collected,
    fail,
    publish,
    validate,
)

DEFAULT_BIN = REPO_ROOT / "lean" / ".lake" / "build" / "bin" / "aipm-check"


class CheckerError(RuntimeError):
    """No valid verdict from Lean. Callers must treat this as a rejection."""


@dataclass(frozen=True)
class CheckerResult:
    response: CheckerResponse
    latency_ms: float

    @property
    def published(self) -> bool:
        return self.response.published


def checker_bin() -> Path:
    env = os.environ.get("AIPM_CHECKER_BIN")
    return Path(env) if env else DEFAULT_BIN


def run_checker(request: CheckerRequest, timeout: float = 30) -> CheckerResult:
    """Run `aipm-check` on `request`. Raises `CheckerError` on any failure."""
    binary = checker_bin()
    if not binary.exists():
        raise CheckerError(f"Lean checker not found at {binary}; run `cd lean && lake build`")

    payload = request.model_dump_json(by_alias=True)
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            [str(binary)], input=payload, capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired as e:
        raise CheckerError(f"Lean checker timed out after {timeout}s") from e
    except OSError as e:
        raise CheckerError(f"could not run Lean checker: {e}") from e
    latency_ms = (time.perf_counter() - t0) * 1000

    if proc.returncode != 0:
        raise CheckerError(f"Lean checker exited {proc.returncode}: {proc.stderr.strip()}")
    try:
        response = CheckerResponse.model_validate_json(proc.stdout)
    except ValidationError as e:
        raise CheckerError(f"Lean checker returned an invalid response: {e}") from e
    return CheckerResult(response=response, latency_ms=latency_ms)


def checker_snapshot(cfg: PortfolioConfig, manifest: SnapshotManifest, candidate: Candidate | None) -> CheckerSnapshot:
    return CheckerSnapshot.from_manifest(manifest, cfg.required_keys, candidate)


def normal_path_request(
    cfg: PortfolioConfig,
    manifest: SnapshotManifest,
    candidate: Candidate,
    validate_at: int,
    publish_at: int,
) -> CheckerRequest:
    """[collected, analyzed, validate, publish] for an untampered run."""
    snap = checker_snapshot(cfg, manifest, candidate)
    return CheckerRequest(
        config=CheckerConfig.from_portfolio(cfg),
        events=[collected(snap), analyzed(candidate), validate(validate_at), publish(candidate, snap, publish_at)],
    )


def malformed_request(
    cfg: PortfolioConfig, manifest: SnapshotManifest, reason: Reason = Reason.MalformedCandidate
) -> CheckerRequest:
    """[collected, fail(reason)]: the model output could not be parsed, so
    Lean records the rejection (Python never decides the state itself)."""
    snap = checker_snapshot(cfg, manifest, None)
    return CheckerRequest(config=CheckerConfig.from_portfolio(cfg), events=[collected(snap), fail(reason)])
