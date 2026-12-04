#!/usr/bin/env python3
"""Smoke-test whatever endpoint LLM_BASE_URL / LLM_MODEL / LLM_API_KEY point to.

    uv run python scripts/llm_smoke.py

1. Tool-call round trip: the model must call `get_latest_close`, receive the
   result, and answer in text.
2. Structured output: the model must return a `Candidate` (schemas/
   candidate.schema.json) for the fixture snapshot, which must validate with
   aipm.models.Candidate. Semantic validity is NOT checked here; that is the
   Lean checker's job.

Exits non-zero on any failure. Against a cold Modal deployment the first call
can take a few minutes while weights load.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from pydantic import ValidationError

from aipm.llm import (
    LLMSettings,
    assistant_message,
    chat,
    get_client,
    tool_arguments,
    tool_message,
)
from aipm.models import Candidate, SnapshotManifest, load_portfolio_config

ROOT = Path(__file__).parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "snapshot_min" / "manifest.json"

FAKE_CLOSES = {"SPY": 612.34, "TLT": 88.10, "GLD": 241.75}

PRICE_TOOL = {
    "type": "function",
    "function": {
        "name": "get_latest_close",
        "description": "Latest daily closing price for a ticker.",
        "parameters": {
            "type": "object",
            "properties": {"ticker": {"type": "string", "description": "e.g. SPY"}},
            "required": ["ticker"],
        },
    },
}


def tool_round_trip(client, settings) -> None:
    messages = [{"role": "user", "content": "What was SPY's latest close? Use the tool."}]
    first = chat(messages, tools=[PRICE_TOOL], client=client, settings=settings, temperature=0)
    print(f"  tool call turn: {first.latency_ms:.0f} ms, finish={first.finish_reason}, usage={first.usage}")
    if not first.tool_calls:
        raise SystemExit(f"FAIL: expected a tool call, got content={first.content!r}")
    messages.append(assistant_message(first))
    for tc in first.tool_calls:
        args = tool_arguments(tc)
        ticker = str(args.get("ticker", "")).upper()
        messages.append(tool_message(tc.id, {"ticker": ticker, "close": FAKE_CLOSES.get(ticker)}))
    second = chat(messages, tools=[PRICE_TOOL], client=client, settings=settings, temperature=0)
    print(f"  answer turn:    {second.latency_ms:.0f} ms -> {second.content!r}")
    if not second.content or "612" not in second.content:
        raise SystemExit("FAIL: final answer does not use the tool result (612.34)")


def structured_candidate(client, settings) -> None:
    manifest = SnapshotManifest.model_validate_json(FIXTURE.read_text())
    cfg = load_portfolio_config()
    inputs = "\n".join(f"- {i.id} ({i.key}, observed {i.observed_at:%Y-%m-%d})" for i in manifest.inputs)
    messages = [
        {
            "role": "system",
            "content": (
                "You propose a daily portfolio allocation. Weights are integer basis points "
                "(10000 = 100%); anything unallocated is cash. Only use these assets: "
                + ", ".join(cfg.universe)
                + ". Cite evidence only by input_id from the list provided."
            ),
        },
        {
            "role": "user",
            "content": f"As of {manifest.as_of}, these inputs are available:\n{inputs}\n\n"
            "Return a Candidate with 3-6 positions and 2-4 evidence items.",
        },
    ]
    res = chat(messages, schema=Candidate, client=client, settings=settings, temperature=0)
    print(f"  candidate call: {res.latency_ms:.0f} ms, usage={res.usage}")
    try:
        cand = Candidate.model_validate(res.parsed)
    except ValidationError as e:
        raise SystemExit(f"FAIL: reply does not validate as Candidate:\n{e}\n{json.dumps(res.parsed, indent=2)}")
    print(f"  weights: {[(w.asset, w.bps) for w in cand.weights]}, cash={cand.cash_bps()} bps")
    print(f"  evidence: {[e.input_id for e in cand.evidence]}")


def main() -> int:
    settings = LLMSettings.from_env()
    print(f"endpoint {settings.base_url}  model {settings.model}")
    client = get_client(settings)
    print("1. tool-call round trip")
    tool_round_trip(client, settings)
    print("2. structured Candidate output")
    structured_candidate(client, settings)
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
