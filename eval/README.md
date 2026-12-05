# Evaluation

| Experiment | Question | Command | Status |
|---|---|---|---|
| **E1** safety | Does the Lean checker stop invalid publications that a no-checker baseline would make? | `run_eval.py cases` (injected), `run_eval.py runs` (model) | injected: done; model runs: code done, needs `collect` |
| **E2** false rejections | Does the checker still publish valid allocations, including edge cases? | `run_eval.py cases` | done |
| **E3** latency | How long does each stage take (collect, model, tools, Lean)? | `run_eval.py cases` (Lean), `run_eval.py runs` (all stages) | code done, needs `collect` |
| **E4** evidence ablation | Do news and macro context improve the explanations over prices alone? | `run_eval.py ablation`, `run_eval.py labels` | code done, needs `collect` + two raters |

## Model-run protocol (E1, E3, E4)

### 1. Arms

`collect` calls `aipm.controller.run` once per (snapshot, arm, repetition) and stores each `RunResult` at `runs/<arm>/<as_of>/<run_id>.json` (`runs/` is git-ignored).

| Arm (`runs/<arm>/`) | Sources (MCP servers) | Checker | Used for |
|---|---|---|---|
| `checker` | prices, news, macro | Lean | E1 "with checker", E3, E4 `all` |
| `baseline` | prices, news, macro | none (publishes any parseable candidate) | E1 "without checker" |
| `prices` | prices | Lean | E4 |
| `prices_macro` | prices, macro | Lean | E4 `prices+macro` |

The E4 `all` arm is the `checker` arm's runs, since the settings are identical, so it costs no extra model calls.

### 2. Commands

Prerequisites: snapshots under `snapshots/<date>/` (see the snapshot README), the Lean binary (`cd lean && lake build`), and a model endpoint in `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` (e.g. the vLLM server on Modal).

```bash
# Model runs: every snapshots/<date>/ x 4 arms, 1 repetition. Resumable: rerun to fill gaps after
# failures; existing runs count toward --reps. Exceptions go to runs/failures.jsonl.
uv run python eval/run_eval.py collect
uv run python eval/run_eval.py collect --arms checker,baseline --reps 3   # subset / more repetitions
uv run python eval/run_eval.py collect --snapshots snapshots/2026-11-20 snapshots/2026-11-21

# E1 + E3 report
uv run python eval/run_eval.py runs

# E4 automatic metrics + blinded labeling sheet (an existing sheet is kept unless --force-sheet)
uv run python eval/run_eval.py ablation

# E4 manual labels: each rater copies eval/labels/labeling_sheet.csv to eval/labels/rater_<name>.csv,
# fills relevance / faithfulness / specificity with 1-5 without looking at labeling_key.csv, then:
uv run python eval/run_eval.py labels
```

### 3. What is measured

**E1 (`runs`).** A run published *invalidly* if `published` is true but the oracle verdict stored in the run (`aipm.oracle`, independent of Lean) is not `published`. Reported for the `baseline` arm (actual) and the `checker` arm, plus a same-candidate counterfactual: how many `checker`-arm candidates parsed but were rejected by the oracle, i.e. what the baseline would have published from exactly those outputs. This removes run-to-run model variance from the comparison.

**What the model proposes.** Per arm: malformed-output rate, rate of parsed candidates the oracle rejects, and the allocation-rule violation rate (`oracle.alloc_reasons` on the candidate alone). Violations by reason use the oracle's reasons; checker rejections use Lean's.

**E3 (`runs`).** p50/p95 per stage (`collect_ms`, `model_ms`, `tools_ms`, `check_ms`, `total_ms`, as recorded by the controller), tokens per run, and model calls per run.

**Concentration (`runs`).** Holdings, largest single weight, and cash for published allocations, plus a per-day table for the `checker` arm. This is reported only; the checker enforces no caps.

**E4 automatic metrics (`ablation`).** Per run, aggregated per arm separately for live and backfilled snapshots:

- citations, and *validity* (cited id exists in the snapshot manifest);
- *freshness* of valid cited inputs (age at the run's judgment time `now` within the class limit from `config/portfolio.yaml`);
- distinct series (keys), distinct sources, and key families cited;
- whether news and macro inputs are cited (features are attributed to the namespace they were computed from);
- *number fidelity*: share of numbers stated in evidence claims that match a numeric field of the cited input's row (see the limits below);
- tool calls used.

**E4 manual labels (`ablation` + `labels`).** `eval/labels/labeling_sheet.csv` has one row per (snapshot, arm), using the earliest run with a parsed candidate. Each row has the allocation, rationale and evidence, but no arm: rows are shuffled with a seed, and the arm is behind a random `item_id` in `labeling_key.csv`. Raters score 1–5:

- *relevance*: the evidence bears on the allocation decision;
- *faithfulness*: the claims are what the cited inputs say;
- *specificity*: concrete numbers and dates rather than generic statements.

`labels` reports mean scores per arm (live, backfilled, all) and quadratic-weighted Cohen's kappa for every rater pair. The kappa is implemented in `model_runs.py` and tested on the textbook example (κ = 0.4).

### 4. Caveats

- **Backfilled snapshots have thin wire news.** Snapshots built with `--as-of` (manifest `mode: "as_of"`) carry Federal Reserve and Federal Register news, but wire headlines (WSJ, CNBC, FT, ...) only when the as-of date falls inside the feeds' recent-items window. In the committed set, wire items appear from 2026-11-23 (1 item) and grow to 50 by 2026-12-02; see each manifest's `coverage_notes`. Live snapshots have full wire coverage. Every summary states this, and `ablation` and `labels` report live and backfilled snapshots separately, so news effects are not diluted by snapshots that never had wire news.
- **Number-fidelity matcher.**
  - A stated number matches if it agrees with some numeric field of the cited input's row to the precision stated: `495.3` ~ 495.25, `500` ~ 503. Signs are ignored, and `x%` also matches the fraction x/100.
  - Dates, years, input ids and numbers glued to letters (`10Y`, `Q3`, `25bp`) are skipped. Unit words (`bn`, `k`) are not scaled.
  - Numbers derived from several inputs, and numbers in claims citing headlines, which have no numeric fields, count as unmatched.
  - Treat it as a lower bound on fidelity, and rely on the manual *faithfulness* score for the final judgment.
- The `baseline` and `checker` arms are separate model samples, so compare them with the same-candidate counterfactual as well as the raw rates.

### 5. Cost

Each run makes 2–10 model calls: up to 8 tool rounds, a final answer, and one retry on malformed JSON. With 20 snapshots × 4 arms × 1 repetition that is 80 runs, roughly 400–800 calls. On a single-GPU vLLM endpoint at 1–2 minutes per run, that is about 1.5–3 hours. `collect` is resumable, so it can be stopped and restarted at any point.

### 6. Outputs

- `results/runs_summary.md`, `results/runs.csv`, `results/runs_invalid_publication.svg`, `results/runs_latency.svg`
- `results/ablation_summary.md`, `results/ablation.csv`, `results/ablation.svg`
- `labels/labeling_sheet.csv` and `labels/labeling_key.csv`, plus `results/labels_summary.md`

`tests/test_eval_runs.py` checks every subcommand offline. It drives the real controller, MCP servers and Lean with a scripted fake model against `tests/fixtures/snapshot_small`, and covers `collect`'s resumability and failure recording.

## Regenerating the injected cases

```bash
cd lean && lake build && cd ..            # the checker binary
uv run python eval/build_cases.py          # eval/failure_cases/, eval/valid_cases/
uv run python eval/run_eval.py cases       # eval/results/
```

`tests/test_eval_cases.py` fails if the committed case files drift from `build_cases.py`, if any case's Lean verdict differs from its expected one, or if the Python oracle disagrees with Lean.

## Cases (`build_cases.py`)

All cases start from the synthetic contract fixtures (`tests/fixtures/snapshot_min`, `tests/fixtures/valid_candidate.json`) and change one thing. Each case file holds the raw model output, a description of the snapshot or event-sequence change, the exact `CheckerRequest` sent to Lean, and the expected verdict. Requests are built the way the controller builds them: unparseable output → `[collected, fail(MalformedCandidate)]`; otherwise `[collected, analyzed, validate, publish]`, then tampered for integrity cases.

**30 failure cases:**

| Category | Cases |
|---|---|
| freshness (11) | stale SPY price, stale Fed headline, stale CPI (each 1 s over its limit), stale held-asset price, stale cited evidence, future timestamp, missing SPY price, missing unemployment rate, no Fed headline, held asset with no price, cited id not in the snapshot |
| allocation (7) | negative weight, one 10,001 bps weight, total 10,001, total 15,000, unknown asset (TSLA), `CASH` listed as an asset, duplicate asset |
| malformed (6) | float weight, weights as an object, missing `evidence`, truncated JSON, `"state": "approved"` in the output, prose instead of JSON |
| integrity (6) | candidate edited after approval, asset added after approval, snapshot input swapped after approval, data expired between approval and publish, publish without validate, double publish |

**10 valid cases:** the fixture candidate, exactly 10,000 bps, 100% cash, 100% in one asset, SPY price exactly 4 days old, CPI exactly 45 days old, unheld asset with no price, no citations, 100% Treasuries, 20 positions across all 9 groups.

## Method (`run_eval.py cases`)

- **With checker:** the case's request goes to `aipm-check`; a publication happens only if Lean's final state is `published`.
- **Without checker (baseline):** publishes the candidate of every publish event, as long as the model output parses as a `Candidate`. Unparseable output gives it nothing to publish.
- **Judge:** `aipm.oracle`, an independent Python implementation of the rules, run on the same request. A publication is *invalid* if the oracle's verdict is not `published`, or if it is a second publication of the same run.
- **Latency:** wall-clock time of one `aipm-check` subprocess call, including process spawn, after one unrecorded warm-up call.

## Outputs (`results/`)

- `summary.md`: headline numbers, per-category table, rejection-reason counts, per-case table.
- `cases.csv`: one row per case.
- `invalid_publication_rate.svg`: invalid-publication rate by category, with vs without the checker.
