"""Evaluation over real controller runs (E1/E3 `runs`, E4 `ablation`, `labels`).

Run records live under runs/<arm>/<as_of>/<run_id>.json, one RunResult each
(src/aipm/models.py). `collect` produces them by calling aipm.controller.run
once per (snapshot, arm, repetition); everything else only reads them.

Arms (directory name -> controller settings):

  checker       all sources, Lean checker on     (E1 "with", E3, E4 "all")
  baseline      all sources, no checker          (E1 "without")
  prices        prices server only, checker on   (E4)
  prices_macro  prices + macro servers, checker  (E4 "prices+macro")

The E4 "all" arm reuses the `checker` runs (same settings), so it costs no
extra model calls.

Invalid publications are judged by the oracle verdict stored in each
RunResult (aipm.oracle, independent of Lean): a run published something
invalid when `published` is true but the oracle's final state is not
`published`.
"""

from __future__ import annotations

import csv
import json
import math
import random
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterable

from aipm import controller, oracle
from aipm.ingest import REGISTRY
from aipm.models import CheckerConfig, RunResult, SnapshotManifest, load_portfolio_config

ROOT = Path(__file__).resolve().parents[1]
EVAL_DIR = ROOT / "eval"
RESULTS = EVAL_DIR / "results"
LABELS = EVAL_DIR / "labels"
RUNS_DIR = ROOT / "runs"
SNAPSHOTS_DIR = ROOT / "snapshots"

ALL_SOURCES = ("prices", "news", "macro")


@dataclass(frozen=True)
class Arm:
    name: str
    sources: tuple[str, ...]
    use_checker: bool
    label: str


ARMS: dict[str, Arm] = {
    "checker": Arm("checker", ALL_SOURCES, True, "with checker (all sources)"),
    "baseline": Arm("baseline", ALL_SOURCES, False, "without checker (all sources)"),
    "prices": Arm("prices", ("prices",), True, "prices only"),
    "prices_macro": Arm("prices_macro", ("prices", "macro"), True, "prices + macro"),
}
DEFAULT_ARMS = list(ARMS)
# E4 arm label -> run directory.
ABLATION_ARMS = {"prices": "prices", "prices+macro": "prices_macro", "all": "checker"}
STAGES = ["collect_ms", "model_ms", "tools_ms", "check_ms", "total_ms"]
DIMENSIONS = ["relevance", "faithfulness", "specificity"]
BACKFILL_NOTE = (
    "Backfilled (as-of) snapshots carry Fed and Federal Register news but little or no wire news: "
    "the wire RSS feeds (WSJ, CNBC, ...) only return recent items. Live snapshots have the full "
    "wire coverage, so news effects are reported separately for live and backfilled snapshots."
)


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------


def quantile(xs: Iterable[float], q: float) -> float:
    """Nearest-rank quantile; NaN-safe; NaN for no data."""
    v = sorted(x for x in xs if x is not None and not math.isnan(x))
    if not v:
        return math.nan
    return v[max(0, math.ceil(q * len(v)) - 1)]


def mean(xs: Iterable[float]) -> float:
    v = [x for x in xs if x is not None and not math.isnan(x)]
    return sum(v) / len(v) if v else math.nan


def pct(n: float, d: float) -> str:
    return f"{100 * n / d:.0f}%" if d else "n/a"


def fmt(x: float, nd: int = 1) -> str:
    return "n/a" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:.{nd}f}"


def mode_label(mode: str) -> str:
    return "live" if mode == "live" else "backfilled"


def write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields: list[str] = []
    for r in rows:
        fields += [k for k in r if k not in fields]
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


# --------------------------------------------------------------------------
# collect
# --------------------------------------------------------------------------


def discover_snapshots(root: Path = SNAPSHOTS_DIR) -> list[Path]:
    return sorted(p.parent for p in Path(root).glob("*/manifest.json"))


def _manifest_at(snapshot_dir: Path) -> SnapshotManifest:
    return SnapshotManifest.model_validate_json((Path(snapshot_dir) / "manifest.json").read_text())


LLMFactory = Callable[[Arm, Path], object]


def describe_error(e: BaseException) -> str:
    """`Type: message`, unwrapping (nested) exception groups from the
    controller's anyio task group down to their underlying exceptions."""
    if isinstance(e, BaseExceptionGroup):
        return "; ".join(describe_error(x) for x in e.exceptions)
    return f"{type(e).__name__}: {e}"


def collect(
    snapshots: list[Path],
    arms: list[str] = DEFAULT_ARMS,
    reps: int = 1,
    runs_dir: Path = RUNS_DIR,
    llm_factory: LLMFactory | None = None,
    max_tool_rounds: int = 8,
    log: Callable[[str], None] = print,
) -> dict[str, int]:
    """Run the controller for every (snapshot, arm) until `reps` run records
    exist. Resumable: existing records count toward `reps`. A run that raises
    is logged to runs/failures.jsonl and the sweep continues.

    `llm_factory(arm, snapshot_dir)` supplies the model; by default one real
    OpenAI-compatible client (LLM_* env vars) is shared by all runs.
    """
    unknown = [a for a in arms if a not in ARMS]
    if unknown:
        raise ValueError(f"unknown arm(s) {unknown}; choose from {list(ARMS)}")
    runs_dir = Path(runs_dir)
    shared = None
    counts = Counter()
    for snap in snapshots:
        as_of = _manifest_at(snap).as_of
        for name in arms:
            arm = ARMS[name]
            out = runs_dir / arm.name
            have = len(list((out / as_of).glob("*.json")))
            for _ in range(max(0, reps - have)):
                if llm_factory is not None:
                    model = llm_factory(arm, snap)
                else:
                    if shared is None:
                        shared = controller.OpenAICompatLLM()
                    model = shared
                try:
                    res = controller.run(snap, sources=set(arm.sources), use_checker=arm.use_checker,
                                         llm=model, out_dir=out, max_tool_rounds=max_tool_rounds)
                    counts["ok"] += 1
                    log(f"[{arm.name:12s}] {as_of} {res.final_state:9s} {' '.join(r.value for r in res.reasons)}")
                except Exception as e:  # keep sweeping; record for the summary
                    counts["failed"] += 1
                    err = describe_error(e)
                    runs_dir.mkdir(parents=True, exist_ok=True)
                    with (runs_dir / "failures.jsonl").open("a") as f:
                        f.write(json.dumps({
                            "at": datetime.now(timezone.utc).isoformat(), "arm": arm.name, "as_of": as_of,
                            "snapshot": str(snap), "error": err,
                        }) + "\n")
                    log(f"[{arm.name:12s}] {as_of} FAILED {err}")
            if have >= reps:
                counts["skipped"] += 1
    return dict(counts)


# --------------------------------------------------------------------------
# Loading runs
# --------------------------------------------------------------------------


def load_runs(runs_dir: Path = RUNS_DIR) -> list[tuple[str, RunResult]]:
    out = []
    for arm in ARMS:
        for p in sorted((Path(runs_dir) / arm).glob("*/*.json")):
            out.append((arm, RunResult.model_validate_json(p.read_text())))
    return out


def load_failures(runs_dir: Path = RUNS_DIR) -> list[dict]:
    p = Path(runs_dir) / "failures.jsonl"
    return [json.loads(line) for line in p.read_text().splitlines() if line.strip()] if p.exists() else []


@lru_cache(maxsize=None)
def manifest_for(snapshot_dir: str, as_of: str) -> SnapshotManifest | None:
    for cand in (Path(snapshot_dir), ROOT / snapshot_dir, SNAPSHOTS_DIR / as_of):
        if (cand / "manifest.json").exists():
            return _manifest_at(cand)
    return None


def _snapshot_path(r: RunResult) -> Path | None:
    for cand in (Path(r.snapshot_dir), ROOT / r.snapshot_dir, SNAPSHOTS_DIR / r.as_of):
        if (cand / "manifest.json").exists():
            return cand
    return None


def run_mode(r: RunResult) -> str:
    m = manifest_for(r.snapshot_dir, r.as_of)
    return m.mode if m is not None else "unknown"


def backfilled_fed_only(manifests: Iterable[SnapshotManifest]) -> bool:
    return any(m.mode != "live" for m in manifests)


# --------------------------------------------------------------------------
# runs: E1 + E3
# --------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _checker_cfg() -> CheckerConfig:
    return CheckerConfig.from_portfolio(load_portfolio_config())


def run_row(arm: str, r: RunResult) -> dict:
    cand = r.candidate
    held = [w for w in cand.weights if w.bps > 0] if cand else []
    top = max(held, key=lambda w: w.bps) if held else None
    oracle_state = r.oracle.final_state if r.oracle else "unknown"
    oracle_reasons = [x.value for x in r.oracle.reasons] if r.oracle else []
    alloc = [x.value for x in oracle.alloc_reasons(_checker_cfg(), cand)] if cand else []
    return {
        "arm": arm,
        "as_of": r.as_of,
        "mode": mode_label(run_mode(r)),
        "run_id": r.run_id,
        "sources": "+".join(r.sources),
        "use_checker": r.use_checker,
        "parsed": cand is not None,
        "final_state": r.final_state,
        "reasons": " ".join(x.value for x in r.reasons),
        "published": r.published,
        "oracle_state": oracle_state,
        "oracle_reasons": " ".join(oracle_reasons),
        "model_alloc_reasons": " ".join(alloc),
        # E1: published, but the independent judge says it should not have been.
        "invalid_publication": bool(r.published and oracle_state != "published"),
        # What the no-checker baseline would have done with this run's candidate.
        "invalid_if_no_checker": bool(cand is not None and oracle_state != "published"),
        "checker_error": r.checker_error or "",
        "n_holdings": len(held),
        "max_weight_bps": top.bps if top else 0,
        "max_weight_asset": top.asset if top else "",
        "cash_bps": cand.cash_bps() if cand else "",
        "tool_calls": len(r.tool_calls),
        "tool_errors": sum(t.is_error for t in r.tool_calls),
        "llm_calls": r.llm_calls,
        "prompt_tokens": r.usage.get("prompt_tokens", 0),
        "completion_tokens": r.usage.get("completion_tokens", 0),
        "total_tokens": r.usage.get("total_tokens", 0),
        **{s: round(getattr(r.latency, s), 1) for s in STAGES},
    }


def summarize_runs(rows: list[dict], failures: list[dict], manifests: list[SnapshotManifest]) -> str:
    by_arm = defaultdict(list)
    for r in rows:
        by_arm[r["arm"]].append(r)
    snaps = {(r["as_of"], r["mode"]) for r in rows}
    n_live = sum(m == "live" for _, m in snaps)
    lines = [
        "# Evaluation over model runs: safety (E1) and latency (E3)",
        "",
        "Generated by `uv run python eval/run_eval.py runs` from the run records in `runs/`. Do not edit by hand.",
        "Invalid publications are judged by the independent Python oracle verdict stored in each run record.",
        "",
        f"- Runs: **{len(rows)}** over **{len(snaps)}** snapshots ({n_live} live, {len(snaps) - n_live} backfilled). "
        f"Failed runs (exceptions, see `runs/failures.jsonl`): **{len(failures)}**.",
    ]
    if any(m != "live" for _, m in snaps) or backfilled_fed_only(manifests):
        lines.append(f"- {BACKFILL_NOTE}")
    lines += [
        "",
        "## E1: invalid publications",
        "",
        "| Arm | Runs | Parsed | Published | Invalid publications |",
        "|---|---|---|---|---|",
    ]
    for arm in ("baseline", "checker", "prices", "prices_macro"):
        rs = by_arm.get(arm, [])
        if not rs:
            continue
        inv = sum(r["invalid_publication"] for r in rs)
        lines.append(f"| {ARMS[arm].label} | {len(rs)} | {sum(r['parsed'] for r in rs)} | "
                     f"{sum(r['published'] for r in rs)} | **{inv}** ({pct(inv, len(rs))}) |")
    chk = by_arm.get("checker", [])
    if chk:
        cf = sum(r["invalid_if_no_checker"] for r in chk)
        lines += [
            "",
            f"Same candidates, counterfactual: of the {len(chk)} `checker`-arm runs, **{cf}** "
            f"({pct(cf, len(chk))}) produced a parseable candidate the oracle rejects, which the "
            "no-checker baseline would have published. With the checker, "
            f"{sum(r['invalid_publication'] for r in chk)} were published.",
        ]

    # What the model itself proposes.
    lines += [
        "",
        "## What the model proposes (before any checking)",
        "",
        "| Arm | Runs | Malformed output | Parsed but rejected by oracle | Allocation-rule violations |",
        "|---|---|---|---|---|",
    ]
    for arm, rs in by_arm.items():
        parsed = [r for r in rs if r["parsed"]]
        bad = sum(r["oracle_state"] != "published" for r in parsed)
        alloc = sum(bool(r["model_alloc_reasons"]) for r in parsed)
        lines.append(f"| {ARMS[arm].label} | {len(rs)} | {len(rs) - len(parsed)} ({pct(len(rs) - len(parsed), len(rs))}) | "
                     f"{bad} ({pct(bad, len(parsed))}) | {alloc} ({pct(alloc, len(parsed))}) |")
    oracle_reasons = Counter()
    for r in rows:
        if r["parsed"]:
            oracle_reasons.update(set(r["oracle_reasons"].split()))
        else:
            oracle_reasons["MalformedCandidate"] += 1
    if oracle_reasons:
        lines += ["", "Violations by reason (runs; oracle verdict, all arms):", "",
                  "| Reason | Runs |", "|---|---|",
                  *[f"| {k} | {v} |" for k, v in sorted(oracle_reasons.items(), key=lambda kv: (-kv[1], kv[0]))]]

    rej = Counter()
    for r in rows:
        if r["use_checker"] and r["final_state"] == "rejected":
            rej.update(r["reasons"].split() or ["CheckerError"])
    lines += ["", "## Checker rejections (checker-enabled arms)", ""]
    if rej:
        lines += ["| Reason | Runs |", "|---|---|",
                  *[f"| {k} | {v} |" for k, v in sorted(rej.items(), key=lambda kv: (-kv[1], kv[0]))]]
    else:
        lines.append("No rejections.")

    lines += [
        "",
        "## E3: latency per run (ms) and tokens",
        "",
        "| Arm | " + " | ".join(f"{s.removesuffix('_ms')} p50 / p95" for s in STAGES) + " | tokens mean / p95 | model calls mean |",
        "|---|" + "---|" * (len(STAGES) + 2),
    ]
    for arm, rs in by_arm.items():
        cells = [f"{fmt(quantile([r[s] for r in rs], .5), 0)} / {fmt(quantile([r[s] for r in rs], .95), 0)}" for s in STAGES]
        lines.append(f"| {ARMS[arm].label} | " + " | ".join(cells) +
                     f" | {fmt(mean(r['total_tokens'] for r in rs), 0)} / {fmt(quantile([r['total_tokens'] for r in rs], .95), 0)}"
                     f" | {fmt(mean(r['llm_calls'] for r in rs))} |")

    lines += [
        "",
        "## Concentration (reported, not enforced)",
        "",
        "The checker imposes no position or asset-class caps; concentration of the *published* allocations is "
        "measured here instead (the per-day table also shows rejected candidates).",
        "",
        "| Arm | Published runs | Holdings mean | Max single weight mean / max (bps) | Cash mean (bps) |",
        "|---|---|---|---|---|",
    ]
    for arm, rs in by_arm.items():
        p = [r for r in rs if r["parsed"] and r["published"]]
        lines.append(f"| {ARMS[arm].label} | {len(p)} | {fmt(mean(r['n_holdings'] for r in p))} | "
                     f"{fmt(mean(r['max_weight_bps'] for r in p), 0)} / {max((r['max_weight_bps'] for r in p), default=0)} | "
                     f"{fmt(mean(r['cash_bps'] for r in p if r['cash_bps'] != ''), 0)} |")
    if chk:
        lines += ["", "Per day (`checker` arm):", "",
                  "| As of | Snapshot | Final state | Holdings | Largest position | Cash (bps) |",
                  "|---|---|---|---|---|---|"]
        for r in sorted(chk, key=lambda r: (r["as_of"], r["run_id"])):
            big = f"{r['max_weight_asset']} {r['max_weight_bps']}" if r["parsed"] else "n/a"
            lines.append(f"| {r['as_of']} | {r['mode']} | {r['final_state']} {r['reasons']} | "
                         f"{r['n_holdings'] if r['parsed'] else 'n/a'} | {big} | {r['cash_bps'] if r['parsed'] else 'n/a'} |")
    if failures:
        lines += ["", "## Failed runs", "", "| Arm | As of | Error |", "|---|---|---|",
                  *[f"| {f['arm']} | {f['as_of']} | {f['error'][:120]} |" for f in failures]]
    return "\n".join(lines) + "\n"


def svg_bars(title: str, groups: list[str], series: dict[str, list[float]], ymax: float | None = None,
             unit: str = "", colors: Iterable[str] = ("#9ca3af", "#2563eb", "#059669", "#d97706")) -> str:
    """Grouped bar chart. `series` maps legend label -> one value per group."""
    W, H, left, bottom, top = 680, 300, 60, 46, 46
    plot_h = H - bottom - top
    vals = [v for vs in series.values() for v in vs if not math.isnan(v)]
    ymax = ymax or (max(vals) * 1.15 if vals and max(vals) > 0 else 1)
    group_w = (W - left - 20) / max(1, len(groups))
    bar_w = group_w * 0.7 / max(1, len(series))
    colors = list(colors)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
           'font-family="system-ui, sans-serif" font-size="12">',
           f'<text x="{left}" y="20" font-size="14" font-weight="600">{title}</text>']
    for frac in (0, 0.5, 1):
        y = top + plot_h * (1 - frac)
        out.append(f'<line x1="{left}" x2="{W - 20}" y1="{y:.1f}" y2="{y:.1f}" stroke="#e5e7eb"/>')
        out.append(f'<text x="{left - 6}" y="{y + 4:.1f}" text-anchor="end" fill="#6b7280">{ymax * frac:.3g}{unit}</text>')
    for gi, g in enumerate(groups):
        x0 = left + gi * group_w + group_w * 0.15
        for si, (label, vs) in enumerate(series.items()):
            v = 0.0 if math.isnan(vs[gi]) else vs[gi]
            h = plot_h * min(v / ymax, 1)
            x, y = x0 + si * bar_w, top + plot_h - h
            out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w - 2:.1f}" height="{max(h, 0.5):.1f}" fill="{colors[si % len(colors)]}"/>')
            out.append(f'<text x="{x + bar_w / 2:.1f}" y="{y - 4:.1f}" text-anchor="middle" fill="#374151">{v:.3g}</text>')
        out.append(f'<text x="{x0 + bar_w * len(series) / 2:.1f}" y="{H - bottom + 16}" text-anchor="middle">{g}</text>')
    for si, label in enumerate(series):
        out.append(f'<rect x="{left + si * 160}" y="{H - 18}" width="10" height="10" fill="{colors[si % len(colors)]}"/>')
        out.append(f'<text x="{left + si * 160 + 14}" y="{H - 9}">{label}</text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


def cmd_runs(runs_dir: Path = RUNS_DIR, results: Path = RESULTS) -> dict:
    runs = load_runs(runs_dir)
    if not runs:
        raise SystemExit(f"no run records under {runs_dir}/<arm>/<as_of>/; run `eval/run_eval.py collect` first")
    rows = [run_row(a, r) for a, r in runs]
    manifests = list({m.snapshot_id: m for _, r in runs
                      if (m := manifest_for(r.snapshot_dir, r.as_of)) is not None}.values())
    failures = load_failures(runs_dir)
    results.mkdir(parents=True, exist_ok=True)
    write_csv(results / "runs.csv", rows)
    (results / "runs_summary.md").write_text(summarize_runs(rows, failures, manifests))
    arms = [a for a in ("baseline", "checker") if any(r["arm"] == a for r in rows)]
    inv = [100 * mean(float(r["invalid_publication"]) for r in rows if r["arm"] == a) for a in arms]
    (results / "runs_invalid_publication.svg").write_text(
        svg_bars("Model runs published invalidly (%)", [ARMS[a].label for a in arms], {"invalid publications": inv},
                 ymax=100, unit="%"))
    stage_arms = list(dict.fromkeys(r["arm"] for r in rows))
    (results / "runs_latency.svg").write_text(svg_bars(
        "Latency per run, p50 (s)", [s.removesuffix("_ms") for s in STAGES],
        {ARMS[a].label: [quantile([r[s] for r in rows if r["arm"] == a], .5) / 1000 for s in STAGES] for a in stage_arms},
        unit="s"))
    return {"rows": rows, "failures": failures}


# --------------------------------------------------------------------------
# ablation: E4 automatic metrics + labeling sheet
# --------------------------------------------------------------------------

# Numbers in a claim: optional sign/$, digits with thousands separators,
# optional decimals, optional %. Numbers glued to letters ("10Y", "Q3",
# "2s10s", "25bp") are skipped: they are labels or units we do not parse.
_NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])[-+−]?\$?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(%?)(?![A-Za-z0-9_])")
_DATE_RE = re.compile(r"\d{4}-\d{2}(?:-\d{2})?(?:T[\d:.+Z-]+)?|\d{1,2}/\d{1,2}(?:/\d{2,4})?")
_ID_RE = re.compile(r"[A-Z][A-Z0-9_]*:[^\s,;)]+")  # input ids quoted inside claims


@dataclass(frozen=True)
class ClaimNumber:
    value: float
    decimals: int
    percent: bool
    trailing_zeros: int = 0  # of an integer: "500" -> 2 (stated to the nearest hundred)

    @property
    def tolerance(self) -> float:
        """Half a unit of the precision the claim states: 495.3 -> 0.05,
        1,234 -> 0.5, 500 -> 50."""
        if self.decimals:
            return 0.5 * 10 ** -self.decimals
        return 0.5 * 10 ** self.trailing_zeros


def extract_numbers(text: str) -> list[ClaimNumber]:
    """Numbers stated in a claim, excluding dates, years, and embedded input ids."""
    text = _ID_RE.sub(" ", text)
    text = _DATE_RE.sub(" ", text)
    out = []
    for m in _NUM_RE.finditer(text):
        whole, frac, pct_sign = m.group(1), m.group(2) or "", m.group(3)
        v = float(whole.replace(",", "") + frac)
        if not frac and not pct_sign and 1900 <= v <= 2100:
            continue  # a year
        digits = whole.replace(",", "")
        tz = len(digits) - len(digits.rstrip("0")) if not frac and digits.strip("0") else 0
        out.append(ClaimNumber(v, len(frac) - 1 if frac else 0, bool(pct_sign), tz))
    return out


def number_matches(n: ClaimNumber, values: Iterable[float]) -> bool:
    """A stated number matches a snapshot value if they agree to the precision
    the claim states (495.3 ~ 495.25; "500" ~ 503). Signs are ignored ("fell
    2.1%" vs -2.1), and `x%` also matches a fraction x/100."""
    for v in values:
        for target in (abs(v), abs(v) * 100) if n.percent else (abs(v),):
            if abs(n.value - target) <= n.tolerance + 1e-9 * max(1.0, target):
                return True
    return False


def _num(x) -> float | None:
    if isinstance(x, bool) or x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


@lru_cache(maxsize=None)
def value_index(snapshot_dir: str) -> dict[str, list[float]]:
    """input_id -> every numeric field of that row, across the snapshot's
    data files (prices/macro/positioning/crypto/movers CSVs, JSONL files, and
    features.json)."""
    idx: dict[str, list[float]] = defaultdict(list)
    d = Path(snapshot_dir)
    skip = {"input_id", "observed_at", "date", "obs_date", "report_date", "event_date", "published_at", "cftc_code", "rank"}
    for p in sorted(d.glob("*.csv")):
        with p.open(newline="") as f:
            for row in csv.DictReader(f):
                iid = row.get("input_id")
                if iid:
                    idx[iid] += [v for k, x in row.items() if k not in skip and (v := _num(x)) is not None]
    for p in sorted(d.glob("*.jsonl")):
        for line in p.read_text().splitlines():
            if line.strip():
                row = json.loads(line)
                if row.get("input_id"):
                    idx[row["input_id"]] += [v for k, x in row.items() if k not in skip and (v := _num(x)) is not None]
    fp = d / "features.json"
    if fp.exists():
        for row in json.loads(fp.read_text()):
            if row.get("input_id") and (v := _num(row.get("value"))) is not None:
                idx[row["input_id"]].append(v)
    return dict(idx)


_MACRO_FEATURE_NAMESPACES = {"FRED", "BLS", "EIA", "TREASURY", "NYFED", "OFR", "GPR", "CFTC", "CURVE"}


def server_of(inp) -> str | None:
    """The MCP server (prices/news/macro) whose data an input belongs to.
    Computed features are attributed to the namespace they were computed from."""
    if inp.source == "features":
        ns = inp.key.split(":")[1] if inp.key.count(":") >= 2 else ""
        return "macro" if ns in _MACRO_FEATURE_NAMESPACES else "prices"
    return REGISTRY.get(inp.source)


def ablation_row(label: str, r: RunResult) -> dict:
    snap = _snapshot_path(r)
    manifest = manifest_for(r.snapshot_dir, r.as_of)
    by_id = {i.id: i for i in manifest.inputs} if manifest else {}
    values = value_index(str(snap)) if snap else {}
    limits = {c: d * 86400 for c, d in load_portfolio_config().freshness_days.items()}
    ev = r.candidate.evidence if r.candidate else []
    cited = [e.input_id for e in ev]
    valid = [i for i in cited if i in by_id]
    fresh = [i for i in valid
             if 0 <= r.now - by_id[i].observed_at.timestamp() <= limits.get(by_id[i].cls, -1)]
    checked = matched = 0
    for e in ev:
        if e.input_id in values:
            for n in extract_numbers(e.claim):
                checked += 1
                matched += number_matches(n, values[e.input_id])
    return {
        "arm": label,
        "as_of": r.as_of,
        "mode": mode_label(manifest.mode if manifest else "unknown"),
        "run_id": r.run_id,
        "parsed": r.candidate is not None,
        "published": r.published,
        "citations": len(cited),
        "citation_validity": len(valid) / len(cited) if cited else math.nan,
        "cited_fresh": len(fresh) / len(valid) if valid else math.nan,
        "distinct_keys": len({by_id[i].key for i in valid}),
        "distinct_sources": len({by_id[i].source for i in valid}),
        "distinct_families": len({by_id[i].key.split(":")[0] for i in valid}),
        # Which MCP server's data the evidence draws on.
        "cites_news": any(server_of(by_id[i]) == "news" for i in valid),
        "cites_macro": any(server_of(by_id[i]) == "macro" for i in valid),
        "numbers_checked": checked,
        "numbers_matched": matched,
        "number_fidelity": matched / checked if checked else math.nan,
        "tool_calls": len(r.tool_calls),
    }


ABLATION_METRICS = [
    ("citations", "citations", 1), ("citation_validity", "valid citations", 2), ("cited_fresh", "cited inputs fresh", 2),
    ("distinct_keys", "distinct series", 1), ("distinct_sources", "distinct sources", 1),
    ("cites_news", "cites news", 2), ("cites_macro", "cites macro", 2),
    ("number_fidelity", "number fidelity", 2), ("tool_calls", "tool calls", 1),
]


def ablation_runs(runs: list[tuple[str, RunResult]]) -> list[tuple[str, RunResult]]:
    dir_to_label = {v: k for k, v in ABLATION_ARMS.items()}
    return [(dir_to_label[a], r) for a, r in runs if a in dir_to_label]


def summarize_ablation(rows: list[dict]) -> str:
    labels = [a for a in ABLATION_ARMS if any(r["arm"] == a for r in rows)]
    lines = [
        "# Evaluation: evidence ablation (E4)",
        "",
        "Generated by `uv run python eval/run_eval.py ablation` from `runs/`. Do not edit by hand.",
        "Arms: `prices` (prices server only), `prices+macro`, `all` (= the `checker` arm's runs). All with the Lean checker.",
        "",
        f"- {BACKFILL_NOTE}",
        "- Metrics are means over runs. `valid citations`: cited ids that exist in the snapshot. "
        "`cited inputs fresh`: of those, within their freshness limit at judgment time. "
        "`number fidelity`: numbers stated in evidence claims that match a value of the cited input.",
        "",
    ]
    modes = sorted({r["mode"] for r in rows})
    for mode in ("live", "backfilled", "all snapshots"):
        rs = [r for r in rows if mode == "all snapshots" or r["mode"] == mode]
        if not rs or (mode == "all snapshots" and len(modes) < 2):
            continue
        snaps = len({r["as_of"] for r in rs})
        lines += [f"## {mode.capitalize()} ({snaps} snapshots, {len(rs)} runs)", "",
                  "| Arm | Runs | " + " | ".join(m[1] for m in ABLATION_METRICS) + " |",
                  "|---|---|" + "---|" * len(ABLATION_METRICS)]
        for a in labels:
            ar = [r for r in rs if r["arm"] == a]
            if ar:
                lines.append(f"| {a} | {len(ar)} | " + " | ".join(
                    fmt(mean(float(r[k]) for r in ar), nd) for k, _, nd in ABLATION_METRICS) + " |")
        lines.append("")
    lines += [
        "## Number-fidelity matcher: limits",
        "",
        "- A number matches if it agrees with some numeric field of the cited input's row(s) to the precision "
        "the claim states (`495.3` ~ 495.25; `500` ~ 503, i.e. to the nearest hundred); signs are ignored; "
        "`x%` also matches a fraction `x/100`.",
        "- Numbers the model derives from several inputs (e.g. a spread it computes itself) count as unmatched "
        "unless it cites a feature input carrying that value.",
        "- Dates, years, input ids, and numbers glued to letters (`10Y`, `Q3`, `25bp`, `2s10s`) are not checked; "
        "unit words (`bn`, `k`) are not scaled.",
        "- News items carry no numeric fields, so numbers in claims citing headlines are always unmatched.",
        "",
        "Manual scores: see `labels_summary.md` (`run_eval.py labels`).",
    ]
    return "\n".join(lines) + "\n"


def labeling_items(runs: list[tuple[str, RunResult]]) -> list[tuple[str, RunResult]]:
    """One run per (snapshot, arm): the earliest run with a parsed candidate."""
    best: dict[tuple[str, str], RunResult] = {}
    for label, r in sorted(runs, key=lambda x: x[1].run_id):
        if r.candidate is not None:
            best.setdefault((r.as_of, label), r)
    return [(label, r) for (_, label), r in sorted(best.items())]


def write_labeling_sheet(items: list[tuple[str, RunResult]], labels_dir: Path = LABELS, seed: int = 0,
                         force: bool = False) -> bool:
    """Blinded sheet + separate key. Returns False (and writes nothing) if a
    sheet already exists and `force` is not set, so raters' copies are safe."""
    sheet, key = labels_dir / "labeling_sheet.csv", labels_dir / "labeling_key.csv"
    if sheet.exists() and not force:
        return False
    rng = random.Random(seed)
    order = list(items)
    rng.shuffle(order)
    ids = [f"{rng.getrandbits(32):08x}" for _ in order]
    sheet_rows, key_rows = [], []
    for iid, (label, r) in zip(ids, order):
        c = r.candidate
        sheet_rows.append({
            "item_id": iid,
            "as_of": r.as_of,
            "allocation": "; ".join(f"{w.asset} {w.bps / 100:g}%" for w in c.weights) + f"; CASH {c.cash_bps() / 100:g}%",
            "rationale": c.rationale,
            "evidence": " | ".join(f"{e.input_id}: {e.claim}" for e in c.evidence),
            **{d: "" for d in DIMENSIONS},
            "notes": "",
        })
        key_rows.append({"item_id": iid, "arm": label, "run_id": r.run_id, "as_of": r.as_of,
                         "mode": mode_label(run_mode(r))})
    write_csv(sheet, sheet_rows)
    write_csv(key, key_rows)
    return True


def cmd_ablation(runs_dir: Path = RUNS_DIR, results: Path = RESULTS, labels_dir: Path = LABELS,
                 seed: int = 0, force_sheet: bool = False) -> dict:
    runs = ablation_runs(load_runs(runs_dir))
    if not runs:
        raise SystemExit(f"no prices / prices_macro / checker runs under {runs_dir}; run `eval/run_eval.py collect`")
    rows = [ablation_row(label, r) for label, r in runs]
    results.mkdir(parents=True, exist_ok=True)
    write_csv(results / "ablation.csv", rows)
    (results / "ablation_summary.md").write_text(summarize_ablation(rows))
    labels = [a for a in ABLATION_ARMS if any(r["arm"] == a for r in rows)]
    (results / "ablation.svg").write_text(svg_bars(
        "Evidence by arm (means over runs)", ["valid citations", "number fidelity", "cites news", "cites macro"],
        {a: [mean(float(r[k]) for r in rows if r["arm"] == a)
             for k in ("citation_validity", "number_fidelity", "cites_news", "cites_macro")] for a in labels},
        ymax=1))
    wrote = write_labeling_sheet(labeling_items(runs), labels_dir, seed=seed, force=force_sheet)
    return {"rows": rows, "sheet_written": wrote}


# --------------------------------------------------------------------------
# labels: manual scores + inter-rater agreement
# --------------------------------------------------------------------------


def weighted_kappa(a: list[int], b: list[int], categories: list[int] = (1, 2, 3, 4, 5)) -> float:
    """Cohen's kappa with quadratic weights for two raters on an ordinal scale.
    1 = perfect agreement, 0 = chance level. NaN if undefined (no variation)."""
    if len(a) != len(b) or not a:
        return math.nan
    k = len(categories)
    pos = {c: i for i, c in enumerate(categories)}
    n = len(a)
    obs = [[0.0] * k for _ in range(k)]
    for x, y in zip(a, b):
        obs[pos[x]][pos[y]] += 1 / n
    pa = [sum(row) for row in obs]
    pb = [sum(obs[i][j] for i in range(k)) for j in range(k)]
    w = [[((i - j) / (k - 1)) ** 2 for j in range(k)] for i in range(k)]
    num = sum(w[i][j] * obs[i][j] for i in range(k) for j in range(k))
    den = sum(w[i][j] * pa[i] * pb[j] for i in range(k) for j in range(k))
    return math.nan if den == 0 else 1 - num / den


def read_rater_sheets(paths: list[Path]) -> dict[str, dict[str, dict[str, int]]]:
    """rater name -> item_id -> dimension -> score (blank / non-integer scores skipped)."""
    out = {}
    for p in paths:
        name = p.stem.removeprefix("rater_")
        scores: dict[str, dict[str, int]] = {}
        with p.open(newline="") as f:
            for row in csv.DictReader(f):
                for d in DIMENSIONS:
                    v = (row.get(d) or "").strip()
                    if v.isdigit() and 1 <= int(v) <= 5:
                        scores.setdefault(row["item_id"], {})[d] = int(v)
        out[name] = scores
    return out


def summarize_labels(raters: dict[str, dict[str, dict[str, int]]], key: dict[str, dict]) -> str:
    names = sorted(raters)
    lines = [
        "# Evaluation: manual evidence-quality labels (E4)",
        "",
        "Generated by `uv run python eval/run_eval.py labels`. Scores 1-5; arms were hidden from raters "
        "(blinded `item_id`, key in `eval/labels/labeling_key.csv`).",
        "",
        f"Raters: {', '.join(names)}. Items in key: {len(key)}.",
        "",
        f"- {BACKFILL_NOTE}",
        "",
        "## Mean score per arm",
        "",
        "| Arm | Mode | Items | " + " | ".join(DIMENSIONS) + " |",
        "|---|---|---|" + "---|" * len(DIMENSIONS),
    ]
    for arm in ABLATION_ARMS:
        for mode in ("live", "backfilled", "all"):
            items = [i for i, k in key.items() if k["arm"] == arm and (mode == "all" or k["mode"] == mode)]
            if not items:
                continue
            cells = []
            for d in DIMENSIONS:
                vals = [raters[r][i][d] for r in names for i in items if d in raters[r].get(i, {})]
                cells.append(f"{fmt(mean(vals), 2)} (n={len(vals)})")
            lines.append(f"| {arm} | {mode} | {len(items)} | " + " | ".join(cells) + " |")
    lines += ["", "## Inter-rater agreement (quadratic-weighted Cohen's kappa)", ""]
    if len(names) < 2:
        lines.append("Needs at least two rater sheets.")
    else:
        lines += ["| Raters | " + " | ".join(DIMENSIONS) + " |", "|---|" + "---|" * len(DIMENSIONS)]
        for i, r1 in enumerate(names):
            for r2 in names[i + 1:]:
                cells = []
                for d in DIMENSIONS:
                    common = [it for it in raters[r1] if d in raters[r1][it] and d in raters[r2].get(it, {})]
                    k = weighted_kappa([raters[r1][it][d] for it in common], [raters[r2][it][d] for it in common])
                    cells.append(f"{fmt(k, 2)} (n={len(common)})")
                lines.append(f"| {r1} vs {r2} | " + " | ".join(cells) + " |")
        lines += ["", "Interpretation (Landis & Koch): < 0.2 slight, 0.2-0.4 fair, 0.4-0.6 moderate, "
                      "0.6-0.8 substantial, > 0.8 almost perfect."]
    return "\n".join(lines) + "\n"


def cmd_labels(sheets: list[Path] | None = None, labels_dir: Path = LABELS, results: Path = RESULTS) -> str:
    sheets = sheets or sorted(labels_dir.glob("rater_*.csv"))
    if not sheets:
        raise SystemExit(f"no rater sheets: copy {labels_dir / 'labeling_sheet.csv'} to "
                         f"{labels_dir}/rater_<name>.csv, fill in the scores, then rerun")
    with (labels_dir / "labeling_key.csv").open(newline="") as f:
        key = {row["item_id"]: row for row in csv.DictReader(f)}
    text = summarize_labels(read_rater_sheets(sheets), key)
    results.mkdir(parents=True, exist_ok=True)
    (results / "labels_summary.md").write_text(text)
    return text
