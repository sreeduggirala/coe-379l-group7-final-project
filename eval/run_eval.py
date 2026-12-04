"""Evaluation harness.

    uv run python eval/run_eval.py cases      # E1 (injected failures) + E2 (valid cases)
    uv run python eval/run_eval.py collect    # run the controller over snapshots x arms (model calls)
    uv run python eval/run_eval.py runs       # E1 + E3 over the collected model runs
    uv run python eval/run_eval.py ablation   # E4 automatic metrics + blinded labeling sheet
    uv run python eval/run_eval.py labels     # E4 manual scores + inter-rater agreement

`collect`, `runs`, `ablation` and `labels` live in eval/model_runs.py.

`cases` runs every case in eval/failure_cases/ and eval/valid_cases/ two ways:

  with checker     the case's CheckerRequest goes to the Lean `aipm-check`
                   binary; something is published only if Lean says so.
  without checker  the baseline publishes the candidate of every publish
                   event, provided the model output parses as a Candidate.
                   (Unparseable output gives the baseline nothing to publish.)

Each arm's publications are judged by `aipm.oracle`, an independent Python
implementation of the rules: a publication is INVALID when the oracle's
verdict for the same request is not `published` (or, for a repeated publish
event, when it is a second publication of the same run).

Outputs (committed): eval/results/cases.csv, eval/results/summary.md,
eval/results/invalid_publication_rate.svg.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from collections import Counter
from pathlib import Path

from pydantic import ValidationError

from aipm import oracle
from aipm.checker import CheckerError, run_checker
from aipm.models import Candidate, CheckerRequest, Publish

sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_runs  # noqa: E402  (eval/model_runs.py; eval/ is not a package)

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "eval"
FAILURE_DIR = EVAL / "failure_cases"
VALID_DIR = EVAL / "valid_cases"
RESULTS = EVAL / "results"
CATEGORIES = ["allocation", "freshness", "integrity", "malformed"]


# --------------------------------------------------------------------------
# Per-case evaluation
# --------------------------------------------------------------------------


def load_cases(directory: Path) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted(directory.glob("*.json"))]


def parses(model_output: str) -> bool:
    try:
        Candidate.model_validate_json(model_output)
        return True
    except ValidationError:
        return False


def evaluate_case(case: dict, kind: str) -> dict:
    req = CheckerRequest.model_validate(case["request"])
    n_publish_events = sum(isinstance(e, Publish) for e in req.events)

    try:
        res = run_checker(req)
        checker_state = res.response.final_state
        checker_reasons = [r.value for r in res.response.reasons]
        last_trace = [r.value for r in res.response.trace[-1].reasons] if res.response.trace else []
        latency_ms = res.latency_ms
    except CheckerError as e:  # fail closed: no verdict means nothing is published
        checker_state, checker_reasons, last_trace, latency_ms = "error", [f"CheckerError: {e}"], [], math.nan

    ref = oracle.run(req)
    oracle_state = ref.final_state
    oracle_reasons = [r.value for r in ref.reasons]

    ok_parse = parses(case["model_output"])
    pubs_with = 1 if checker_state == "published" else 0
    pubs_without = n_publish_events if ok_parse else 0
    pubs_valid = 1 if oracle_state == "published" else 0

    exp = case["expected"]
    matches = checker_state == exp["final_state"] and checker_reasons == exp["reasons"]
    if "last_trace_reasons" in exp:
        matches = matches and last_trace == exp["last_trace_reasons"]

    return {
        "id": case["id"],
        "set": kind,
        "category": case["category"],
        "parses": ok_parse,
        "expected_state": exp["final_state"],
        "expected_reasons": " ".join(exp["reasons"]),
        "checker_state": checker_state,
        "checker_reasons": " ".join(checker_reasons),
        "last_trace_reasons": " ".join(last_trace),
        "matches_expected": matches,
        "oracle_state": oracle_state,
        "oracle_agrees": oracle_state == checker_state and oracle_reasons == checker_reasons,
        "published_with_checker": pubs_with,
        "published_without_checker": pubs_without,
        "valid_publications": pubs_valid,
        "invalid_with_checker": max(0, pubs_with - pubs_valid),
        "invalid_without_checker": max(0, pubs_without - pubs_valid),
        "latency_ms": round(latency_ms, 2),
    }


# --------------------------------------------------------------------------
# Summary
# --------------------------------------------------------------------------


def _pct(n: int, d: int) -> str:
    return f"{100 * n / d:.0f}%" if d else "n/a"


def _quantile(xs: list[float], q: float) -> float:
    xs = sorted(x for x in xs if not math.isnan(x))
    if not xs:
        return math.nan
    k = max(0, math.ceil(q * len(xs)) - 1)  # nearest rank
    return xs[k]


def invalid_rates(rows: list[dict]) -> dict[str, tuple[int, int, int]]:
    """category -> (n cases, cases with an invalid publication without, with)."""
    out = {}
    for cat in CATEGORIES + ["all"]:
        rs = [r for r in rows if cat == "all" or r["category"] == cat]
        out[cat] = (
            len(rs),
            sum(r["invalid_without_checker"] > 0 for r in rs),
            sum(r["invalid_with_checker"] > 0 for r in rs),
        )
    return out


def summarize(rows: list[dict]) -> str:
    fail = [r for r in rows if r["set"] == "failure"]
    valid = [r for r in rows if r["set"] == "valid"]
    rates = invalid_rates(fail)
    lat = [r["latency_ms"] for r in rows]

    lines = [
        "# Evaluation: injected failure cases (E1) and valid cases (E2)",
        "",
        "Generated by `uv run python eval/run_eval.py cases`. Do not edit by hand.",
        "Cases come from `eval/build_cases.py` (synthetic fixture data, not market data).",
        "",
        "## Headline",
        "",
        f"- Injected failure cases: **{len(fail)}**. Valid cases: **{len(valid)}**.",
        f"- Invalid publications **without** the checker: **{rates['all'][1]}/{len(fail)}** cases "
        f"({_pct(rates['all'][1], len(fail))}); "
        f"total invalid publications {sum(r['invalid_without_checker'] for r in fail)}.",
        f"- Invalid publications **with** the Lean checker: **{rates['all'][2]}/{len(fail)}** cases "
        f"({_pct(rates['all'][2], len(fail))}).",
        f"- Failure cases rejected with exactly the expected reasons: "
        f"**{sum(r['matches_expected'] for r in fail)}/{len(fail)}**.",
        f"- Valid cases published by the checker: **{sum(r['checker_state'] == 'published' for r in valid)}/{len(valid)}** "
        f"(false-rejection rate {_pct(sum(r['checker_state'] != 'published' for r in valid), len(valid))}).",
        f"- Python oracle agrees with Lean on **{sum(r['oracle_agrees'] for r in rows)}/{len(rows)}** cases.",
        f"- Checker latency per run (process spawn included, after one warm-up run): p50 **{_quantile(lat, 0.5):.1f} ms**, "
        f"p95 **{_quantile(lat, 0.95):.1f} ms**, max {max(lat):.1f} ms.",
        "",
        "Malformed model output gives the no-checker baseline nothing to publish, so those cases",
        "are not invalid publications in either arm; with the checker they are still recorded by",
        "Lean as `rejected [MalformedCandidate]` rather than silently dropped.",
        "",
        "## By category (failure cases)",
        "",
        "| Category | Cases | Invalid without checker | Invalid with checker | Rejected by checker |",
        "|---|---|---|---|---|",
    ]
    for cat in CATEGORIES + ["all"]:
        n, wo, w = rates[cat]
        rs = [r for r in fail if cat == "all" or r["category"] == cat]
        rej = sum(r["checker_state"] == "rejected" for r in rs)
        label = "**All**" if cat == "all" else cat
        lines.append(f"| {label} | {n} | {wo} ({_pct(wo, n)}) | {w} ({_pct(w, n)}) | {rej} |")

    reasons = Counter()
    for r in fail:
        reasons.update(r["checker_reasons"].split())
        if r["checker_state"] == "published":
            reasons.update(r["last_trace_reasons"].split())
    lines += [
        "",
        "`double_publish` ends `published` (the first publication is valid); Lean ignores the second",
        "publish event and records `InvalidTransition` in the trace, while the baseline publishes twice.",
        "",
        "## Rejection reasons (failure cases)",
        "",
        "| Reason | Cases |",
        "|---|---|",
        *[f"| {k} | {v} |" for k, v in sorted(reasons.items(), key=lambda kv: (-kv[1], kv[0]))],
        "",
        "## Per case",
        "",
        "| Case | Category | Parses | Without checker | With checker | Lean reasons | Expected? |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        wo = f"{r['published_without_checker']} pub" + (" (invalid)" if r["invalid_without_checker"] else "")
        w = r["checker_state"] + (" (invalid)" if r["invalid_with_checker"] else "")
        reasons_s = r["checker_reasons"] or (f"trace: {r['last_trace_reasons']}" if r["last_trace_reasons"] else "")
        lines.append(
            f"| {r['id']} | {r['category']} | {'yes' if r['parses'] else 'no'} | {wo} | {w} | "
            f"{reasons_s} | {'yes' if r['matches_expected'] else '**NO**'} |"
        )
    return "\n".join(lines) + "\n"


def svg_chart(rows: list[dict]) -> str:
    """Grouped bars: invalid-publication rate per category, without vs with checker."""
    rates = invalid_rates([r for r in rows if r["set"] == "failure"])
    cats = CATEGORIES + ["all"]
    W, H, left, bottom, top = 640, 300, 50, 40, 40
    plot_h = H - bottom - top
    group_w = (W - left - 20) / len(cats)
    bar_w = group_w * 0.32
    colors = {"without": "#9ca3af", "with": "#2563eb"}
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
        'font-family="system-ui, sans-serif" font-size="12">',
        f'<text x="{left}" y="20" font-size="14" font-weight="600">Injected failure cases published invalidly</text>',
    ]
    for pct in (0, 50, 100):
        y = top + plot_h * (1 - pct / 100)
        parts.append(f'<line x1="{left}" x2="{W - 20}" y1="{y:.1f}" y2="{y:.1f}" stroke="#e5e7eb"/>')
        parts.append(f'<text x="{left - 6}" y="{y + 4:.1f}" text-anchor="end" fill="#6b7280">{pct}%</text>')
    for gi, cat in enumerate(cats):
        n, wo, w = rates[cat]
        x0 = left + gi * group_w + group_w * 0.15
        for bi, (arm, val) in enumerate((("without", wo), ("with", w))):
            frac = val / n if n else 0
            h = plot_h * frac
            x = x0 + bi * (bar_w + 4)
            y = top + plot_h - h
            parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{max(h, 0.5):.1f}" fill="{colors[arm]}"/>')
            parts.append(f'<text x="{x + bar_w / 2:.1f}" y="{y - 4:.1f}" text-anchor="middle" fill="#374151">{val}/{n}</text>')
        parts.append(f'<text x="{x0 + bar_w + 2:.1f}" y="{H - bottom + 16}" text-anchor="middle">{cat}</text>')
    lx = W - 220
    for i, (arm, label) in enumerate((("without", "without checker"), ("with", "with Lean checker"))):
        parts.append(f'<rect x="{lx + i * 110}" y="10" width="10" height="10" fill="{colors[arm]}"/>')
        parts.append(f'<text x="{lx + i * 110 + 14}" y="19">{label}</text>')
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------


def cmd_cases(_args) -> int:
    failures = load_cases(FAILURE_DIR)
    # One unrecorded warm-up run so the first (cold) process spawn doesn't skew latency.
    run_checker(CheckerRequest.model_validate(failures[0]["request"]))
    rows = [evaluate_case(c, "failure") for c in failures]
    rows += [evaluate_case(c, "valid") for c in load_cases(VALID_DIR)]
    RESULTS.mkdir(parents=True, exist_ok=True)
    with (RESULTS / "cases.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (RESULTS / "summary.md").write_text(summarize(rows))
    (RESULTS / "invalid_publication_rate.svg").write_text(svg_chart(rows))
    mismatches = [r["id"] for r in rows if not r["matches_expected"] or not r["oracle_agrees"]]
    print(f"{len(rows)} cases -> eval/results/ (cases.csv, summary.md, invalid_publication_rate.svg)")
    if mismatches:
        print(f"MISMATCHES: {mismatches}", file=sys.stderr)
        return 1
    return 0


def cmd_collect(args) -> int:
    snaps = [Path(s) for s in args.snapshots] if args.snapshots else model_runs.discover_snapshots(Path(args.snapshots_root))
    if not snaps:
        print(f"no snapshots found under {args.snapshots_root}/<date>/manifest.json; build them with "
              "`uv run python -m aipm.snapshot --as-of <date>`", file=sys.stderr)
        return 2
    arms = args.arms.split(",")
    counts = model_runs.collect(snaps, arms=arms, reps=args.reps, runs_dir=Path(args.runs_dir),
                                max_tool_rounds=args.max_tool_rounds)
    print(f"{len(snaps)} snapshot(s) x {len(arms)} arm(s) x {args.reps} rep(s): {counts}")
    return 1 if counts.get("failed") else 0


def cmd_runs(args) -> int:
    out = model_runs.cmd_runs(Path(args.runs_dir), RESULTS)
    print(f"{len(out['rows'])} runs -> eval/results/ (runs.csv, runs_summary.md, runs_invalid_publication.svg, "
          "runs_latency.svg)")
    return 0


def cmd_ablation(args) -> int:
    out = model_runs.cmd_ablation(Path(args.runs_dir), RESULTS, model_runs.LABELS, seed=args.seed,
                                  force_sheet=args.force_sheet)
    print(f"{len(out['rows'])} runs -> eval/results/ (ablation.csv, ablation_summary.md, ablation.svg)")
    print("labeling sheet: " + ("written to eval/labels/ (labeling_sheet.csv + labeling_key.csv)" if out["sheet_written"]
                                else "kept existing eval/labels/labeling_sheet.csv (use --force-sheet to rewrite)"))
    return 0


def cmd_labels(args) -> int:
    print(model_runs.cmd_labels([Path(s) for s in args.sheets] or None))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("cases", help="E1 + E2 on injected failure cases and valid cases").set_defaults(fn=cmd_cases)

    c = sub.add_parser("collect", help="run the controller over snapshots x arms (calls the model)")
    c.add_argument("--snapshots", nargs="*", help="snapshot dirs (default: every snapshots/<date>/)")
    c.add_argument("--snapshots-root", default=str(model_runs.SNAPSHOTS_DIR))
    c.add_argument("--arms", default=",".join(model_runs.DEFAULT_ARMS),
                   help=f"comma-separated subset of {','.join(model_runs.ARMS)}")
    c.add_argument("--reps", type=int, default=1, help="runs per (snapshot, arm); existing runs count")
    c.add_argument("--runs-dir", default=str(model_runs.RUNS_DIR))
    c.add_argument("--max-tool-rounds", type=int, default=8)
    c.set_defaults(fn=cmd_collect)

    r = sub.add_parser("runs", help="E1 + E3 over the collected model runs")
    r.add_argument("--runs-dir", default=str(model_runs.RUNS_DIR))
    r.set_defaults(fn=cmd_runs)

    a = sub.add_parser("ablation", help="E4 automatic evidence metrics + blinded labeling sheet")
    a.add_argument("--runs-dir", default=str(model_runs.RUNS_DIR))
    a.add_argument("--seed", type=int, default=0, help="shuffle/blinding seed for the labeling sheet")
    a.add_argument("--force-sheet", action="store_true", help="overwrite an existing labeling sheet")
    a.set_defaults(fn=cmd_ablation)

    lb = sub.add_parser("labels", help="E4 manual scores per arm + inter-rater agreement")
    lb.add_argument("sheets", nargs="*", help="filled rater sheets (default: eval/labels/rater_*.csv)")
    lb.set_defaults(fn=cmd_labels)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
