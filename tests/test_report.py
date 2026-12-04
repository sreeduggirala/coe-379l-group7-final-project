"""Reports rendered from offline controller runs (scripted fake model, real MCP
servers, synthetic snapshot, real Lean checker; skipped if Lean isn't built)."""

import json
import re

import pytest

from aipm import controller, report
from aipm.models import RunResult
from test_controller import SNAP, ScriptedLLM, _latest, candidate_json, needs_lean

pytestmark = needs_lean


def _run(tmp_path, *script, **kw) -> RunResult:
    kw.setdefault("sources", {"prices"})
    return controller.run(SNAP, llm=ScriptedLLM(*script), out_dir=tmp_path / "runs", **kw)


def _malicious_candidate() -> str:
    return json.dumps({
        "as_of": "2026-11-20",
        "weights": [{"asset": "SPY", "bps": 5000}],
        "rationale": "<script>alert('x')</script> | pipe & ampersand",
        "evidence": [{"input_id": _latest("PRICE:SPY"), "claim": "<img src=x onerror=alert(1)> | breaks tables"}],
    })


def _sections(html: str) -> set[str]:
    return set(re.findall(r'<h2 id="([a-z]+)"', html))


def test_published_report_has_all_sections(tmp_path):
    run = _run(tmp_path, "ok", candidate_json({"SPY": 5000, "TLT": 3000, "GLD": 1000}),
               sources={"prices", "news", "macro"})
    assert run.published
    paths = report.render_run(run, tmp_path / "reports")
    html, md = paths["html"].read_text(), paths["md"].read_text()

    assert _sections(html) >= {"landscape", "alloc", "evidence", "trace", "coverage"}
    assert 'class="badge ok">Published<' in html
    assert "Synthetic test data" in html and "Synthetic test data" in md
    # allocation grouped by asset class, with cash remainder 10%
    assert "US broad equity" in html and "Fixed income" in html and "Commodities" in html
    assert "1,000" in html and "10.00%" in html
    assert '<svg role="img"' in html and "<title>CASH: 10.00%</title>" in html
    # evidence rows link to the snapshot sources and show age at judgment time
    assert _latest("PRICE:SPY") in html and "Age is measured" in html
    assert "## Market landscape" in md and "## Allocation" in md and "| **Cash (remainder)** |" in md
    assert "Latency" in html and "Model calls" in html


def test_rejected_report_shows_no_approved_weights(tmp_path):
    run = _run(tmp_path, "Going big.", candidate_json({"SPY": 6000, "TLT": 5000}))
    assert not run.published
    paths = report.render_run(run, tmp_path / "reports")
    html, md = paths["html"].read_text(), paths["md"].read_text()

    assert "Rejected – nothing was published" in html
    assert "<code>TotalOver100</code>" in html
    assert {"landscape", "alloc", "evidence"}.isdisjoint(_sections(html))
    assert "<svg" not in html
    # the candidate appears only inside the collapsed, labelled block
    details = html[html.index("<details>"):html.index("</details>")]
    assert "Rejected candidate (not published)" in details
    assert "SPY" in details and "6,000" in details
    assert "6,000" not in html.replace(details, "")
    assert "## Allocation" not in md and "Rejected candidate (not published)" in md


def test_model_text_is_escaped(tmp_path):
    run = _run(tmp_path, "ok", _malicious_candidate())
    assert run.published
    paths = report.render_run(run, tmp_path / "reports")
    html, md = paths["html"].read_text(), paths["md"].read_text()
    assert "<script>" not in html and "<img" not in html
    assert "&lt;script&gt;" in html and "&lt;img" in html
    assert "<script>" not in md and "<img" not in md
    assert "\\| breaks tables" in md  # pipes in table cells are escaped


def test_malformed_output_is_shown_escaped_and_unpublished(tmp_path):
    run = _run(tmp_path, "ok", "<b>not json</b>", "<b>still not json</b>")
    html = report.render_run(run, tmp_path / "reports")["html"].read_text()
    assert "<code>MalformedCandidate</code>" in html
    assert "Raw model output (not published)" in html
    assert "&lt;b&gt;still not json&lt;/b&gt;" in html and "<b>still" not in html


def test_baseline_invalid_publication_is_flagged(tmp_path, monkeypatch):
    monkeypatch.setenv("AIPM_CHECKER_BIN", str(tmp_path / "unused"))
    run = _run(tmp_path, "ok", candidate_json({"SPY": 6000, "TLT": 5000}), use_checker=False)
    html = report.render_run(run, tmp_path / "reports")["html"].read_text()
    assert "Published without checker" in html
    assert "Invalid publication (baseline without checker)" in html
    assert "<code>TotalOver100</code>" in html
    assert "Python oracle (not enforced)" in html


def test_index_lists_runs_newest_first_and_cli_renders_all(tmp_path):
    good = _run(tmp_path, "ok", candidate_json({"SPY": 5000}))
    bad = _run(tmp_path, "ok", candidate_json({"SPY": 6000, "TLT": 5000}))
    out = tmp_path / "reports"
    assert report.main(["--all", str(tmp_path / "runs"), "--out", str(out)]) == 0
    index = (out / "index.html").read_text()
    rows = json.loads((out / "index.json").read_text())
    assert {r["run_id"] for r in rows} == {good.run_id, bad.run_id}
    assert rows[0]["run_id"] == bad.run_id  # created later -> listed first
    assert f'href="2026-11-20/{good.run_id}.html"' in index and f'href="2026-11-20/{bad.run_id}.html"' in index
    assert "50.00%" in index  # cash of the published run
    assert (out / "2026-11-20" / f"{good.run_id}.html").exists()
    # rendering one run again upserts, it doesn't duplicate
    report.main([str(tmp_path / "runs" / "2026-11-20" / f"{good.run_id}.json"), "--out", str(out)])
    assert len(json.loads((out / "index.json").read_text())) == 2
