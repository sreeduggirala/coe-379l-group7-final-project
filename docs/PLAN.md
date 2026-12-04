# Implementation Plan: AI Portfolio Manager with Verified Allocation Rules

## Context

The repo (`fable-macro`) is currently a Grok newsletter pipeline: Supabase storage, Slack and Telegram delivery, draft/verify/publish. None of the proposal's core deliverables exist yet: no MCP servers, no Qwen controller, no Lean checker or proofs, no evaluation.

What we keep: the 18 ingestion modules in `src/fable_macro/ingest/`. All are Supabase-free and return pandas DataFrames from `fetch_all_configured()`. Decision: **all ingested data feeds the model's weight decisions**, not only prices, FRED and Fed RSS. yfinance replaces Alpha Vantage.

Dates: today is Thu Dec 3. Presentation is **Mon Dec 7**, final deadline **Thu Dec 10, 5 pm CST**. Team is 4–5 people.

### LLM interface decision

Use the **OpenAI-compatible Chat Completions API through the `openai` Python SDK**, configured only by environment variables:

```
LLM_BASE_URL=https://<modal-app>.modal.run/v1   # or http://localhost:11434/v1 (Ollama)
LLM_MODEL=Qwen/Qwen3-8B
LLM_API_KEY=<token>
```

Why this and not the Hugging Face client or LiteLLM:
- It's the de facto standard. vLLM, Ollama, llama.cpp server, LM Studio, HF TGI, the HF Inference Providers router (`router.huggingface.co/v1`), Together, Fireworks and OpenRouter all serve it. Any compatible model is a two-variable swap.
- vLLM supports `response_format={"type":"json_schema",...}` (guided decoding) and Qwen3 tool calling, which covers both of our needs.
- No extra dependency. `openai` is already in `pyproject.toml`.
- LiteLLM adds a layer we don't need. `huggingface_hub.InferenceClient` would tie us to HF.

**Point for the talk:** schema-constrained decoding guarantees the output is valid JSON. It cannot guarantee semantics such as the weights summing to at most 10,000 bps or the data being fresh. Those are the Lean checker's job.

**Hosting:** vLLM on Modal (the repo already uses Modal), running `vllm serve Qwen/Qwen3-8B --enable-auto-tool-choice --tool-call-parser hermes --reasoning-parser qwen3 --max-model-len 16384 --api-key $TOKEN` on one L4 or A10G (24 GB). Verify the flags against the installed vLLM version. Disable thinking for the final JSON call with `extra_body={"chat_template_kwargs":{"enable_thinking":False}}`. Dev fallback is Ollama `qwen3:8b`, with the same code and different env values.

---

## Target architecture

```
 Price MCP server       News MCP server          Macro MCP server
 (market_prices,        (rss_wires + Fed RSS,    (fred, bls, eia, treasury_fiscal,
  market_movers,         federal_register,        cftc, fed_scrapes, dealer_positioning,
  crypto, kalshi,        congress, ofac,          gpr)
  databento*)            calendar)
        \_____________________|____________________/
                              | MCP (stdio), reads one frozen snapshot
          Python controller + Qwen3-8B (OpenAI-compatible API)
                              | Candidate JSON + event trace
              Lean checker + state machine (lake exe aipm-check)
                 /                                      \
          REJECTED (reasons)                  PUBLISHED report + allocation
```

The model cannot change workflow state. It only produces a `Candidate`. The Lean binary is the only code that computes state transitions, and Python publishes only when Lean returns `PUBLISHED`.

### Repo layout after the stack lands

```
proposal/            proposal.pdf, architecture.png
docs/                PLAN.md (this plan), lean_spec.md, trust_assumptions.md, ROLES.md
config/              sources.yaml (existing), portfolio.yaml (universe, freshness, required inputs)
schemas/             candidate.schema.json, snapshot_manifest.schema.json, checker_io.schema.json
src/aipm/
  ingest/            moved from fable_macro/ingest (unchanged fetch functions)
  snapshot.py        builds and freezes snapshots/<as_of>/
  features.py        returns, vol, z-scores, macro deltas (ported from triggers.py evaluators)
  mcp_servers/       prices.py, news.py, macro.py (FastMCP)
  llm.py             OpenAI-compatible client from env
  controller.py      COLLECTING → ANALYZING → calls Lean
  checker.py         subprocess bridge to the Lean binary
  oracle.py          independent Python reference validator (eval + differential tests only)
  report.py          Markdown/HTML renderer
lean/                lakefile.toml, Aipm/{Types,Allocation,Freshness,Workflow,Json}.lean,
                     Aipm/Proofs/*.lean, Main.lean
prompts/             system.md, analyze.md
snapshots/           20+ frozen daily snapshots (committed)
eval/                failure_cases/*.json, run_eval.py, labels/, results/
reports/             sample daily reports (md + html), index.html
deploy/              vllm_qwen.py (Modal)
tests/               pytest (offline only)
```

---

## Shared contracts (frozen in PR 3; every track builds against them)

The source of truth is `src/aipm/models.py` (Pydantic) and `config/portfolio.yaml`. The generated JSON Schemas live in `schemas/`, and the worked examples in `tests/fixtures/` (regenerate them with `tests/fixtures/build_fixtures.py`).

**`config/portfolio.yaml`**
- **Universe: 63 liquid US-listed assets in 9 groups.** Groups are labels for prompts and reports only; they impose **no caps**. The checker enforces the proposal's rules (0 ≤ each weight ≤ 100%, total ≤ 100%), and `CASH` is implicit (`10000 − Σ`). The mandate is long-only and unlevered, with no leveraged/inverse ETFs and no VIX products.

  | Group | Assets |
  |---|---|
  | us_broad_equity | SPY QQQ IWM RSP |
  | us_sectors | the 11 Select Sector SPDRs (XLK … XLC) |
  | industries_themes | SMH (semis), IGV (software), KBE/KRE (banks), XBI, ITA, ITB, IYT, CIBR, ICLN, URA (uranium), REMX (rare earths), LIT, GDX, COPX, XOP, OIH |
  | international_equity | EFA EEM FXI EWJ INDA EWZ |
  | fixed_income | SHY IEF TLT TIP LQD HYG EMB |
  | commodities | GLD SLV PPLT PALL CPER USO UNG DBA DBC |
  | crypto | IBIT ETHA (spot BTC/ETH) |
  | single_stocks | AAPL MSFT NVDA GOOGL AMZN META |
  | currency | UUP |

  No position or asset-class caps: any cap value would be an arbitrary policy choice, and rejections it caused would be artifacts of that choice rather than real validity, freshness or integrity failures.

  `market_prices.all_tickers()` fetches every universe asset automatically, so the universe is defined only in `portfolio.yaml`.
- `freshness_days`: `daily: 4, news: 7, weekly: 10, monthly: 45, quarterly: 120, reference: 7`. Daily, news and monthly come from the proposal. Weekly and quarterly cover the CFTC/EIA/claims and GDP series. `reference` is for items that have no source timestamp (calendar, OFAC delta rows), whose `observed_at` is the snapshot's as-of time.
- `required_keys`: `PRICE:SPY` (the benchmark), `FRED:DGS10`, `FRED:DFF`, `FRED:CPIAUCSL`, `FRED:UNRATE`, `NEWS:FED`. Every Fed feed item shares the key `NEWS:FED`, so the requirement means "at least one fresh Fed headline". In addition, **every asset with a nonzero weight must have a fresh price** (`UnpricedAsset`), so a missing quote for an ETF the portfolio doesn't hold doesn't block publication. Other sources are optional evidence.

**Inputs: `key` vs `id`.** A `key` names a series (`PRICE:SPY`, `FRED:CPIAUCSL`). An `id` names one observation of it (`PRICE:SPY@2026-11-20`, `FRED:CPIAUCSL@2026-10`, `NEWS:FED:<hash>`). The model cites `id`s.

**`observed_at`** is the source's own timestamp: bar close for prices, `pubDate` for news, and the **release** time for macro series (the ALFRED `realtime_start` of the first vintage), never the start of the reference period. Without this, October CPI would be dated Oct 1 and always look stale against the 45-day limit.

**Snapshot** (`snapshots/<as_of>/manifest.json` → `SnapshotManifest`): `{snapshot_id, as_of, created_at, mode: live|as_of, coverage_notes[], inputs: [{id, key, cls, observed_at, source, source_url, sha256, period}]}`, plus the data files written in PR 7.

**Candidate** (model output, `schemas/candidate.schema.json`, passed as `response_format`):
```json
{"as_of":"2026-11-20",
 "weights":[{"asset":"SPY","bps":3500},{"asset":"IEF","bps":2000}],
 "rationale":"...",
 "evidence":[{"input_id":"FRED:CPIAUCSL@2026-10","claim":"..."}]}
```
- Weights are a **list**, because a JSON object would silently merge duplicate keys and hide `DuplicateAsset`.
- `bps` is a strict integer with no sign or range limit. A float fails parsing (→ `fail(MalformedCandidate)`), while a negative integer or an unknown asset parses and reaches Lean, which rejects it. The schema deliberately does not restrict `asset` to the universe, so the "without checker" baseline isn't artificially safe.
- Extra fields are forbidden, so a reply containing `"state": "approved"` is malformed.

**Checker I/O** (`aipm-check` stdin/stdout; all times are integer Unix seconds and limits are seconds):
- Request: `{config: {universe: [tickers], total_bps, limits: [{cls, max_age_s}], required_keys}, events: [...]}`.
- Events are externally tagged, which matches Lean's derived JSON: `{"collected":{"snapshot":S}}`, `{"analyzed":{"candidate":C}}`, `{"validate":{"now":t}}`, `{"publish":{"candidate":C,"snapshot":S,"now":t}}`, `{"fail":{"reason":R}}`.
- The checker snapshot `S = {snapshot_id, inputs: [{id, key, cls, observed_at, sha256}]}` holds the latest observation of each required key, the latest price of each held asset, and every cited input (`CheckerSnapshot.from_manifest`). Lean requires all of them to be fresh. A cited id that is missing from the snapshot gives `UnknownEvidence`.
- Response: `{final_state, reasons[], trace: [{event, state, reasons[]}]}`. States are `collecting | analyzing | validating | approved | published | rejected`.
- Python builds the normal event list. Failure injection builds tampered lists, for example a `publish` carrying an edited candidate. The expected outputs for both fixture requests are in `tests/fixtures/expected.json`.

**Rejection reasons** (`Reason`, one enum shared by Lean and Python): `MissingInput, StaleInput, FutureTimestamp, UnknownAsset, DuplicateAsset, NegativeWeight, WeightOver100, TotalOver100, UnpricedAsset, UnknownEvidence, StaleEvidence, MalformedCandidate, CandidateChanged, SnapshotChanged, ExpiredAtPublish, InvalidTransition`.

---

## Lean design (PR 4 and PR 5)

Lean 4 plus Lake, **no Mathlib**, so builds stay fast; `omega`, `simp` and `decide` are enough. Timestamps are `Nat` seconds since the epoch.

```lean
structure Alloc where weights : List (String × Int)
def ValidAlloc (cfg : Config) (a : Alloc) : Prop :=
  (∀ p ∈ a.weights, p.1 ∈ cfg.universe ∧ 0 ≤ p.2 ∧ p.2 ≤ 10000) ∧
  (a.weights.map Prod.fst).Nodup ∧ (a.weights.map Prod.snd).sum ≤ 10000
def Fresh (cfg) (inputs : List Input) (now : Nat) : Prop :=
  (∀ r ∈ cfg.required, ∃ i ∈ inputs, i.id = r) ∧
  (∀ i ∈ inputs, i.observedAt ≤ now ∧ now - i.observedAt ≤ cfg.limit i.cls)
inductive State | collecting | analyzing (snap) | validating (snap) (cand)
  | approved (snap) (cand) (at : Nat) | published (snap) (cand) (at : Nat) | rejected (rs)
def step (cfg) : State → Event → State   -- total; any unlisted pair → rejected [InvalidTransition]
```

`approved` stores the exact candidate and snapshot. `Publish` compares them structurally (no hash trust needed) and rechecks `Fresh` at publish time.

**Theorems** (PR 5; CI fails on any `sorry`):
1. `checkAlloc_sound : checkAlloc cfg a = .ok → ValidAlloc cfg a`
2. `checkAlloc_complete : ValidAlloc cfg a → checkAlloc cfg a = .ok` (the checker doesn't reject everything)
3. `checkFresh_sound` and `checkFresh_complete`
4. `Inv`: approved and published states carry a valid allocation, and published states also carry freshness at their publish time
5. `inv_init : Inv .collecting`
6. `step_preserves : Inv s → Inv (step cfg s e)`
7. `reachable_inv : Reachable cfg s → Inv s` (induction on `Reachable`)
8. `published_sound : Reachable cfg (.published snap c t) → ValidAlloc cfg c ∧ Fresh cfg snap t`
9. `publish_requires_match`: from `approved snap c _`, a `Publish snap' c' t` reaches `published` only if `snap' = snap ∧ c' = c`
10. `approved_only_via_validate`: the only transition into `approved` is `Validate` with both checks passing

`Main.lean` builds the `aipm-check` executable: it reads the request JSON from stdin (derived `FromJson`/`ToJson`), folds `step`, and writes the response JSON. `docs/trust_assumptions.md` states the trusted computing base: the JSON parsing glue, Python passing the true snapshot timestamps, trusted clocks and source timestamps, and the Lean compiler.

---

## The PR stack

Workflow: each PR branches from the PR it depends on, with the GitHub base set to that branch. Merge bottom-up using **merge commits, not squash**, so upper PRs don't need rewriting. After a lower PR merges, run `git rebase --update-refs origin/main` on the top branch and force-push with lease. Keep each PR small enough to review in about 15 minutes. Every PR needs one teammate review (this also prepares everyone for Q&A) and must keep CI green.

Dependency tree (number = merge order):

```
main ← PR1 docs ← PR2 strip/rename ← PR3 contracts ─┬─ PR4 lean-spec ← PR5 lean-proofs ← PR6 lean-bridge ─┐
                                                    ├─ PR7 snapshots ← PR8 mcp-servers ──────────────────┼─ PR10 controller ← PR11 reports ← PR12 eval ← PR13 final-docs
                                                    └─ PR9 llm-host ─────────────────────────────────────┘
```

| # | Branch | Owner | Depends on |
|---|---|---|---|
| 1 | `docs/proposal-plan` | E | main |
| 2 | `chore/strip-newsletter` | C | 1 |
| 3 | `feat/contracts` | B (with all) | 2 |
| 4 | `lean/spec-checker` | A | 3 |
| 5 | `lean/proofs` | A (+B) | 4 |
| 6 | `feat/lean-bridge` | B | 4 (rebase on 5) |
| 7 | `feat/snapshots` | C | 3 |
| 8 | `feat/mcp-servers` | C | 7 |
| 9 | `feat/llm-host` | D | 3 |
| 10 | `feat/controller` | D | 6, 8, 9 |
| 11 | `feat/reports` | E | 10 |
| 12 | `feat/eval` | E + B | 10 (rebase on 11) |
| 13 | `docs/final` | all | 12 |

Suggested roles (fill in names in `docs/ROLES.md`): **A** Lean specification and proofs. **B** Lean executable, Python bridge, failure injection. **C** Data, snapshots, MCP servers. **D** Model hosting, controller, prompts. **E** Reports, evaluation, report and video lead. With 4 people, B's work is split between A and E.

### PR 1: `docs/proposal-plan`
- Add `proposal/proposal.pdf` and `architecture.png`, `docs/PLAN.md` (this plan), `docs/ROLES.md`, and a `CONTRIBUTING.md` explaining the stacked-PR workflow.
- Acceptance: the proposal is visible at the repo root level.

### PR 2: `chore/strip-newsletter`
- Delete `draft.py`, `verify.py`, `publish.py`, `notify_slack.py`, `notify_telegram.py`, `formatting.py`, `scorecard.py`, `context.py`, `storage/`, `issues/`, `launchd/`, `scripts/{daily,intraday}.sh`, `scripts/{run_issue,trigger_alert,run_snapshot}.py`, `deploy/modal_app.py`, `docs/{book,regime_state,scheduling}.md`, `config/triggers.yaml`, and the tests for those modules (`test_storage`, `test_scorecard`, `test_formatting`, `test_context`, `test_triggers`). Git history keeps all of it.
- Move `src/fable_macro/` to `src/aipm/` and keep `config.py`, `resilience.py` and `ingest/*` unchanged apart from import paths. Add `aipm.ingest.REGISTRY`, which maps each module to its MCP server. Delete `triggers.py`, which imported the storage layer; PR 7 ports its pure evaluators from `git show d1dfae0:src/fable_macro/triggers.py`.
- `pyproject.toml`: drop `supabase` and `markdown`. Add `mcp`, `jinja2` and `hypothesis` (dev). `.env.example`: remove Supabase, Grok, Slack and Telegram; add `LLM_*`.
- Add GitHub Actions for Python: `uv sync`, then `uv run pytest`. Tests are offline only; the remaining ingest tests already use `responses` mocks.
- Stub the README with the new one-paragraph description.
- Acceptance: `uv run pytest` passes with no network access and no Supabase.

### PR 3: `feat/contracts` (merge today; unblocks every track)
- `config/portfolio.yaml`, `src/aipm/models.py` (Pydantic `Candidate`, `ManifestInput`, `CheckerRequest`, `CheckerResponse`, `Reason` enum), `schemas/*.json` generated from the models, and `tests/fixtures/{valid_candidate,snapshot_min}.json`.
- Add the universe ETFs to `config/sources.yaml` `market_prices.tickers` (SPY, QQQ, IWM, EFA, IEF, GLD; TLT, LQD and HYG are already there). Add the Fed RSS feeds to `rss_wires.feeds` (federalreserve.gov `press_all.xml`, `speeches.xml`, `press_monetary.xml`; verified 2026-12-03, items reach back to early October).
- Acceptance: the fixtures validate against the schemas, and the team signs off on the contracts.

### PR 4: `lean/spec-checker`
- `lean/` Lake project with `Types`, `Allocation` (`checkAlloc`), `Freshness` (`checkFresh`), `Workflow` (`State`, `Event`, `step`), `Json`, and `Main.lean` (the `aipm-check` executable).
- `example … := by decide` unit checks for each rejection reason.
- CI job: `leanprover/lean-action`, `lake build`.
- Acceptance: `echo '<fixture>' | lake exe aipm-check` returns `PUBLISHED`, and the tampered fixture returns `REJECTED [CandidateChanged]`.

### PR 5: `lean/proofs`
- `Aipm/Proofs/{Allocation,Freshness,Workflow}.lean` with theorems 1–10 above.
- CI fails if `grep -rn "sorry\|admit" lean/Aipm` finds anything. CI also runs `#print axioms published_sound` and requires only the standard axioms.
- `docs/lean_spec.md` gives each property in natural language next to its theorem name, which can go straight onto the presentation slides.
- Acceptance: `lake build` is green with zero `sorry`.

### PR 6: `feat/lean-bridge`
- `src/aipm/checker.py`: `run_checker(request) -> CheckerResponse`, which calls the binary via subprocess with a timeout and records latency.
- `src/aipm/oracle.py`: an independent Python reimplementation of `ValidAlloc`, `Fresh` and `step`, used only for evaluation.
- `tests/test_differential.py`: Hypothesis generates about 1,000 random candidates and event traces, and Lean and the oracle must agree. The test is skipped if the binary isn't built.
- Acceptance: the differential test passes, and CI builds Lean before running pytest.

### PR 7: `feat/snapshots`
- `src/aipm/snapshot.py` runs every module in `aipm.ingest.REGISTRY` (each fails independently, with the failure recorded in `coverage_notes`), normalizes the rows, and writes `snapshots/<as_of>/`. The file layout and the per-source `observed_at` rules are in the module docstring. Every data row carries its `input_id`.
- **`observed_at` is source time.**
  - yfinance bars: the 16:00 ET close.
  - FRED: the observation's **initial-release date from ALFRED** (`output_type=4`, `realtime_end=as_of`). `fred.fetch_series` gained `realtime_*`, `observation_end` and `output_type` parameters.
  - Sources without release timestamps (BLS, EIA, Treasury, OFR, NY Fed ACM, GPR, CFTC): a documented upper-bound publication-lag rule, recorded per row in `release_basis`.
  - News: the feed `pubDate`.
  - Calendar and OFAC: the as-of cutoff (`reference` class).
- **The manifest holds the citable subset:** the latest observation of each series key, plus any observation still within its freshness limit, plus every news, calendar and sanctions item and every feature. Older history stays in the data files with its `input_id` for features and context.
- **Point-in-time as-of mode** (`--as-of YYYY-MM-DD`) keeps rows with `observed_at` ≤ 23:59:59 ET on that date. The Federal Register query is capped at that date. This PR also fixes its term query: the API wants `|`, not `OR`, and the old query matched only 21 documents in total. The Fed RSS feeds reach back to early October, while the wire feeds only return recent items, which the manifest records.
- `src/aipm/features.py` computes 1-, 5- and 20-day returns, 20-day volatility, the 252-day drawdown, the 60-day z-score (ported from the evaluators in the deleted `triggers.py`), macro changes per class, and curve slopes (10s2s, 30s10s, 10y minus fed funds). **Each feature is a citable input** (`FEAT:<subject>:<name>@<date>`) that lists the input_ids it was computed from.
- Lookbacks: 260 trading days for prices, 2 years for daily macro, 5 years for other macro, 26 weeks for CFTC (stored wide, one row per input), 90 days for crypto, 30 days for news. A live smoke run without FRED/EIA produced **3.2 MB** (1.6 MB of it prices for 87 tickers), so expect about 3.5 MB with FRED.
- **Do this immediately:** start live daily capture (Dec 4–9) and backfill as-of snapshots for 20 trading days in Oct–Nov 2026: `uv run python -m aipm.snapshot --as-of <date>` (needs `FRED_API_KEY`; `EIA_API_KEY` is optional).
- Acceptance: 20 or more snapshot directories are committed, each with a manifest that validates against the schema.

### PR 8: `feat/mcp-servers`
- Three stdio MCP servers in `src/aipm/mcp_servers/`, built on the official `mcp` SDK v2, where FastMCP is now `MCPServer`. They read only from the snapshot directory given by `AIPM_SNAPSHOT`, so the model cannot see data outside the frozen snapshot. `src/aipm/mcp_servers/README.md` covers running them and the Inspector.
  - **prices:** `list_assets(group?)`, `get_prices(ticker, lookback)`, `get_features(ticker)`, `get_market_context()` (indices, VIX, dollar, FX, futures), `get_movers()`, `get_crypto()`, `get_prediction_markets()`
  - **news:** `get_headlines(since?, sources?, limit)`, `get_fed_communications(limit)`, `get_regulatory(since?, limit)` (Federal Register, Congress, OFAC), `get_calendar(days_ahead)`
  - **macro:** `list_series(prefix?)`, `get_series(id, lookback)`, `get_macro_dashboard()` (latest value, key change and freshness per headline series, plus curve slopes), `get_positioning(market?, limit)` (CFTC net positions and week-over-week change), `get_liquidity()` (Fed balance sheet, RRP, SOFR, OFR repo, term premium, debt, recent auctions)
- Every returned item includes its `input_id`, `observed_at`, `age_d`, `stale` and `citable` (whether the id is in the manifest). Replies are compact one-line JSON with capped lists and rounded numbers.
- Tests call every tool through the SDK's in-memory `Client` against `tests/fixtures/snapshot_small/`, a synthetic snapshot written by `tests/fixtures/build_snapshot_small.py` through the real pipeline.
- Acceptance: all tools return fixture data in tests.

### PR 9: `feat/llm-host`
- `deploy/vllm_qwen.py`: a Modal `@modal.web_server` running vLLM with the flags above, model weights in a Modal Volume, and the API key from a Modal Secret.
- `src/aipm/llm.py`: `get_client()` and `chat(messages, tools=None, schema=None)`, configured from the `LLM_*` env vars.
- `scripts/llm_smoke.py`: one tool call and one JSON-schema call.
- README section on swapping models (Ollama, the HF router, any OpenAI-compatible endpoint).
- Acceptance: the smoke script passes against Modal and against local Ollama.

### PR 10: `feat/controller` (the three tracks join here)
- `src/aipm/controller.py run(as_of, sources={prices,news,macro}, use_checker=True)`:
  1. **COLLECTING:** start the MCP servers selected by `sources` and load the manifest.
  2. **ANALYZING:** run the tool-call loop (convert MCP `list_tools` output to OpenAI tool definitions, maximum 8 tool rounds), then make a final `response_format=json_schema` call for the `Candidate`, and parse it with Pydantic. Allow one retry on a parse failure, then `Fail(MalformedCandidate)`.
  3. Build the event trace and call `checker.run_checker`. Publish only if the result is `PUBLISHED`.
- `use_checker=False` is the evaluation baseline: it publishes anything that parses.
- Prompts live in `prompts/`. They state the universe, tell the model to use integer basis points, cite `input_id`s, treat headlines as leads rather than facts, and never mention workflow state.
- CLI: `uv run python -m aipm.controller --as-of 2026-11-20 [--sources prices] [--no-checker]`.
- Acceptance: running against 3 snapshots end to end produces a mix of `PUBLISHED` and `REJECTED` results with a trace for each.

### PR 11: `feat/reports`
- `src/aipm/report.py` with Jinja2 templates writes `reports/<as_of>.md` and `.html`. Each report includes a market-landscape summary, a weights table and bar chart (inline SVG), a cash remainder, evidence with source URLs and observation dates, and the Lean trace and state. A rejected day shows the rejection reasons and no weights.
- `reports/index.html` lists all days.
- Acceptance: sample reports for all 20 snapshots are committed.

### PR 12: `feat/eval`
- `eval/failure_cases/`: 30 JSON cases, each with `expected_reason`. Coverage:
  - stale price, news and macro inputs (one each, just over the limit, plus one exactly at the limit, which must be accepted)
  - future timestamp
  - missing required ETF price, missing macro series, no Fed headline
  - negative weight, weight of 10001, totals of 10001 and 15000, unknown asset, duplicate asset, float weights, missing fields, malformed JSON
  - candidate weight changed after approval, asset added after approval, snapshot input swapped after approval
  - expiry between approval and publish, publish without validate, a second publish after publish
  - model output that includes a `"state"` field, cited unknown evidence, cited stale evidence
- `eval/run_eval.py` runs:
  - **E1 safety:** the 30 cases and the 20 model runs, with and without the checker. It reports the invalid-publication rate (judged by `oracle.py`) and the distribution of rejection reasons.
  - **E2 false rejections:** acceptance rate on valid candidates (the model's valid outputs plus about 10 hand-written valid ones, including edge cases such as exactly 10,000 bps and 100% cash).
  - **E3 latency:** p50 and p95 per stage (collect, model, Lean).
  - **E4 evidence ablation:** `prices` vs `prices+macro` vs `all` on 8 snapshots. Automatic metrics are citation validity, cited-number fidelity against the snapshot, and number of distinct sources cited. Manual labels: two raters score relevance, faithfulness and specificity from 1 to 5 in `eval/labels/*.csv`, and we report agreement between them.
  - Optional stretch: next-5-day realized return compared with 60/40, clearly labeled as not statistically meaningful at n=20.
- Outputs go to `eval/results/{summary.md,*.csv,*.svg}`.
- Acceptance: one command regenerates every number cited in the report.

### PR 13: `docs/final`
- Full README covering setup (uv, elan/Lake, Modal, `.env`), architecture, a quickstart with an offline replay against a committed snapshot (no API keys needed apart from the LLM), and how to reproduce the evaluation.
- Also add `docs/trust_assumptions.md`, the final report PDF (sections: introduction, data and technologies, methods, results, references; 10 pages maximum), slides, and the video link.

---

## Schedule

| Day | Goals |
|---|---|
| **Thu Dec 3** | PRs 1–3 merged. A starts PR 4, C starts live snapshot capture, D starts the Modal vLLM deployment. |
| **Fri Dec 4** | PR 4 merged. PR 7 (with backfill) and PR 9 merged. B starts PR 6, A starts PR 5. |
| **Sat Dec 5** | PRs 5, 6 and 8 merged. PR 10 opened, and the first end-to-end run works. |
| **Sun Dec 6** | PR 10 merged, rough PR 11 reports, first E1 numbers. Slides done. Each member presents another member's part (Q&A prep). Record a backup demo video. |
| **Mon Dec 7** | **Presentation**: live demo of a single replayed day plus one injected failure (with the recorded backup ready), the theorem list, and early E1 numbers. |
| **Tue–Wed Dec 8–9** | PRs 11 and 12 complete, manual labeling, final numbers. Write the report and record the Zoom video. |
| **Thu Dec 10** | PR 13 merged by noon. Submit the report and email the video link by 5 pm. |

Fallbacks if time runs short:
- Cut the E4 manual labels to 5 snapshots.
- If `step_preserves` resists, prove `published_sound` directly by case analysis on the last step.
- If Modal vLLM is flaky, run the evaluation on Ollama and report the latency caveat.

## Verification

- `uv run pytest`: offline unit, MCP, controller (with a mocked LLM) and differential Lean/oracle tests.
- `cd lean && lake build`: proofs check, and the CI grep confirms zero `sorry`.
- `uv run python scripts/llm_smoke.py`: the endpoint works.
- `uv run python -m aipm.controller --as-of <date>`: inspect `reports/<date>.html`.
- `uv run python eval/run_eval.py`: `eval/results/summary.md` should show 0 invalid publications with the checker, more than 0 without it, every failure case rejected with its expected reason, and every valid case accepted.
