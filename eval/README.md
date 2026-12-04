# Evaluation

| Experiment | Question | Command | Status |
|---|---|---|---|
| **E1** safety | Does the Lean checker stop invalid publications that a no-checker baseline would make? | `run_eval.py cases` (injected), `run_eval.py runs` (model) | injected: done; model runs: after PR 10 |
| **E2** false rejections | Does the checker still publish valid allocations, including edge cases? | `run_eval.py cases` | done |
| **E3** latency | How long does each stage take (collect, model, Lean)? | `run_eval.py runs` | Lean only so far (in `cases`); full after PR 10 |
| **E4** evidence ablation | Do news and macro context improve the explanations over prices alone? | `run_eval.py ablation` | after PR 10 |

## Regenerating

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
