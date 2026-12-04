"""Controller end to end, offline: a scripted fake model, the real MCP servers
over stdio on the synthetic tests/fixtures/snapshot_small snapshot, and the
real Lean binary (checker tests skip if it isn't built)."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from aipm import controller
from aipm.checker import checker_bin
from aipm.llm import ChatResult, LLMOutputError, parse_json_content
from aipm.models import Reason, RunResult, SnapshotManifest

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


def _run(llm, tmp_path, **kw) -> RunResult:
    kw.setdefault("sources", {"prices"})
    return controller.run(SNAP, llm=llm, out_dir=tmp_path, **kw)


@needs_lean
def test_valid_candidate_is_published_by_lean(tmp_path):
    llm = ScriptedLLM("I will hold SPY, TLT and GLD.", candidate_json({"SPY": 5000, "TLT": 3000, "GLD": 1000}))
    res = _run(llm, tmp_path, sources={"prices", "news", "macro"})
    assert res.published and res.final_state == "published" and res.reasons == []
    assert res.checker.final_state == "published"
    assert res.oracle.final_state == "published"
    assert [t.event for t in res.checker.trace] == ["collected", "analyzed", "validate", "publish"]
    assert res.publish_delay_s >= 1
    assert res.servers == ["prices", "news", "macro"]
    # default judgment time is 23:59:59 ET on the snapshot date
    assert res.now == controller.default_now("2026-11-20")
    # the run record is written and round-trips
    files = list((tmp_path / "2026-11-20").glob("*.json"))
    assert len(files) == 1
    assert RunResult.model_validate_json(files[0].read_text()) == res


@needs_lean
def test_total_over_100_is_rejected_with_reason(tmp_path):
    llm = ScriptedLLM("Going big.", candidate_json({"SPY": 6000, "TLT": 5000}))
    res = _run(llm, tmp_path)
    assert not res.published and res.final_state == "rejected"
    assert res.reasons == [Reason.TotalOver100]
    assert res.oracle.reasons == [Reason.TotalOver100]


@needs_lean
def test_unparseable_twice_is_malformed(tmp_path):
    llm = ScriptedLLM("Thinking...", "definitely not json", '{"as_of": "2026-11-20", "weights": [{"asset": "SPY", "bps": 1.5}]}')
    res = _run(llm, tmp_path)
    assert res.candidate is None and not res.published
    assert res.reasons == [Reason.MalformedCandidate]
    assert [t.event for t in res.checker.trace] == ["collected", "fail"]
    assert res.raw_output and "1.5" in res.raw_output
    assert len(res.errors) == 2
    # the retry showed the model its error
    assert "invalid" in llm.calls[-1]["messages"][-1]["content"]


def test_no_checker_baseline_publishes_invalid_but_oracle_flags_it(tmp_path, monkeypatch):
    monkeypatch.setenv("AIPM_CHECKER_BIN", str(tmp_path / "does-not-exist"))  # must not be called
    llm = ScriptedLLM("Going big.", candidate_json({"SPY": 6000, "TLT": 5000}))
    res = _run(llm, tmp_path, use_checker=False)
    assert res.published and res.final_state == "published"
    assert res.checker is None and res.checker_error is None
    assert res.oracle.final_state == "rejected" and res.oracle.reasons == [Reason.TotalOver100]


@needs_lean
def test_tool_loop_calls_mcp_servers_over_stdio(tmp_path):
    llm = ScriptedLLM(
        [("prices__list_assets", {"group": "crypto"}), ("news__get_fed_communications", {})],
        [("macro__get_macro_dashboard", {})],
        "Done researching.",
        candidate_json({"SPY": 4000, "IBIT": 300}),
    )
    res = _run(llm, tmp_path, sources={"prices", "news", "macro"})
    assert res.published, res.reasons
    called = [(t.server, t.tool) for t in res.tool_calls]
    assert called == [("prices", "list_assets"), ("news", "get_fed_communications"), ("macro", "get_macro_dashboard")]
    assert all(not t.is_error and t.input_ids for t in res.tool_calls)
    ids = {i.id for i in MANIFEST.inputs}
    assert any(i in ids for t in res.tool_calls for i in t.input_ids)
    # tool results were sent back to the model as tool messages
    tool_msgs = [m for m in llm.calls[1]["messages"] if m["role"] == "tool"]
    assert len(tool_msgs) == 2 and "input_id" in tool_msgs[0]["content"]
    assert res.llm_calls == 4 and res.usage["total_tokens"] == 60


@needs_lean
def test_sources_subset_starts_only_those_servers(tmp_path):
    llm = ScriptedLLM([("news__get_headlines", {})], "ok", candidate_json({"SPY": 1000}))
    res = _run(llm, tmp_path, sources={"prices"})
    assert res.servers == ["prices"]
    offered = {t["function"]["name"].split("__")[0] for t in llm.calls[0]["tools"]}
    assert offered == {"prices"}
    assert res.tool_calls[0].server is None and res.tool_calls[0].is_error
    assert "unknown tool" in [m for m in llm.calls[1]["messages"] if m["role"] == "tool"][0]["content"]
    assert "prices, returns" in llm.calls[0]["messages"][1]["content"]
    assert "Fed communications" not in llm.calls[0]["messages"][1]["content"]


def test_checker_error_is_a_rejection(tmp_path, monkeypatch):
    monkeypatch.setenv("AIPM_CHECKER_BIN", str(tmp_path / "missing-binary"))
    llm = ScriptedLLM("ok", candidate_json({"SPY": 5000}))
    res = _run(llm, tmp_path)
    assert not res.published and res.final_state == "rejected"
    assert res.checker is None and "not found" in res.checker_error
    assert res.oracle.final_state == "published"  # the candidate itself was fine


def test_bad_sources_and_missing_snapshot(tmp_path):
    with pytest.raises(ValueError):
        controller.run(SNAP, sources={"weather"}, llm=ScriptedLLM(), out_dir=None)
    with pytest.raises(FileNotFoundError):
        controller.resolve_snapshot("1999-01-01")
    assert controller.resolve_snapshot(SNAP) == SNAP


class GreedyLLM(ScriptedLLM):
    """Calls the biggest tool on every turn until asked for the final answer."""

    def __init__(self, final: str):
        super().__init__()
        self.final = final

    def chat(self, messages, tools=None, schema=None, thinking=False):
        self.script = [self.final] if schema is not None else [[("prices__list_assets", {})]]
        return super().chat(messages, tools=tools, schema=schema, thinking=thinking)


@needs_lean
def test_tool_loop_stops_at_context_budget(tmp_path, monkeypatch):
    """A model that keeps calling tools is cut off before the context overflows,
    and still gets to give its final answer."""
    monkeypatch.setenv("LLM_CONTEXT_TOKENS", "8000")
    llm = GreedyLLM(candidate_json({"SPY": 5000}))
    res = _run(llm, tmp_path)
    assert "tool loop stopped: context budget reached" in res.errors
    assert res.tool_calls[-1].is_error and res.tool_calls[-1].chars == len(controller.BUDGET_NOTE)
    assert len(res.tool_calls) < 8  # stopped before the round limit
    assert not any("round limit" in e for e in res.errors)
    # every request, including the final one, stayed within the configured context
    for call in llm.calls:
        assert controller._est_tokens(call["messages"]) + controller._est_tokens(call["tools"] or []) <= 8000
    assert res.published, res.reasons
