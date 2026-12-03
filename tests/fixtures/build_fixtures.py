"""Regenerate the contract fixtures: `uv run python tests/fixtures/build_fixtures.py`.

Writes, next to this file:
  snapshot_min/manifest.json      minimal snapshot as of Fri 2026-11-20
  valid_candidate.json            9,100 bps across 8 assets / 6 groups, 900 cash
  checker_request_valid.json      normal path; Lean must return published
  checker_request_tampered.json   candidate edited after approval; Lean must
                                  return rejected [CandidateChanged]
  expected.json                   expected CheckerResponse per request

Timestamps are plausible release times, not real data. Real snapshots come
from aipm.snapshot (PR 7).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from aipm.models import (
    Candidate,
    CheckerConfig,
    CheckerRequest,
    CheckerSnapshot,
    ManifestInput,
    SnapshotManifest,
    analyzed,
    collected,
    load_portfolio_config,
    publish,
    validate,
)

HERE = Path(__file__).parent


def _utc(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


def _input(id_, key, cls, observed_at, source, url, period=None) -> ManifestInput:
    return ManifestInput(
        id=id_,
        key=key,
        cls=cls,
        observed_at=_utc(observed_at),
        source=source,
        source_url=url,
        sha256=hashlib.sha256(id_.encode()).hexdigest(),
        period=period,
    )


def build_manifest() -> SnapshotManifest:
    yf = "https://finance.yahoo.com/quote/{}/history"
    fred = "https://fred.stlouisfed.org/series/{}"
    inputs = []
    for t in load_portfolio_config().universe:
        inputs.append(_input(f"PRICE:{t}@2026-11-20", f"PRICE:{t}", "daily", "2026-11-20T21:00:00", "market_prices", yf.format(t)))
    # An older observation of SPY: from_manifest must pick the 11-20 one.
    inputs.append(_input("PRICE:SPY@2026-11-19", "PRICE:SPY", "daily", "2026-11-19T21:00:00", "market_prices", yf.format("SPY")))
    inputs += [
        _input("FRED:DGS10@2026-11-19", "FRED:DGS10", "daily", "2026-11-20T20:15:00", "fred", fred.format("DGS10"), "2026-11-19"),
        _input("FRED:DFF@2026-11-19", "FRED:DFF", "daily", "2026-11-20T13:00:00", "fred", fred.format("DFF"), "2026-11-19"),
        _input("FRED:CPIAUCSL@2026-10", "FRED:CPIAUCSL", "monthly", "2026-11-12T13:30:00", "fred", fred.format("CPIAUCSL"), "2026-10"),
        _input("FRED:UNRATE@2026-10", "FRED:UNRATE", "monthly", "2026-11-06T13:30:00", "fred", fred.format("UNRATE"), "2026-10"),
        _input("FRED:BAMLH0A0HYM2@2026-11-19", "FRED:BAMLH0A0HYM2", "daily", "2026-11-20T14:00:00", "fred", fred.format("BAMLH0A0HYM2"), "2026-11-19"),
        _input("NEWS:FED:3f9a1c0e7b21", "NEWS:FED", "news", "2026-11-19T19:00:00", "rss_wires", "https://www.federalreserve.gov/newsevents/pressreleases.htm"),
    ]
    return SnapshotManifest(
        snapshot_id="2026-11-20-fixture",
        as_of="2026-11-20",
        created_at=_utc("2026-11-21T11:00:00"),
        mode="as_of",
        coverage_notes=["Fixture: hand-written, not real data."],
        inputs=inputs,
    )


def build_candidate() -> Candidate:
    return Candidate.model_validate(
        {
            "as_of": "2026-11-20",
            "weights": [
                {"asset": "SPY", "bps": 3000},
                {"asset": "SMH", "bps": 800},
                {"asset": "IGV", "bps": 500},
                {"asset": "XLF", "bps": 700},
                {"asset": "IEF", "bps": 2000},
                {"asset": "TLT", "bps": 800},
                {"asset": "GLD", "bps": 1000},
                {"asset": "IBIT", "bps": 300},
            ],
            "rationale": "Fixture rationale: core equity with semis/software tilt, duration hedge, gold, small BTC, 9% cash.",
            "evidence": [
                {"input_id": "PRICE:SPY@2026-11-20", "claim": "SPY closed at the fixture level."},
                {"input_id": "FRED:CPIAUCSL@2026-10", "claim": "October CPI release."},
                {"input_id": "FRED:BAMLH0A0HYM2@2026-11-19", "claim": "High-yield spreads are tight."},
                {"input_id": "NEWS:FED:3f9a1c0e7b21", "claim": "Fed press release."},
            ],
        }
    )


VALIDATE_AT = int(_utc("2026-11-21T12:00:00").timestamp())
PUBLISH_AT = VALIDATE_AT + 60


def main() -> None:
    cfg = load_portfolio_config()
    manifest = build_manifest()
    cand = build_candidate()
    snap = CheckerSnapshot.from_manifest(manifest, cfg.required_keys, cand)
    checker_cfg = CheckerConfig.from_portfolio(cfg)

    tampered = cand.model_copy(deep=True)
    tampered.weights[0].bps = 4000  # SPY 3000 -> 4000 after approval (still a valid allocation)

    valid_req = CheckerRequest(
        config=checker_cfg,
        events=[collected(snap), analyzed(cand), validate(VALIDATE_AT), publish(cand, snap, PUBLISH_AT)],
    )
    tampered_req = CheckerRequest(
        config=checker_cfg,
        events=[collected(snap), analyzed(cand), validate(VALIDATE_AT), publish(tampered, snap, PUBLISH_AT)],
    )
    expected = {
        "checker_request_valid.json": {
            "final_state": "published",
            "reasons": [],
            "trace": [
                {"event": "collected", "state": "analyzing", "reasons": []},
                {"event": "analyzed", "state": "validating", "reasons": []},
                {"event": "validate", "state": "approved", "reasons": []},
                {"event": "publish", "state": "published", "reasons": []},
            ],
        },
        "checker_request_tampered.json": {
            "final_state": "rejected",
            "reasons": ["CandidateChanged"],
            "trace": [
                {"event": "collected", "state": "analyzing", "reasons": []},
                {"event": "analyzed", "state": "validating", "reasons": []},
                {"event": "validate", "state": "approved", "reasons": []},
                {"event": "publish", "state": "rejected", "reasons": ["CandidateChanged"]},
            ],
        },
    }

    def dump(path: Path, obj) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = obj.model_dump(mode="json", by_alias=True) if hasattr(obj, "model_dump") else obj
        path.write_text(json.dumps(data, indent=2) + "\n")

    dump(HERE / "snapshot_min" / "manifest.json", manifest)
    dump(HERE / "valid_candidate.json", cand)
    dump(HERE / "checker_request_valid.json", valid_req)
    dump(HERE / "checker_request_tampered.json", tampered_req)
    dump(HERE / "expected.json", expected)


if __name__ == "__main__":
    main()
