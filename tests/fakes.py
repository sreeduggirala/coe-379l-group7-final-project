"""Shared test doubles: a scripted fake model and synthetic candidates for
the tests/fixtures/snapshot_small snapshot (used by the controller and
evaluation tests). Imported as `fakes` (pytest puts tests/ on sys.path)."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from aipm.checker import checker_bin
from aipm.llm import ChatResult, parse_json_content
from aipm.models import SnapshotManifest

SNAP = Path(__file__).parent / "fixtures" / "snapshot_small" / "2026-11-20"
MANIFEST = SnapshotManifest.model_validate_json((SNAP / "manifest.json").read_text())
needs_lean = pytest.mark.skipif(not checker_bin().exists(), reason="Lean checker not built")


def _latest(key: str) -> str:
    return max((i for i in MANIFEST.inputs if i.key == key), key=lambda i: i.observed_at).id


def candidate_json(weights: dict[str, int]) -> str:
    return json.dumps({
        "as_of": "2026-11-20",
        "weights": [{"asset": a, "bps": b} for a, b in weights.items()],
        "rationale": "Synthetic test candidate.",
        "evidence": [
            {"input_id": _latest("PRICE:SPY"), "claim": "SPY close."},
            {"input_id": _latest("FRED:CPIAUCSL"), "claim": "Latest CPI release."},
            {"input_id": _latest("NEWS:FED"), "claim": "Latest Fed communication (reported news)."},
        ],
    })


def _tool_call(i: int, name: str, args: dict) -> SimpleNamespace:
    return SimpleNamespace(id=f"call_{i}", type="function",
                           function=SimpleNamespace(name=name, arguments=json.dumps(args)))


class ScriptedLLM:
    """Plays back a script. Each item is either a list of (tool_name, args)
    tool calls or a reply string. Schema calls behave like aipm.llm.chat: a
    non-JSON reply raises LLMOutputError."""

    model = "scripted-fake"

    def __init__(self, *script):
        self.script = list(script)
        self.calls: list[dict] = []

    def chat(self, messages, tools=None, schema=None, thinking=False):
        self.calls.append({"messages": [dict(m) for m in messages], "tools": tools, "schema": schema})
        step = self.script.pop(0)
        if isinstance(step, list):
            tcs = [_tool_call(i, n, a) for i, (n, a) in enumerate(step)]
            msg = SimpleNamespace(content="", tool_calls=tcs)
            return ChatResult(message=msg, content="", parsed=None, tool_calls=tcs, model=self.model,
                              usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})
        msg = SimpleNamespace(content=step, tool_calls=None)
        parsed = parse_json_content(step) if schema is not None else None  # raises LLMOutputError
        return ChatResult(message=msg, content=step, parsed=parsed, tool_calls=[], model=self.model,
                          usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})
