"""Shared data contracts (PR 3). Every track builds against these.

Three groups:

1. Portfolio config: `config/portfolio.yaml`, loaded by `load_portfolio_config`.
2. Model-facing: `Candidate`, the JSON the LLM must return. Its JSON Schema
   (`schemas/candidate.schema.json`) is passed to the endpoint as
   `response_format`, and the controller re-parses the reply with Pydantic.
3. Checker-facing: `CheckerRequest` / `CheckerResponse`, the stdin/stdout
   JSON of the Lean `aipm-check` executable. Timestamps are integer Unix
   seconds and limits are seconds, so Lean only handles `Nat`/`Int`.

Design choices that matter for the formal properties:

- Weights are a *list* of `{asset, bps}`, not an object. A JSON object
  would silently collapse duplicate keys during parsing, hiding a
  `DuplicateAsset` violation from the checker.
- `bps` is a strict `int` with no sign constraint. A float fails parsing
  (the controller then sends a `fail` event with `MalformedCandidate`),
  while a negative integer parses and reaches Lean, which rejects it as
  `NegativeWeight`. Rejection decisions stay in Lean wherever possible.
- `Candidate` forbids extra fields, so a model reply that tries to set
  workflow state (e.g. `"state": "approved"`) is malformed by construction.
- Events are externally tagged (`{"validate": {"now": 123}}`), matching
  Lean 4's derived `FromJson`/`ToJson` for an inductive whose constructors
  have named arguments. This JSON layout is the contract; if the derived
  Lean encoding ever differs, the Lean side adapts, not this file.

Regenerate `schemas/*.json` after editing: `uv run python -m aipm.models`.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Literal, Union

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

from aipm.config import REPO_ROOT

PORTFOLIO_YAML = REPO_ROOT / "config" / "portfolio.yaml"
SCHEMAS_DIR = REPO_ROOT / "schemas"

FreshnessClass = Literal["daily", "news", "weekly", "monthly", "quarterly", "reference"]
WorkflowState = Literal["collecting", "analyzing", "validating", "approved", "published", "rejected"]


class Reason(str, Enum):
    """Why a run ended in REJECTED. One enum shared by Lean and Python."""

    MissingInput = "MissingInput"  # a required key has no input in the snapshot
    StaleInput = "StaleInput"  # an input is older than its class limit
    FutureTimestamp = "FutureTimestamp"  # an input's observed_at is after `now`
    UnknownAsset = "UnknownAsset"  # weight on an asset outside the universe
    DuplicateAsset = "DuplicateAsset"  # the same asset appears twice
    NegativeWeight = "NegativeWeight"  # bps < 0
    WeightOver100 = "WeightOver100"  # one weight > total_bps
    TotalOver100 = "TotalOver100"  # sum of weights > total_bps
    UnpricedAsset = "UnpricedAsset"  # a held asset has no price in the snapshot
    UnknownEvidence = "UnknownEvidence"  # cited input_id not in the snapshot
    StaleEvidence = "StaleEvidence"  # cited input is stale or future-dated
    MalformedCandidate = "MalformedCandidate"  # model output failed to parse
    CandidateChanged = "CandidateChanged"  # publish candidate != approved one
    SnapshotChanged = "SnapshotChanged"  # publish snapshot != approved one
    ExpiredAtPublish = "ExpiredAtPublish"  # fresh at approval, stale at publish
    InvalidTransition = "InvalidTransition"  # event not allowed in current state


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------
# 1. Portfolio config
# --------------------------------------------------------------------------


class AssetGroup(_Strict):
    """An asset-class label for prompts and reports. Imposes no limits."""

    assets: dict[str, str] = Field(description="ticker -> human-readable name")


class PortfolioConfig(_Strict):
    total_bps: StrictInt = 10000
    groups: dict[str, AssetGroup]
    freshness_days: dict[FreshnessClass, StrictInt]
    required_keys: list[str]

    @model_validator(mode="after")
    def _consistent(self) -> PortfolioConfig:
        seen: dict[str, str] = {}
        for gname, g in self.groups.items():
            for t in g.assets:
                if t == "CASH":
                    raise ValueError("CASH is implicit; do not list it as an asset")
                if t in seen:
                    raise ValueError(f"{t} is in both {seen[t]} and {gname}")
                seen[t] = gname
        return self

    @property
    def universe(self) -> list[str]:
        return [t for g in self.groups.values() for t in g.assets]

    def group_of(self, ticker: str) -> str | None:
        return next((n for n, g in self.groups.items() if ticker in g.assets), None)


@lru_cache(maxsize=1)
def load_portfolio_config(path: Path = PORTFOLIO_YAML) -> PortfolioConfig:
    return PortfolioConfig.model_validate(yaml.safe_load(path.read_text()))


# --------------------------------------------------------------------------
# 2. Model output
# --------------------------------------------------------------------------


class Weight(_Strict):
    asset: str = Field(description="Ticker from the universe. Never CASH; cash is the remainder.")
    bps: StrictInt = Field(description="Integer basis points; 10000 = 100% of the portfolio.")


class Evidence(_Strict):
    input_id: str = Field(description="The input_id of a snapshot item returned by a tool.")
    claim: str = Field(description="What this input shows, in one sentence, using its actual values.")


class Candidate(_Strict):
    """A proposed allocation. Carries no workflow state: the model cannot approve itself."""

    as_of: str = Field(description="Snapshot date, YYYY-MM-DD.")
    weights: list[Weight]
    rationale: str = Field(description="Market landscape and why these weights.")
    evidence: list[Evidence]

    @field_validator("as_of")
    @classmethod
    def _iso_date(cls, v: str) -> str:
        date.fromisoformat(v)
        return v

    def cash_bps(self, total_bps: int = 10000) -> int:
        return total_bps - sum(w.bps for w in self.weights)


# --------------------------------------------------------------------------
# Snapshot manifest (snapshots/<as_of>/manifest.json, written in PR 7)
# --------------------------------------------------------------------------


class ManifestInput(_Strict):
    """One citable observation. `key` names the series, `id` one observation of it.

    observed_at is the source's own timestamp: bar close for prices, feed
    pubDate for news, and *release* time (FRED/ALFRED realtime_start of the
    first vintage) for macro series, never the reference period start.
    """

    id: str = Field(description="Unique per observation, e.g. PRICE:SPY@2026-11-20.")
    key: str = Field(description="Series identity, e.g. PRICE:SPY, FRED:CPIAUCSL, NEWS:FED.")
    cls: FreshnessClass
    observed_at: datetime
    source: str = Field(description="Ingest module name, e.g. market_prices, fred, rss_wires.")
    source_url: str
    sha256: str = Field(description="Hash of this item's data row(s), for tamper detection.")
    period: str | None = Field(default=None, description="Reference period, e.g. 2026-10 for October CPI.")

    @field_validator("observed_at")
    @classmethod
    def _tz_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("observed_at must be timezone-aware (UTC)")
        return v.astimezone(timezone.utc)


class SnapshotManifest(_Strict):
    snapshot_id: str
    as_of: str
    created_at: datetime
    mode: Literal["live", "as_of"]
    coverage_notes: list[str] = Field(default_factory=list)
    inputs: list[ManifestInput]


# --------------------------------------------------------------------------
# 3. Lean checker I/O
# --------------------------------------------------------------------------


class FreshnessLimit(_Strict):
    cls: FreshnessClass
    max_age_s: StrictInt


class CheckerConfig(_Strict):
    universe: list[str]
    total_bps: StrictInt
    limits: list[FreshnessLimit]
    required_keys: list[str]

    @classmethod
    def from_portfolio(cls, cfg: PortfolioConfig) -> CheckerConfig:
        return cls(
            universe=cfg.universe,
            total_bps=cfg.total_bps,
            limits=[FreshnessLimit(cls=c, max_age_s=d * 86400) for c, d in cfg.freshness_days.items()],
            required_keys=cfg.required_keys,
        )


class CheckerInput(_Strict):
    id: str
    key: str
    cls: FreshnessClass
    observed_at: StrictInt = Field(description="Unix seconds, UTC.")
    sha256: str

    @classmethod
    def from_manifest(cls, m: ManifestInput) -> CheckerInput:
        return cls(id=m.id, key=m.key, cls=m.cls, observed_at=int(m.observed_at.timestamp()), sha256=m.sha256)


class CheckerSnapshot(_Strict):
    """What the checker sees of a snapshot: the latest observation of each
    required key plus every input the candidate cites. Lean requires all of
    these to be fresh, so older history used only for features is excluded."""

    snapshot_id: str
    inputs: list[CheckerInput]

    @classmethod
    def from_manifest(
        cls, manifest: SnapshotManifest, required_keys: list[str], candidate: Candidate | None = None
    ) -> CheckerSnapshot:
        """Latest observation of each required key, the latest price of each
        asset the candidate holds, and each input the candidate cites.

        Anything missing from the manifest is simply absent here, and Lean
        reports it (MissingInput, UnpricedAsset, or UnknownEvidence).
        """
        by_id = {m.id: m for m in manifest.inputs}
        chosen: dict[str, ManifestInput] = {}
        keys = list(required_keys)
        cited_ids: list[str] = []
        if candidate is not None:
            keys += [f"PRICE:{w.asset}" for w in candidate.weights if w.bps > 0]
            cited_ids = [e.input_id for e in candidate.evidence]
        for key in keys:
            obs = [m for m in manifest.inputs if m.key == key]
            if obs:
                latest = max(obs, key=lambda m: m.observed_at)
                chosen[latest.id] = latest
        for cid in cited_ids:
            if cid in by_id:
                chosen[cid] = by_id[cid]
        inputs = sorted((CheckerInput.from_manifest(m) for m in chosen.values()), key=lambda i: i.id)
        return cls(snapshot_id=manifest.snapshot_id, inputs=inputs)


class _CollectedBody(_Strict):
    snapshot: CheckerSnapshot


class _AnalyzedBody(_Strict):
    candidate: Candidate


class _ValidateBody(_Strict):
    now: StrictInt


class _PublishBody(_Strict):
    candidate: Candidate
    snapshot: CheckerSnapshot
    now: StrictInt


class _FailBody(_Strict):
    reason: Reason


class Collected(_Strict):
    collected: _CollectedBody


class Analyzed(_Strict):
    analyzed: _AnalyzedBody


class Validate(_Strict):
    validate_: _ValidateBody = Field(alias="validate")
    model_config = ConfigDict(extra="forbid", populate_by_name=True, serialize_by_alias=True)


class Publish(_Strict):
    publish: _PublishBody


class Fail(_Strict):
    fail: _FailBody


Event = Union[Collected, Analyzed, Validate, Publish, Fail]


def collected(snapshot: CheckerSnapshot) -> Collected:
    return Collected(collected=_CollectedBody(snapshot=snapshot))


def analyzed(candidate: Candidate) -> Analyzed:
    return Analyzed(analyzed=_AnalyzedBody(candidate=candidate))


def validate(now: int) -> Validate:
    return Validate(validate=_ValidateBody(now=now))


def publish(candidate: Candidate, snapshot: CheckerSnapshot, now: int) -> Publish:
    return Publish(publish=_PublishBody(candidate=candidate, snapshot=snapshot, now=now))


def fail(reason: Reason) -> Fail:
    return Fail(fail=_FailBody(reason=reason))


class CheckerRequest(_Strict):
    """The normal path is [collected, analyzed, validate, publish]. Failure
    injection sends tampered sequences; Lean decides every transition."""

    config: CheckerConfig
    events: list[Event]


class TraceStep(_Strict):
    event: Literal["collected", "analyzed", "validate", "publish", "fail"]
    state: WorkflowState
    reasons: list[Reason] = Field(default_factory=list)


class CheckerResponse(_Strict):
    final_state: WorkflowState
    reasons: list[Reason]
    trace: list[TraceStep]

    @property
    def published(self) -> bool:
        return self.final_state == "published"


# --------------------------------------------------------------------------
# 4. Controller run record (PR 10): one JSON file per run in runs/<as_of>/
# --------------------------------------------------------------------------


class ToolCallRecord(_Strict):
    server: str | None = Field(description="MCP server (prices/news/macro); None if the name was unknown.")
    tool: str
    args: dict = Field(default_factory=dict)
    input_ids: list[str] = Field(default_factory=list, description="input_ids present in the tool result.")
    is_error: bool = False
    chars: int = Field(0, description="Length of the tool result text sent to the model.")


class StageLatency(_Strict):
    collect_ms: float = 0.0  # start MCP servers + list tools
    model_ms: float = 0.0  # all LLM calls (tool loop + final JSON), excluding tool execution
    tools_ms: float = 0.0  # MCP tool execution
    check_ms: float = 0.0  # Lean checker subprocess
    total_ms: float = 0.0


class RunResult(_Strict):
    """Everything about one controller run, for reports and evaluation.

    `published` is true only when Lean returned `published` (use_checker) or,
    in the no-checker baseline, when the model output parsed. `oracle` is the
    independent Python verdict on the same events, recorded in both modes so
    the evaluation can count invalid publications.
    """

    run_id: str
    created_at: datetime
    as_of: str
    snapshot_id: str
    snapshot_dir: str
    sources: list[str]
    servers: list[str] = Field(description="MCP servers actually started.")
    use_checker: bool
    model: str | None
    now: int = Field(description="Judgment time (Unix s) used for validate; publish uses now + publish_delay_s.")
    publish_delay_s: int
    candidate: Candidate | None
    raw_output: str | None = Field(description="Last model reply when it failed to parse.")
    checker: CheckerResponse | None
    checker_error: str | None
    oracle: CheckerResponse | None
    final_state: WorkflowState
    reasons: list[Reason]
    published: bool
    tool_calls: list[ToolCallRecord]
    llm_calls: int
    usage: dict[str, int]
    latency: StageLatency
    errors: list[str]


# --------------------------------------------------------------------------
# Schema export
# --------------------------------------------------------------------------

_SCHEMA_MODELS: dict[str, type[BaseModel]] = {
    "candidate": Candidate,
    "snapshot_manifest": SnapshotManifest,
    "checker_request": CheckerRequest,
    "checker_response": CheckerResponse,
    "portfolio_config": PortfolioConfig,
    "run_result": RunResult,
}


def json_schemas() -> dict[str, dict]:
    return {name: m.model_json_schema(by_alias=True) for name, m in _SCHEMA_MODELS.items()}


def write_schemas(out_dir: Path = SCHEMAS_DIR) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, schema in json_schemas().items():
        p = out_dir / f"{name}.schema.json"
        p.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n")
        paths.append(p)
    return paths


if __name__ == "__main__":
    for p in write_schemas():
        print(p.relative_to(REPO_ROOT))
