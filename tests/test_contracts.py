import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from aipm.models import (
    SCHEMAS_DIR,
    Analyzed,
    Candidate,
    CheckerConfig,
    CheckerRequest,
    CheckerResponse,
    Collected,
    Fail,
    PortfolioConfig,
    Publish,
    Reason,
    SnapshotManifest,
    Validate,
    json_schemas,
    load_portfolio_config,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _load(name: str):
    return json.loads((FIXTURES / name).read_text())


# --- schemas -----------------------------------------------------------------


def test_committed_schemas_match_models():
    """Fails if models.py changed without `uv run python -m aipm.models`."""
    for name, schema in json_schemas().items():
        committed = json.loads((SCHEMAS_DIR / f"{name}.schema.json").read_text())
        assert committed == schema, f"schemas/{name}.schema.json is stale"


# --- portfolio config --------------------------------------------------------


def test_portfolio_config_matches_proposal():
    cfg = load_portfolio_config()
    assert cfg.total_bps == 10000
    assert cfg.freshness_days["daily"] == 4
    assert cfg.freshness_days["news"] == 7
    assert cfg.freshness_days["monthly"] == 45
    assert "CASH" not in cfg.universe
    assert len(cfg.universe) == len(set(cfg.universe))


def test_universe_covers_requested_sectors():
    cfg = load_portfolio_config()
    for ticker in ["GLD", "SLV", "CPER", "DBC", "USO", "IBIT", "ETHA", "XLE", "SMH", "IGV", "REMX", "KBE", "KRE"]:
        assert ticker in cfg.universe, ticker
    assert cfg.group_of("IBIT") == "crypto"
    assert cfg.group_of("NOPE") is None


def test_config_rejects_asset_in_two_groups_or_cash():
    base = load_portfolio_config().model_dump()
    dup = json.loads(json.dumps(base))
    dup["groups"]["crypto"]["assets"]["SPY"] = "dup"
    with pytest.raises(ValidationError):
        PortfolioConfig.model_validate(dup)
    cash = json.loads(json.dumps(base))
    cash["groups"]["crypto"]["assets"]["CASH"] = "cash"
    with pytest.raises(ValidationError):
        PortfolioConfig.model_validate(cash)


def test_checker_config_converts_days_to_seconds():
    cfg = load_portfolio_config()
    c = CheckerConfig.from_portfolio(cfg)
    limits = {l.cls: l.max_age_s for l in c.limits}
    assert limits["daily"] == 4 * 86400
    assert limits["monthly"] == 45 * 86400
    assert c.universe == cfg.universe


def test_universe_tickers_are_ingested():
    from aipm.ingest.market_prices import all_tickers

    tickers = all_tickers()
    for t in load_portfolio_config().universe:
        assert t in tickers


# --- candidate ---------------------------------------------------------------


def test_valid_candidate_fixture_parses():
    c = Candidate.model_validate(_load("valid_candidate.json"))
    assert c.cash_bps() == 900


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["weights"][0].update(bps=3500.5),  # float weight
        lambda d: d["weights"][0].update(bps="3500"),  # string weight
        lambda d: d.update(state="approved"),  # model trying to set workflow state
        lambda d: d.update(as_of="20 Nov 2026"),  # bad date
        lambda d: d.pop("evidence"),  # missing field
    ],
)
def test_malformed_candidates_fail_to_parse(mutate):
    d = _load("valid_candidate.json")
    mutate(d)
    with pytest.raises(ValidationError):
        Candidate.model_validate(d)


def test_semantic_violations_still_parse_so_lean_can_reject_them():
    """Negative weights, duplicates, unknown assets, and totals over 100% are
    Lean's job, so parsing must let them through."""
    d = _load("valid_candidate.json")
    d["weights"] = [
        {"asset": "SPY", "bps": -100},
        {"asset": "SPY", "bps": 9000},
        {"asset": "TSLA", "bps": 5000},
    ]
    c = Candidate.model_validate(d)
    assert [w.asset for w in c.weights] == ["SPY", "SPY", "TSLA"]
    assert c.cash_bps() < 0


# --- snapshot manifest -------------------------------------------------------


def test_manifest_fixture_parses_and_is_utc():
    m = SnapshotManifest.model_validate(_load("snapshot_min/manifest.json"))
    assert all(i.observed_at.utcoffset().total_seconds() == 0 for i in m.inputs)


def test_naive_timestamps_rejected():
    d = _load("snapshot_min/manifest.json")
    d["inputs"][0]["observed_at"] = "2026-11-20T21:00:00"
    with pytest.raises(ValidationError):
        SnapshotManifest.model_validate(d)


# --- checker request / response ---------------------------------------------


def test_checker_requests_parse_with_expected_event_types():
    for name in ["checker_request_valid.json", "checker_request_tampered.json"]:
        req = CheckerRequest.model_validate(_load(name))
        assert [type(e) for e in req.events] == [Collected, Analyzed, Validate, Publish]


def test_checker_snapshot_selection():
    req = CheckerRequest.model_validate(_load("checker_request_valid.json"))
    cand = req.events[1].analyzed.candidate
    inputs = req.events[0].collected.snapshot.inputs
    ids = {i.id for i in inputs}
    keys = {i.key for i in inputs}
    assert "PRICE:SPY@2026-11-20" in ids
    assert "PRICE:SPY@2026-11-19" not in ids  # older observation dropped
    assert "FRED:BAMLH0A0HYM2@2026-11-19" in ids  # optional but cited
    assert set(load_portfolio_config().required_keys) <= keys
    assert {f"PRICE:{w.asset}" for w in cand.weights} <= keys  # held assets priced
    assert "PRICE:XLE" not in keys  # not held, not required


def test_tampered_request_differs_only_in_publish_candidate():
    v = _load("checker_request_valid.json")
    t = _load("checker_request_tampered.json")
    assert v["events"][:3] == t["events"][:3]
    assert v["events"][3]["publish"]["snapshot"] == t["events"][3]["publish"]["snapshot"]
    assert v["events"][3]["publish"]["candidate"] != t["events"][3]["publish"]["candidate"]


def test_events_are_externally_tagged_on_the_wire():
    req = CheckerRequest.model_validate(_load("checker_request_valid.json"))
    wire = json.loads(req.model_dump_json(by_alias=True))
    assert [list(e) for e in wire["events"]] == [["collected"], ["analyzed"], ["validate"], ["publish"]]


def test_fail_event_and_expected_responses_parse():
    req = CheckerRequest.model_validate(
        {"config": _load("checker_request_valid.json")["config"], "events": [{"fail": {"reason": "MalformedCandidate"}}]}
    )
    assert isinstance(req.events[0], Fail)
    for resp in _load("expected.json").values():
        CheckerResponse.model_validate(resp)


def test_reason_enum_is_closed():
    with pytest.raises(ValidationError):
        CheckerResponse.model_validate({"final_state": "rejected", "reasons": ["Because"], "trace": []})
    assert len(Reason) == 16
