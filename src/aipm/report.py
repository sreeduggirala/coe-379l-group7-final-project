"""Daily reports (PR 11): render a controller RunResult as Markdown and HTML.

    uv run python -m aipm.report runs/<as_of>/<run_id>.json   # one run (+ index)
    uv run python -m aipm.report --all runs/                  # every run (+ index)

Each run becomes reports/<as_of>/<run_id>.{html,md}. reports/index.json is
upserted with one row per rendered run, and reports/index.html is rebuilt
from it (newest first).

What a report shows depends on the outcome:
- published: market landscape (the model's rationale), the allocation by
  asset class with a bar chart, cash, the evidence it cited (with source,
  observation time and age at judgment time), and the checker trace.
- rejected: a rejection panel with the reasons. The candidate, if any, is
  shown only inside a collapsed block labelled "not published", never as
  an allocation; unparseable model output is shown the same way.
- no-checker baseline (evaluation only): published without Lean, flagged
  as such, with the Python oracle's verdict alongside.

All model text (rationale, claims, raw output) is untrusted: HTML output is
autoescaped by Jinja, and Markdown output escapes `<`, `>` and table pipes.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from aipm.config import REPO_ROOT
from aipm.models import (
    PortfolioConfig,
    Reason,
    RunResult,
    SnapshotManifest,
    load_portfolio_config,
)

REPORTS_DIR = REPO_ROOT / "reports"
TEMPLATES_DIR = Path(__file__).parent / "templates"
MAX_RAW_CHARS = 4000

REASON_TEXT: dict[Reason, str] = {
    Reason.MissingInput: "A required input (benchmark price, core macro series, or a Fed headline) is missing.",
    Reason.StaleInput: "An input is older than its freshness limit.",
    Reason.FutureTimestamp: "An input is timestamped after the judgment time.",
    Reason.UnknownAsset: "The allocation holds an asset outside the universe.",
    Reason.DuplicateAsset: "The same asset appears more than once.",
    Reason.NegativeWeight: "A weight is negative.",
    Reason.WeightOver100: "A single weight exceeds 100%.",
    Reason.TotalOver100: "Weights sum to more than 100%.",
    Reason.UnpricedAsset: "A held asset has no price in the snapshot.",
    Reason.UnknownEvidence: "A citation does not match any input in the snapshot.",
    Reason.StaleEvidence: "A cited input is older than its freshness limit.",
    Reason.MalformedCandidate: "The model's output did not parse as an allocation.",
    Reason.CandidateChanged: "The candidate changed after approval.",
    Reason.SnapshotChanged: "The data snapshot changed after approval.",
    Reason.ExpiredAtPublish: "Valid at approval, but no longer valid at publication time.",
    Reason.InvalidTransition: "An event arrived out of order.",
}


# --------------------------------------------------------------------------
# View model
# --------------------------------------------------------------------------


@dataclass
class Holding:
    asset: str
    name: str
    bps: int

    @property
    def pct(self) -> float:
        return self.bps / 100


def _fmt_ts(ts: datetime | int | None) -> str:
    if ts is None:
        return "–"
    if isinstance(ts, int):
        ts = datetime.fromtimestamp(ts, tz=timezone.utc)
    return ts.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _fmt_age(seconds: float) -> str:
    if seconds < 0:
        return f"{_fmt_age(-seconds)} in the future"
    if seconds < 86400:
        return f"{seconds / 3600:.1f} h"
    return f"{seconds / 86400:.1f} d"


def load_manifest(run: RunResult) -> SnapshotManifest | None:
    p = Path(run.snapshot_dir) / "manifest.json"
    if not p.exists():
        return None
    return SnapshotManifest.model_validate_json(p.read_text())


def group_label(gname: str) -> str:
    """`us_broad_equity` -> `US broad equity`."""
    words = ["US" if w == "us" else w for w in gname.split("_")]
    text = " ".join(words)
    return text[:1].upper() + text[1:]


def _groups(run: RunResult, cfg: PortfolioConfig) -> list[dict]:
    """Candidate weights grouped by asset class, in portfolio.yaml order."""
    if run.candidate is None:
        return []
    out: list[dict] = []
    placed: set[int] = set()
    for gname, g in cfg.groups.items():
        rows = []
        for i, w in enumerate(run.candidate.weights):
            if w.asset in g.assets:
                rows.append(Holding(w.asset, g.assets[w.asset], w.bps))
                placed.add(i)
        if rows:
            out.append({"name": group_label(gname), "holdings": rows, "bps": sum(h.bps for h in rows)})
    stray = [Holding(w.asset, "not in the universe", w.bps)
             for i, w in enumerate(run.candidate.weights) if i not in placed]
    if stray:
        out.append({"name": "Unknown assets", "holdings": stray, "bps": sum(h.bps for h in stray)})
    return out


def _chart(groups: list[dict], cash_bps: int, total_bps: int) -> dict:
    """Horizontal bar chart geometry; rendered as inline SVG by the template."""
    bars = [h for g in groups for h in g["holdings"]]
    rows = [{"label": h.asset, "bps": h.bps, "cash": False} for h in bars]
    rows.append({"label": "CASH", "bps": cash_bps, "cash": True})
    label_w, bar_w, row_h, gap = 64, 420, 18, 6
    for i, r in enumerate(rows):
        r["y"] = i * (row_h + gap)
        r["w"] = max(0.0, min(1.0, r["bps"] / total_bps)) * bar_w
        r["pct"] = r["bps"] / 100
    return {"rows": rows, "label_w": label_w, "bar_w": bar_w, "row_h": row_h,
            "height": len(rows) * (row_h + gap), "width": label_w + bar_w + 70}


def _evidence(run: RunResult, manifest: SnapshotManifest | None) -> list[dict]:
    if run.candidate is None:
        return []
    by_id = {i.id: i for i in manifest.inputs} if manifest else {}
    rows = []
    for e in run.candidate.evidence:
        m = by_id.get(e.input_id)
        rows.append({
            "input_id": e.input_id,
            "claim": e.claim,
            "found": m is not None,
            "source": m.source if m else None,
            "observed_at": _fmt_ts(m.observed_at) if m else "–",
            "age": _fmt_age(run.now - m.observed_at.timestamp()) if m else "–",
            "source_url": m.source_url if m and m.source_url.startswith(("https://", "http://")) else None,
        })
    return rows


def _status(run: RunResult) -> dict:
    if run.published and run.use_checker:
        return {"label": "Published", "kind": "ok", "detail": "Approved by the Lean checker."}
    if run.published:
        bad = run.oracle is not None and run.oracle.final_state != "published"
        return {"label": "Published without checker", "kind": "warn" if bad else "neutral",
                "detail": "Evaluation baseline: published without the Lean checker."
                          + (" The oracle says this publication violates the rules." if bad else "")}
    return {"label": "Rejected", "kind": "bad", "detail": "Nothing was published for this day."}


def build_context(run: RunResult, manifest: SnapshotManifest | None = None,
                  cfg: PortfolioConfig | None = None) -> dict[str, Any]:
    cfg = cfg or load_portfolio_config()
    manifest = manifest if manifest is not None else load_manifest(run)
    groups = _groups(run, cfg)
    invested = sum(g["bps"] for g in groups)
    cash = cfg.total_bps - invested
    notes = manifest.coverage_notes if manifest else []
    trace_src = run.checker or run.oracle
    raw = run.raw_output or ""
    return {
        "run": run,
        "status": _status(run),
        "synthetic": any("SYNTHETIC" in n.upper() for n in notes),
        "coverage_notes": notes,
        "snapshot_missing": manifest is None,
        "judged_at": _fmt_ts(run.now),
        "created_at": _fmt_ts(run.created_at),
        "groups": groups,
        "n_assets": sum(len(g["holdings"]) for g in groups),
        "invested_bps": invested,
        "cash_bps": cash,
        "chart": _chart(groups, cash, cfg.total_bps) if groups or run.candidate else None,
        "evidence": _evidence(run, manifest),
        "reasons": [{"code": r.value, "text": REASON_TEXT.get(r, "")} for r in run.reasons],
        "trace": trace_src.trace if trace_src else [],
        "trace_label": "Lean checker" if run.checker else ("Python oracle (not enforced)" if run.oracle else None),
        "oracle_reasons": [r.value for r in run.oracle.reasons] if run.oracle else [],
        "raw_output": raw[:MAX_RAW_CHARS],
        "raw_truncated": len(raw) > MAX_RAW_CHARS,
        "tool_summary": _tool_summary(run),
    }


def _tool_summary(run: RunResult) -> list[dict]:
    counts: dict[tuple[str, str], int] = {}
    for t in run.tool_calls:
        k = (t.server or "unknown", t.tool)
        counts[k] = counts.get(k, 0) + 1
    return [{"server": s, "tool": t, "n": n} for (s, t), n in counts.items()]


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------


def _md_escape(value: Any) -> str:
    """Escape untrusted text for Markdown (and any HTML a viewer may render)."""
    s = "" if value is None else str(value)
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
             .replace("|", "\\|").replace("\r", " ").replace("\n", " "))


def _md_block(value: Any) -> str:
    """Escape untrusted multi-line text for a Markdown paragraph."""
    s = "" if value is None else str(value)
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _env(autoescape: bool) -> Environment:
    env = Environment(
        loader=FileSystemLoader(TEMPLATES_DIR),
        autoescape=select_autoescape(["html", "j2.html"]) if autoescape else False,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    env.filters["md"] = _md_escape
    env.filters["mdblock"] = _md_block
    env.filters["bps"] = lambda v: f"{int(v):,}"
    env.filters["pct"] = lambda v: f"{v:.2f}%"
    env.filters["ms"] = lambda v: f"{v:,.0f} ms"
    return env


def render_html(ctx: dict[str, Any]) -> str:
    return _env(True).get_template("report.html").render(**ctx)


def render_md(ctx: dict[str, Any]) -> str:
    return _env(False).get_template("report.md.j2").render(**ctx)


def index_row(run: RunResult, ctx: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    return {
        "run_id": run.run_id,
        "as_of": run.as_of,
        "created_at": run.created_at.isoformat(),
        "state": ctx["status"]["label"],
        "kind": ctx["status"]["kind"],
        "n_assets": ctx["n_assets"] if run.published else None,
        "cash_pct": ctx["cash_bps"] / 100 if run.published else None,
        "reasons": [r.value for r in run.reasons],
        "synthetic": ctx["synthetic"],
        "href": f"{run.as_of}/{run.run_id}.html",
    }


def write_index(out_dir: Path, rows: list[dict[str, Any]] | None = None) -> Path:
    """Upsert `rows` into <out_dir>/index.json and rebuild index.html."""
    out_dir.mkdir(parents=True, exist_ok=True)
    idx_json = out_dir / "index.json"
    existing = json.loads(idx_json.read_text()) if idx_json.exists() else []
    by_id = {r["run_id"]: r for r in existing}
    for r in rows or []:
        by_id[r["run_id"]] = r
    merged = sorted(by_id.values(), key=lambda r: (r["as_of"], r["created_at"]), reverse=True)
    idx_json.write_text(json.dumps(merged, indent=2) + "\n")
    html = _env(True).get_template("index.html").render(rows=merged,
                                                        synthetic=any(r.get("synthetic") for r in merged))
    (out_dir / "index.html").write_text(html)
    return out_dir / "index.html"


def render_run(run: RunResult | str | Path, out_dir: str | Path = REPORTS_DIR,
               manifest: SnapshotManifest | None = None, update_index: bool = True) -> dict[str, Path]:
    """Render one run to <out_dir>/<as_of>/<run_id>.{html,md}; optionally update the index."""
    if not isinstance(run, RunResult):
        run = RunResult.model_validate_json(Path(run).read_text())
    out_dir = Path(out_dir)
    ctx = build_context(run, manifest)
    day = out_dir / run.as_of
    day.mkdir(parents=True, exist_ok=True)
    paths = {"html": day / f"{run.run_id}.html", "md": day / f"{run.run_id}.md"}
    paths["html"].write_text(render_html(ctx))
    paths["md"].write_text(render_md(ctx))
    if update_index:
        paths["index"] = write_index(out_dir, [index_row(run, ctx, out_dir)])
    return paths


def render_all(runs_dir: str | Path, out_dir: str | Path = REPORTS_DIR) -> list[dict[str, Path]]:
    out_dir = Path(out_dir)
    results, rows = [], []
    for p in sorted(Path(runs_dir).glob("*/*.json")):
        run = RunResult.model_validate_json(p.read_text())
        ctx = build_context(run)
        results.append(render_run(run, out_dir, update_index=False))
        rows.append(index_row(run, ctx, out_dir))
    write_index(out_dir, rows)
    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Render controller runs as daily reports.")
    tgt = ap.add_mutually_exclusive_group(required=True)
    tgt.add_argument("run", nargs="?", help="a RunResult JSON file (runs/<as_of>/<run_id>.json)")
    tgt.add_argument("--all", metavar="RUNS_DIR", help="render every runs/<as_of>/*.json")
    ap.add_argument("--out", default=str(REPORTS_DIR), help="reports directory (default: reports/)")
    args = ap.parse_args(argv)
    if args.all:
        done = render_all(args.all, args.out)
        print(f"rendered {len(done)} run(s); index: {Path(args.out) / 'index.html'}")
    else:
        paths = render_run(args.run, args.out)
        print(paths["html"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
