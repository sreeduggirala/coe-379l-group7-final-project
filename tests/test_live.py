"""The --live progress hook and LiveView: events fire in stage order, the
hook doesn't change the run, and every verdict renders."""

import io

import pytest
from fakes import SNAP, ScriptedLLM, candidate_json, needs_lean
from rich.console import Console

from aipm import controller
from aipm.live import LiveView


def _view() -> tuple[LiveView, io.StringIO]:
    buf = io.StringIO()
    return LiveView(Console(file=buf, width=100, color_system=None)), buf


@needs_lean
def test_progress_events_follow_the_stages(tmp_path):
    events: list[str] = []
    llm = ScriptedLLM([("prices__list_assets", {})], "Holding SPY.", candidate_json({"SPY": 5000}))
    res = controller.run(SNAP, sources={"prices"}, llm=llm, out_dir=tmp_path,
                         progress=lambda e, d: events.append(e))
    assert res.published
    assert events == ["servers_started", "model_start", "model_end", "tool_call", "model_start", "model_end",
                      "analysis", "model_start", "model_end", "candidate", "checking"]


@needs_lean
@pytest.mark.parametrize("weights, use_checker, expect", [
    ({"SPY": 5000, "TLT": 3000}, True, "PUBLISHED"),
    ({"SPY": 6000, "TLT": 5000}, True, "REJECTED"),
    ({"SPY": 6000, "TLT": 5000}, False, "PUBLISHED WITHOUT CHECKS"),
])
def test_live_view_renders_each_verdict(tmp_path, weights, use_checker, expect):
    view, buf = _view()
    view.start("2026-11-20", "fake", 0.7, ["prices"], use_checker)
    llm = ScriptedLLM([("prices__list_assets", {})], "ok", candidate_json(weights))
    res = controller.run(SNAP, sources={"prices"}, llm=llm, out_dir=tmp_path, use_checker=use_checker,
                         progress=view.on_event)
    view.finish(res, "reports/x.html")
    out = buf.getvalue()
    assert expect in out and "prices.list_assets()" in out and "Proposed allocation" in out
    assert view.status is None  # no spinner left running
    if expect != "PUBLISHED":
        assert "more than 100%" in out


@needs_lean
def test_live_view_renders_malformed_answer(tmp_path):
    view, buf = _view()
    llm = ScriptedLLM("ok", "not json", "still not json")
    res = controller.run(SNAP, sources={"prices"}, llm=llm, out_dir=tmp_path, progress=view.on_event)
    view.finish(res)
    out = buf.getvalue()
    assert "REJECTED" in out and "did not parse" in out and "answer 2 was not a valid allocation" in out
