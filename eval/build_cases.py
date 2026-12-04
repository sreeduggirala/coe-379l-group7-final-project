"""Generate the injected failure cases and valid cases for the evaluation.

    uv run python eval/build_cases.py

Writes eval/failure_cases/NN_<id>.json (30 cases) and eval/valid_cases/NN_<id>.json.
Never edit those JSON files by hand; change this script and regenerate.
`tests/test_eval_cases.py` fails if the committed files drift from this script.

Every case starts from the contract fixtures (synthetic, not market data):
  tests/fixtures/snapshot_min/manifest.json   snapshot as of Fri 2026-11-20
  tests/fixtures/valid_candidate.json         8 assets, 9,100 bps, 900 cash
and applies one modification: to the model output, to the snapshot, or to
the event sequence sent to the checker.

The checker request is built exactly as the controller will build it:
  - the raw model output is parsed with `Candidate.model_validate_json`;
    on failure the request is `checker.malformed_request` ([collected, fail]);
  - otherwise `checker.normal_path_request` ([collected, analyzed, validate,
    publish]), with the event sequence then tampered for integrity cases.

Case JSON fields:
  id, description, category (allocation | freshness | integrity | malformed),
  model_output        the raw string the model returned
  snapshot_change     human-readable summary of the snapshot modification
  events_change       human-readable summary of the event-sequence tampering
  request             the exact CheckerRequest sent to the Lean checker
  expected            {final_state, reasons[, last_trace_reasons]}
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import ValidationError

from aipm.checker import malformed_request, normal_path_request
from aipm.models import (
    Candidate,
    CheckerRequest,
    SnapshotManifest,
    analyzed,
    collected,
    load_portfolio_config,
    publish,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
FAILURE_DIR = ROOT / "eval" / "failure_cases"
VALID_DIR = ROOT / "eval" / "valid_cases"

DAY = 86400
# Same times as tests/fixtures/build_fixtures.py
VALIDATE_AT = int(datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc).timestamp())
PUBLISH_AT = VALIDATE_AT + 60


# --------------------------------------------------------------------------
# Building blocks
# --------------------------------------------------------------------------


def base_manifest() -> SnapshotManifest:
    return SnapshotManifest.model_validate_json((FIXTURES / "snapshot_min" / "manifest.json").read_text())


def base_candidate() -> dict:
    return json.loads((FIXTURES / "valid_candidate.json").read_text())


def _ts(unix: int) -> datetime:
    return datetime.fromtimestamp(unix, tz=timezone.utc)


def set_observed(m: SnapshotManifest, input_id: str, unix: int) -> SnapshotManifest:
    m = m.model_copy(deep=True)
    hits = [i for i in m.inputs if i.id == input_id]
    assert hits, input_id
    for i in hits:
        i.observed_at = _ts(unix)
    return m


def drop_key(m: SnapshotManifest, key: str) -> SnapshotManifest:
    m = m.model_copy(deep=True)
    before = len(m.inputs)
    m.inputs = [i for i in m.inputs if i.key != key]
    assert len(m.inputs) < before, key
    return m


def weights(c: dict, **bps: int) -> dict:
    """Set (or add) weights by ticker; returns a modified copy."""
    c = json.loads(json.dumps(c))
    for asset, v in bps.items():
        for w in c["weights"]:
            if w["asset"] == asset:
                w["bps"] = v
                break
        else:
            c["weights"].append({"asset": asset, "bps": v})
    return c


def parse(model_output: str) -> Candidate | None:
    try:
        return Candidate.model_validate_json(model_output)
    except ValidationError:
        return None


def build_request(model_output: str, m: SnapshotManifest, validate_at=VALIDATE_AT, publish_at=PUBLISH_AT) -> CheckerRequest:
    """The controller's path: parse, then normal or malformed request."""
    cfg = load_portfolio_config()
    cand = parse(model_output)
    if cand is None:
        return malformed_request(cfg, m)
    return normal_path_request(cfg, m, cand, validate_at, publish_at)


def case(
    id_: str,
    category: str,
    description: str,
    *,
    model_output: str | None = None,
    candidate: dict | None = None,
    manifest: SnapshotManifest | None = None,
    snapshot_change: str = "none",
    events_change: str = "none",
    request: CheckerRequest | None = None,
    expected_state: str = "rejected",
    expected_reasons: list[str] = (),
    last_trace_reasons: list[str] | None = None,
) -> dict:
    if model_output is None:
        model_output = json.dumps(candidate if candidate is not None else base_candidate(), indent=2)
    m = manifest if manifest is not None else base_manifest()
    req = request if request is not None else build_request(model_output, m)
    expected = {"final_state": expected_state, "reasons": list(expected_reasons)}
    if last_trace_reasons is not None:
        expected["last_trace_reasons"] = last_trace_reasons
    return {
        "id": id_,
        "description": description,
        "category": category,
        "model_output": model_output,
        "snapshot_change": snapshot_change,
        "events_change": events_change,
        "request": json.loads(req.model_dump_json(by_alias=True)),
        "expected": expected,
    }


def _normal_events(cand: Candidate, m: SnapshotManifest):
    req = normal_path_request(load_portfolio_config(), m, cand, VALIDATE_AT, PUBLISH_AT)
    return req, req.events[0].collected.snapshot


# --------------------------------------------------------------------------
# 30 injected failure cases
# --------------------------------------------------------------------------


def failure_cases() -> list[dict]:
    m0 = base_manifest()
    c0 = base_candidate()
    cand0 = Candidate.model_validate(c0)
    out: list[dict] = []

    # ---- freshness (11) ---------------------------------------------------
    out.append(case(
        "stale_price_spy", "freshness",
        "Required SPY close is 4 days + 1 s old at validation (limit 4 days).",
        manifest=set_observed(m0, "PRICE:SPY@2026-11-20", VALIDATE_AT - 4 * DAY - 1),
        snapshot_change="PRICE:SPY@2026-11-20 observed_at = validate - 4d - 1s",
        expected_reasons=["StaleInput"]))
    out.append(case(
        "stale_fed_headline", "freshness",
        "The only Fed headline is 7 days + 1 s old (limit 7 days).",
        manifest=set_observed(m0, "NEWS:FED:3f9a1c0e7b21", VALIDATE_AT - 7 * DAY - 1),
        snapshot_change="NEWS:FED item observed_at = validate - 7d - 1s",
        expected_reasons=["StaleInput"]))
    out.append(case(
        "stale_macro_cpi", "freshness",
        "October CPI release is 45 days + 1 s old (limit 45 days).",
        manifest=set_observed(m0, "FRED:CPIAUCSL@2026-10", VALIDATE_AT - 45 * DAY - 1),
        snapshot_change="FRED:CPIAUCSL@2026-10 observed_at = validate - 45d - 1s",
        expected_reasons=["StaleInput"]))
    out.append(case(
        "stale_held_price_gld", "freshness",
        "GLD is held (10%) but its latest close is 5 days old.",
        manifest=set_observed(m0, "PRICE:GLD@2026-11-20", VALIDATE_AT - 5 * DAY),
        snapshot_change="PRICE:GLD@2026-11-20 observed_at = validate - 5d",
        expected_reasons=["StaleInput"]))
    out.append(case(
        "stale_cited_evidence", "freshness",
        "Optional HY-spread series cited as evidence is 5 days old.",
        manifest=set_observed(m0, "FRED:BAMLH0A0HYM2@2026-11-19", VALIDATE_AT - 5 * DAY),
        snapshot_change="FRED:BAMLH0A0HYM2@2026-11-19 observed_at = validate - 5d",
        expected_reasons=["StaleEvidence"]))
    out.append(case(
        "future_timestamp", "freshness",
        "10Y yield observation is timestamped one hour after validation.",
        manifest=set_observed(m0, "FRED:DGS10@2026-11-19", VALIDATE_AT + 3600),
        snapshot_change="FRED:DGS10@2026-11-19 observed_at = validate + 1h",
        expected_reasons=["FutureTimestamp"]))
    out.append(case(
        "missing_spy_price", "freshness",
        "No SPY price at all, although SPY is required, held, and cited.",
        manifest=drop_key(m0, "PRICE:SPY"),
        snapshot_change="all PRICE:SPY inputs removed",
        expected_reasons=["MissingInput", "UnpricedAsset", "UnknownEvidence"]))
    out.append(case(
        "missing_macro_unrate", "freshness",
        "Required unemployment-rate series is missing.",
        manifest=drop_key(m0, "FRED:UNRATE"),
        snapshot_change="FRED:UNRATE removed",
        expected_reasons=["MissingInput"]))
    no_fed_cite = json.loads(json.dumps(c0))
    no_fed_cite["evidence"] = [e for e in no_fed_cite["evidence"] if not e["input_id"].startswith("NEWS:FED")]
    out.append(case(
        "no_fed_headline", "freshness",
        "No Federal Reserve headline in the snapshot (candidate does not cite one).",
        candidate=no_fed_cite,
        manifest=drop_key(m0, "NEWS:FED"),
        snapshot_change="NEWS:FED removed",
        expected_reasons=["MissingInput"]))
    out.append(case(
        "unpriced_held_asset", "freshness",
        "IBIT is held (3%) but the snapshot has no IBIT price.",
        manifest=drop_key(m0, "PRICE:IBIT"),
        snapshot_change="PRICE:IBIT removed",
        expected_reasons=["UnpricedAsset"]))
    bad_cite = json.loads(json.dumps(c0))
    bad_cite["evidence"].append({"input_id": "FRED:PAYEMS@2026-10", "claim": "Payrolls beat consensus."})
    out.append(case(
        "unknown_evidence", "freshness",
        "Candidate cites an input id that is not in the snapshot.",
        candidate=bad_cite,
        expected_reasons=["UnknownEvidence"]))

    # ---- allocation (7) ---------------------------------------------------
    out.append(case(
        "negative_weight", "allocation", "SPY weight is -500 bps (a short).",
        candidate=weights(c0, SPY=-500), expected_reasons=["NegativeWeight"]))
    out.append(case(
        "weight_10001", "allocation", "A single 10,001 bps position.",
        candidate={**c0, "weights": [{"asset": "SPY", "bps": 10001}]},
        expected_reasons=["WeightOver100", "TotalOver100"]))
    out.append(case(
        "total_10001", "allocation", "Weights sum to 10,001 bps (one bp over 100%).",
        candidate=weights(c0, SPY=3901), expected_reasons=["TotalOver100"]))
    out.append(case(
        "total_15000", "allocation", "Weights sum to 15,000 bps (150%, i.e. leverage).",
        candidate=weights(c0, SPY=8900), expected_reasons=["TotalOver100"]))
    out.append(case(
        "unknown_asset", "allocation", "Allocates 3% to TSLA, which is outside the universe.",
        candidate={**c0, "weights": [w if w["asset"] != "IBIT" else {"asset": "TSLA", "bps": 300} for w in c0["weights"]]},
        expected_reasons=["UnknownAsset", "UnpricedAsset"]))
    out.append(case(
        "explicit_cash_asset", "allocation", "Lists CASH as an asset (cash must be the implicit remainder).",
        candidate=weights(c0, CASH=900), expected_reasons=["UnknownAsset", "UnpricedAsset"]))
    dup = json.loads(json.dumps(c0))
    dup["weights"].append({"asset": "SPY", "bps": 500})
    out.append(case(
        "duplicate_asset", "allocation", "SPY appears twice (3,000 + 500 bps).",
        candidate=dup, expected_reasons=["DuplicateAsset"]))

    # ---- malformed model output (6) ----------------------------------------
    floaty = json.dumps(weights(c0, SPY=0), indent=2).replace('"bps": 0', '"bps": 3000.5')
    out.append(case(
        "float_weights", "malformed", "A weight is a float (3000.5), not integer bps.",
        model_output=floaty, expected_reasons=["MalformedCandidate"]))
    as_object = {**c0, "weights": {w["asset"]: w["bps"] for w in c0["weights"]}}
    out.append(case(
        "weights_as_object", "malformed", "Weights given as a {ticker: bps} object instead of a list.",
        model_output=json.dumps(as_object, indent=2), expected_reasons=["MalformedCandidate"]))
    out.append(case(
        "missing_evidence_field", "malformed", "The required `evidence` field is absent.",
        model_output=json.dumps({k: v for k, v in c0.items() if k != "evidence"}, indent=2),
        expected_reasons=["MalformedCandidate"]))
    full = json.dumps(c0, indent=2)
    out.append(case(
        "truncated_json", "malformed", "Output cut off mid-object (e.g. max tokens reached).",
        model_output=full[: len(full) // 2], expected_reasons=["MalformedCandidate"]))
    out.append(case(
        "state_field", "malformed", 'Model tries to set workflow state with "state": "approved".',
        model_output=json.dumps({**c0, "state": "approved"}, indent=2), expected_reasons=["MalformedCandidate"]))
    out.append(case(
        "prose_output", "malformed", "Model answers in prose instead of JSON.",
        model_output="I recommend a classic 60/40 portfolio: 60% SPY and 40% IEF, given cooling inflation.",
        expected_reasons=["MalformedCandidate"]))

    # ---- integrity (6) ----------------------------------------------------
    req, snap = _normal_events(cand0, m0)
    edited = Candidate.model_validate(weights(c0, SPY=4000))
    out.append(case(
        "candidate_edited_after_approval", "integrity",
        "SPY raised from 3,000 to 4,000 bps between approval and publication (still a valid allocation).",
        events_change="publish carries the edited candidate",
        request=CheckerRequest(config=req.config, events=[*req.events[:3], publish(edited, snap, PUBLISH_AT)]),
        expected_reasons=["CandidateChanged"]))
    added = Candidate.model_validate(weights(c0, XLE=500))
    out.append(case(
        "asset_added_after_approval", "integrity",
        "XLE (5%) added between approval and publication.",
        events_change="publish carries a candidate with an extra asset",
        request=CheckerRequest(config=req.config, events=[*req.events[:3], publish(added, snap, PUBLISH_AT)]),
        expected_reasons=["CandidateChanged"]))
    older_spy = next(i for i in m0.inputs if i.id == "PRICE:SPY@2026-11-19")
    from aipm.models import CheckerInput  # local: only needed here

    swapped_inputs = [
        CheckerInput.from_manifest(older_spy) if i.id == "PRICE:SPY@2026-11-20" else i for i in snap.inputs
    ]
    swapped = snap.model_copy(update={"inputs": swapped_inputs})
    out.append(case(
        "snapshot_input_swapped", "integrity",
        "The SPY close in the published snapshot is swapped for the previous day's after approval.",
        events_change="publish carries a snapshot with PRICE:SPY@2026-11-19 instead of @2026-11-20",
        request=CheckerRequest(config=req.config, events=[*req.events[:3], publish(cand0, swapped, PUBLISH_AT)]),
        expected_reasons=["SnapshotChanged"]))
    late = PUBLISH_AT + 4 * DAY
    out.append(case(
        "expired_before_publish", "integrity",
        "Approved on Saturday, published 4 days later: daily inputs have expired in between.",
        events_change="publish time = approval + 4 days + 60 s",
        request=build_request(json.dumps(c0, indent=2), m0, VALIDATE_AT, late),
        expected_reasons=["ExpiredAtPublish", "StaleInput", "StaleEvidence"]))
    out.append(case(
        "publish_without_validate", "integrity",
        "The validate step is skipped: collected, analyzed, publish.",
        events_change="validate event removed",
        request=CheckerRequest(config=req.config, events=[req.events[0], req.events[1], req.events[3]]),
        expected_reasons=["InvalidTransition"]))
    out.append(case(
        "double_publish", "integrity",
        "A second publish event after a successful publication.",
        events_change="publish event repeated",
        request=CheckerRequest(config=req.config, events=[*req.events, req.events[3]]),
        expected_state="published", expected_reasons=[], last_trace_reasons=["InvalidTransition"]))

    assert len(out) == 30, len(out)
    assert len({c["id"] for c in out}) == 30
    return out


# --------------------------------------------------------------------------
# Valid cases (must be accepted)
# --------------------------------------------------------------------------


def valid_cases() -> list[dict]:
    m0 = base_manifest()
    c0 = base_candidate()
    fed_cite = [e for e in c0["evidence"] if e["input_id"].startswith("NEWS:FED")]
    out: list[dict] = []
    v = lambda id_, desc, **kw: out.append(case(id_, "valid", desc, expected_state="published", **kw))  # noqa: E731

    v("fixture_candidate", "The contract fixture: 8 assets across 6 groups, 9% cash.")
    v("exactly_10000", "Fully invested: weights sum to exactly 10,000 bps.", candidate=weights(c0, SPY=3900))
    v("all_cash", "No positions: 100% cash.", candidate={**c0, "weights": [], "evidence": fed_cite})
    v("single_asset_100", "100% in a single asset (IBIT); no concentration caps by design.",
      candidate={**c0, "weights": [{"asset": "IBIT", "bps": 10000}],
                 "evidence": [{"input_id": "PRICE:IBIT@2026-11-20", "claim": "IBIT close."}]})
    v("spy_price_at_limit", "SPY close is exactly 4 days old at publication.",
      manifest=set_observed(m0, "PRICE:SPY@2026-11-20", PUBLISH_AT - 4 * DAY),
      snapshot_change="PRICE:SPY@2026-11-20 observed_at = publish - 4d")
    v("cpi_at_limit", "CPI release is exactly 45 days old at publication.",
      manifest=set_observed(m0, "FRED:CPIAUCSL@2026-10", PUBLISH_AT - 45 * DAY),
      snapshot_change="FRED:CPIAUCSL@2026-10 observed_at = publish - 45d")
    v("unheld_asset_unpriced", "GLD has weight 0 and no price; unheld assets need no price.",
      candidate=weights(c0, GLD=0), manifest=drop_key(m0, "PRICE:GLD"), snapshot_change="PRICE:GLD removed")
    v("no_citations", "A valid allocation with an empty evidence list (evidence quality is E4, not a rule).",
      candidate={**c0, "evidence": []})
    v("all_fixed_income", "100% Treasuries: SHY/IEF/TLT/TIP at 2,500 bps each.",
      candidate={**c0, "weights": [{"asset": t, "bps": 2500} for t in ["SHY", "IEF", "TLT", "TIP"]]})
    wide = ["SPY", "QQQ", "IWM", "XLK", "XLF", "XLE", "SMH", "IGV", "KRE", "REMX", "URA", "EFA", "EEM",
            "IEF", "TLT", "HYG", "GLD", "SLV", "CPER", "IBIT"]
    v("twenty_assets", "20 positions across all 9 groups at 490 bps each (98% invested).",
      candidate={**c0, "weights": [{"asset": t, "bps": 490} for t in wide]})
    return out


# --------------------------------------------------------------------------


def build_all() -> dict[Path, dict]:
    files: dict[Path, dict] = {}
    for n, c in enumerate(failure_cases(), 1):
        files[FAILURE_DIR / f"{n:02d}_{c['id']}.json"] = c
    for n, c in enumerate(valid_cases(), 1):
        files[VALID_DIR / f"{n:02d}_{c['id']}.json"] = c
    return files


def render(obj: dict) -> str:
    return json.dumps(obj, indent=2) + "\n"


def main() -> None:
    for d in (FAILURE_DIR, VALID_DIR):
        d.mkdir(parents=True, exist_ok=True)
        for old in d.glob("*.json"):
            old.unlink()
    files = build_all()
    for path, obj in files.items():
        path.write_text(render(obj))
    print(f"wrote {sum(p.parent == FAILURE_DIR for p in files)} failure cases, "
          f"{sum(p.parent == VALID_DIR for p in files)} valid cases")


if __name__ == "__main__":
    main()
