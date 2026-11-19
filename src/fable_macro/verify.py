"""Verification pass -- build spec §8 "run loop" step 5.

A separate model call re-reads the draft against the same context bundle
used to write it and flags any numeric claim that isn't backed by the
data. "A macro letter dies on its first fabricated yield" -- build spec §8.

Calls xAI's Grok API via the `openai` package (see draft.py for why).
Structured output uses the openai SDK's `beta.chat.completions.parse()`
helper with a Pydantic model -- xAI's API supports this directly, verified
against docs.x.ai 2026-08-05.
"""

from __future__ import annotations

import os
from typing import Literal

from openai import OpenAI
from pydantic import BaseModel

MODEL = "grok-4.5"
XAI_BASE_URL = "https://api.x.ai/v1"

SYSTEM_PROMPT = """You are a fact-checker for a macro newsletter. You will be
given a context bundle (the only source of truth: data deltas, trigger
sweep, regime-state doc, headlines, prior issues) and a draft issue written
from it.

Find every specific numeric claim in the draft (a yield, a price, a
percentage, a level, a date-stamped figure) and check it against the
context bundle.

- "verified": the number appears in the context bundle and matches.
- "mismatched": the number appears in the context bundle but the draft
  states it incorrectly (wrong value, wrong direction, wrong date).
- "unsupported": the number does not appear in the context bundle at all --
  it may be fabricated, or drawn from the model's general knowledge rather
  than the actual data feed.

Be exhaustive. Every specific figure needs a verdict."""


class Finding(BaseModel):
    claim: str
    status: Literal["verified", "unsupported", "mismatched"]
    note: str


class VerificationResult(BaseModel):
    findings: list[Finding]
    overall_pass: bool


def _client() -> OpenAI:
    api_key = os.environ.get("GROK_API_KEY")
    if not api_key:
        raise RuntimeError("GROK_API_KEY is not set. Copy .env.example to .env and fill it in.")
    return OpenAI(api_key=api_key, base_url=XAI_BASE_URL)


def verify_draft(draft: str, context_markdown: str) -> dict:
    client = _client()

    completion = client.beta.chat.completions.parse(
        model=MODEL,
        # The fixed 13-section issue format (added 2026-08-06) runs
        # noticeably longer than the old freeform 3-6 section one (~11k
        # chars vs ~4k), with proportionally more numeric claims to
        # enumerate -- 4000 was enough for the old format but truncated
        # mid-response on the new one (LengthFinishReasonError at exactly
        # completion_tokens=4000). Sized well above draft_issue()'s own
        # 8000 since verify's structured JSON output (one Finding object
        # per claim) is less token-dense prose than the draft itself.
        max_tokens=16000,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    f"## Context bundle (source of truth)\n\n{context_markdown}\n\n"
                    f"## Draft to verify\n\n{draft}"
                ),
            },
        ],
        response_format=VerificationResult,
    )

    choice = completion.choices[0]
    if choice.finish_reason == "content_filter":
        raise RuntimeError("Verification pass declined by content filter")

    return choice.message.parsed.model_dump()


if __name__ == "__main__":
    import json
    import sys

    from fable_macro.context import assemble_context, render_context_markdown

    if len(sys.argv) < 2:
        print("usage: uv run python -m fable_macro.verify <draft_file.md>")
        raise SystemExit(1)

    with open(sys.argv[1]) as f:
        draft_text = f.read()

    ctx_md = render_context_markdown(assemble_context())
    result = verify_draft(draft_text, ctx_md)
    print(json.dumps(result, indent=2))
