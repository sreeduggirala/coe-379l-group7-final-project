# AI Portfolio Manager with Verified Allocation Rules

Final project report

## Introduction and project statement

The AI Portfolio Manager combines market prices, news, and macroeconomic observations to propose daily portfolio allocations with source-linked explanations. Its central design separates generating a proposal from authorizing its publication. A language model selects evidence and proposes weights; an independently implemented Lean 4 checker determines whether the proposal satisfies the configured allocation, freshness, and workflow rules. In the checked path, a proposal becomes a published allocation only after this checker accepts it. [1–3]

The project addresses a practical problem in tool-using AI systems: a plausible explanation is not sufficient evidence that an output obeys operational constraints. A model can produce negative weights, exceed the available capital, cite missing observations, or rely on expired information. Validating the JSON format alone does not resolve these failures. The project therefore asks whether a flexible model-driven analysis process can operate behind a precise, executable publication policy whose core logic is formally verified.

The implemented universe contains 63 US-listed assets across nine groups: broad US equity, sectors, industries and themes, international equity, fixed income, commodities, spot cryptocurrency ETFs, mega-cap stocks, and the US dollar. Cash is the unallocated remainder. All explicit weights are long-only integer basis points, where 10,000 basis points represents the full portfolio. The groups organize prompts and reports; they do not impose diversification or concentration limits. [2]

The initial proposal envisioned a smaller ETF universe and Alpha Vantage prices. The implementation uses yfinance and a broader ingestion pipeline while retaining the original separation between model analysis and verified authorization. It also adds the rule that each positively weighted asset must have a fresh price. An unavailable quote for an unheld asset therefore does not automatically prevent publication. [1, 2]

The completed safety experiment demonstrates the value of this separation on controlled failures: the unchecked baseline makes invalid publications in 24 of 30 injected failure cases, while the Lean-controlled path makes none. All ten valid control cases publish successfully. These results establish behavior under the tested rules and failure cases; they do not establish profitable allocations, superior forecasts, or the usefulness of model explanations in live markets. [10]

## Data sources and technologies used

### Data sources and coverage

Eighteen ingestion modules normalize external data into snapshot files. Three Model Context Protocol (MCP) servers subsequently expose those files to the model. The servers do not fetch live data during analysis: each run operates against a fixed snapshot directory. This separates potentially unreliable collection from repeatable analysis. [4, 5]

| Data family | Implemented sources and modules | Role in the system |
|---|---|---|
| Market prices and context | yfinance prices and market movers; optional Databento futures | Asset prices, historical context, market breadth, and numerical features |
| Additional market indicators | Cryptocurrency flow and market data adapters; Kalshi market prices | Supplemental context exposed by the prices server |
| News and policy | Federal Reserve and financial-wire RSS; Federal Register; Congress.gov | Headlines, policy communications, regulation, and legislation |
| Events and sanctions | Catalyst calendar; OFAC sanctions adapter | Scheduled events and reference information |
| Economic indicators | FRED and ALFRED; BLS; EIA | Rates, inflation, employment, growth, and energy series |
| Treasury and liquidity | Treasury FiscalData; NY Fed term-premium data; dealer/repo data adapters | Auctions, debt, term premium, and liquidity context |
| Positioning and geopolitical context | CFTC Commitments of Traders; Geopolitical Risk Index | Positioning and geopolitical indicators |

The ingestion registry and `config/sources.yaml` define implemented coverage, not a guarantee that every source contributes to every snapshot. Fetch failures and empty results are recorded in manifest coverage notes. For example, the saved December 2 snapshot records an unavailable EIA API key, while several other adapters return no rows. Historical news coverage is also thinner than live coverage because RSS feeds expose only a limited recent window. The December 2 manifest records 114 news items, including 29 Federal Reserve items. [4, 6]

Each citable observation has an identifier, series key, freshness class, timestamp, source URL, and content-hash metadata. Snapshot files preserve the underlying prices, macro observations, positioning, news, calendar information, and computed features. Older history may remain available for context without being eligible for direct citation. The manifest identifies which observations are citable. FRED and ALFRED access uses the Federal Reserve Bank of St. Louis API. [3–5, 16]

The reviewed checkout contains 20 historical snapshots from November 4 through December 2, 2026. They contain between 1,094 and 1,477 manifest inputs. All 20 contain the six required key identities: `PRICE:SPY`, `FRED:DGS10`, `FRED:DFF`, `FRED:CPIAUCSL`, `FRED:UNRATE`, and `NEWS:FED`. Presence alone does not establish freshness or guarantee that a particular candidate will publish. [2, 6]

### Software stack

Python 3.12 or later implements collection, numerical features, data contracts, model orchestration, evaluation, and reporting. The project uses pandas for tabular data, Pydantic for strict contracts and generated JSON Schemas, YAML for configuration, and Jinja2 for HTML and Markdown reports. `uv` manages the Python environment, while pytest, Hypothesis, and HTTP-response fixtures support automated verification. [3, 12]

MCP provides the interface between the controller and its three snapshot-backed servers. The implementation exposes 16 tools: seven for prices, four for news, and five for macroeconomic data. Tool results include snapshot identity and relevant provenance fields so the model can cite specific inputs. MCP itself is a standard for connecting AI applications to external tools and data systems. [5, 14]

The reference model is Qwen3-8B, served through an OpenAI-compatible Chat Completions interface. The repository includes a Modal deployment using vLLM, a 16,384-token context limit, tool-call parsing, and an authenticated endpoint. A local Ollama configuration is also supported, including a provider-specific `reasoning_effort` control for disabling thinking on structured calls. The project uses a pretrained model; its AI development consists of prompts, tool interfaces, orchestration, and evaluation rather than model training or fine-tuning. [7, 15]

Lean 4 implements the executable rules, workflow, and proofs. The repository pins Lean `v4.36.0` and builds an `aipm-check` executable with Lake. The checker exchanges JSON with Python through standard input and output. The proof development does not use Mathlib, custom axioms, or unfinished `sorry` proofs. An axiom audit checks the dependencies of the headline theorems. [8, 13]

## Methods employed

### Snapshot construction and numerical features

The collection pipeline normalizes heterogeneous sources and assigns publication or observation times before applying a snapshot cutoff. Historical snapshots use 23:59:59 in the America/New_York time zone on their selected date. Price bars receive documented close-time conventions; news uses source publication fields; FRED observations use ALFRED initial-release information where available. Other macro sources use explicit publication-lag rules when exact release times are unavailable. Calendar and OFAC reference rows are an exception: their timestamp represents the snapshot cutoff because the source rows do not provide a suitable publication time. [4]

These conventions support temporal filtering, but they do not make all source history an exact reconstruction of what was available at the time. Publication lags are assumptions, feeds may omit older items, and some providers can revise historical values. Coverage notes and release-basis fields preserve these distinctions. In particular, freshness checks establish consistency with the supplied timestamps; they cannot prove that a provider supplied a correct timestamp or unrevised value.

Numerical features are computed in Python before the model analyzes them. Price features include one-, five-, and twenty-observation percentage changes, annualized twenty-day realized volatility, drawdown relative to the trailing 252 observations, and a sixty-observation z-score. Macro features include absolute and percentage changes with lookbacks chosen by frequency, together with selected yield-curve spreads. Each feature has its own citable identifier and records the inputs used to calculate it. This lets an explanation cite a calculated return or spread directly instead of depending on arithmetic performed by the language model. [4]

### Model and controller workflow

The controller opens the requested MCP servers against one snapshot and gives the model the available tools, asset universe, and analysis instructions. It permits at most eight tool rounds by default and also enforces an estimated context budget. The model then returns a structured `Candidate` containing the date, weights, rationale, and evidence claims. A malformed final response receives one retry with the validation error. [3, 7]

The candidate contract deliberately keeps weights as a list of asset/weight pairs. A JSON object would collapse repeated asset keys during parsing, concealing duplicates from the checker. Basis points are strict integers: a floating-point weight fails parsing, while a negative integer reaches Lean and is rejected by the allocation rule. Additional fields are forbidden, so a model cannot add a field declaring itself approved. [3]

For a parsed candidate, the controller constructs the sequence `collected → analyzed → validate → publish`. It submits the configured rules, selected snapshot metadata, candidate, and events to Lean. A missing executable, timeout, or invalid checker response causes rejection. The controller also runs an independent Python oracle to record a comparison verdict, but that oracle does not authorize publication in the checked path. [7]

Run records include the candidate, checker trace, oracle verdict, tool calls, token usage, errors, and stage latencies. The report renderer turns these records into HTML and Markdown. Accepted reports display allocation weights, cash, evidence, and the workflow trace. Rejected candidates are identified as unpublished rather than presented as approved allocations. [9]

### Allocation and freshness rules

For each explicit asset weight, Lean requires an allowed asset, no duplicate asset entry, and `0 <= weight_bps <= 10000`. It also requires `sum(weights_bps) <= 10000`. Cash is calculated as `10000 - sum(weights_bps)`. The policy permits all cash, a single asset at 100%, and an empty evidence list; these are tested valid cases. It does not enforce diversification, a minimum number of citations, or the financial quality of a rationale. [2, 8, 10]

Freshness requires the configured mandatory keys, a price for every positively weighted asset, no future-dated checked inputs, and timestamps within the applicable age limit. Every cited identifier must belong to the checked snapshot. Current limits are four calendar days for daily data, seven for news, ten for weekly data, forty-five for monthly data, 120 for quarterly data, and seven for reference information. Unknown freshness limits fail closed. [2, 8]

The controller reduces the full manifest to the latest observation of each required key, the latest price of each held asset, and all cited inputs before submitting it to Lean. Thus, unused historical context does not cause rejection merely because it is old. The guarantee applies to this submitted set rather than to every historical row the model could inspect. Feature provenance is recorded, but the theorem does not recursively verify the numerical derivation or historical dependencies of every feature. [3, 4, 8]

### Workflow integrity and formal proofs

The state machine begins in `collecting`, progresses through `analyzing`, `validating`, and `approved`, and reaches either `published` or `rejected`. Approval stores the exact candidate and checker snapshot. Publication requires structural equality with those approved values and reruns the allocation and freshness checks at publication time. Changing the candidate or snapshot invalidates approval; data that expires after validation cannot be published successfully. Terminal states absorb subsequent events, preventing a second publication. [8]

The allocation and freshness proofs establish equivalence between their executable checks and declarative specifications. `allocReasons_eq_nil_iff` characterizes allocation acceptance, and `freshReasons_eq_nil_iff` characterizes freshness acceptance. Workflow proofs establish an invariant preserved by every transition and then show that every reachable published state satisfies allocation validity and freshness. `run_published_sound` connects this result to the event-processing function used by the executable. [8]

These proofs cover the Lean definitions and transitions. The wider system still trusts JSON serialization, the Python controller, supplied configuration and timestamps, correspondence between the files read by tools and the submitted snapshot metadata, and the Lean/compiler toolchain. Content hashes travel with snapshot metadata, but readers do not recompute all payload hashes when loading a snapshot. Structural equality therefore detects changes in submitted metadata; it is not a complete defense against arbitrary file tampering outside that boundary. [3, 5, 8]

### Evaluation design

The completed controlled experiment contains 30 injected failure cases and ten valid cases. Each starts from synthetic contract fixtures, then changes the candidate, input data, or event sequence. Failure categories cover allocation errors, freshness and missing data, malformed model output, and workflow-integrity violations. Valid controls include boundary weights, exact freshness limits, all cash, a single fully invested asset, and an unpriced but unheld asset. [10]

The unchecked baseline publishes any parseable candidate supplied to a publication event. The checked path uses Lean. An independently written Python oracle judges the requests; the evaluation also counts repeat publication as invalid. Because malformed JSON cannot become a candidate, neither arm publishes those six cases. This baseline isolates the effect of semantic and workflow checking after parsing, rather than comparing Lean against an alternative production risk system. [10]

The broader evaluation harness defines four model-run arms: all sources with Lean, all sources without Lean, prices only with Lean, and prices plus macro with Lean. It records invalid-publication rates, malformed-output rates, stage latency, tokens, and allocation concentration. A same-candidate counterfactual complements separate model samples. Evidence evaluation combines citation presence and freshness, source diversity, a numerical matching heuristic, and blinded human ratings of relevance, faithfulness, and specificity. Pairwise quadratic-weighted Cohen’s kappa is implemented for rater agreement. These model-run and human-labeling protocols are implemented, but their completed empirical results are not part of the reviewed artifacts. [11]

## Results

### Controlled safety and acceptance

The saved evaluation produces the following results. Percentages use failure cases as the denominator unless otherwise stated. [10]

| Measure | Result |
|---|---:|
| Injected failure cases | 30 |
| Valid control cases | 10 |
| Failure cases with an invalid unchecked publication | 24/30 (80%) |
| Failure cases with an invalid Lean-controlled publication | 0/30 (0%) |
| Failure cases matching the expected reason outcome | 30/30 |
| Valid cases published by Lean | 10/10 (100%) |
| False rejections among the valid controls | 0/10 (0%) |
| Lean/Python oracle agreement | 40/40 |

The reduction is 80 percentage points on this deliberately constructed failure set. It is not an estimate of the frequency of invalid outputs from Qwen3-8B in normal use. The valid controls show that the checker accepts the intended boundaries rather than achieving safety by rejecting every candidate.

| Failure category | Cases | Invalid unchecked publications | Invalid Lean-controlled publications |
|---|---:|---:|---:|
| Allocation | 7 | 7 | 0 |
| Freshness and evidence | 11 | 11 | 0 |
| Workflow integrity | 6 | 6 | 0 |
| Malformed output | 6 | 0 | 0 |

Twenty-nine failure cases end in the rejected state. The remaining case, `double_publish`, first performs a valid publication and then attempts another. Lean retains the first published state and records the second event as `InvalidTransition`; the unchecked baseline publishes twice. Consequently, zero invalid Lean publications is compatible with one failure scenario having a final state of `published`. The six malformed cases explain why the baseline’s invalid-publication rate is 80%, rather than 100%. [10]

### Checker performance and integration artifacts

The saved benchmark reports checker latency of 16.9 ms at the median, 17.6 ms at the 95th percentile, and 17.6 ms maximum. Each measurement includes process creation after an unrecorded warm-up call. These are measurements from the saved synthetic-case experiment, not full model-run latency or a cross-machine performance guarantee. [10]

The repository includes the Lean proofs and executable, generated contract schemas, 20 historical snapshots, three MCP servers, the controller and model adapter, evaluation tooling, and two sample reports. The sample reports use a scripted fake model and synthetic data: one demonstrates a valid publication, and the other rejects a 110% allocation. Their allocations, token counts, and timings are demonstrations of the reporting path, not observations of a live model’s investment behavior. [6, 9]

Automated verification includes strict-contract tests, Lean fixture comparisons, property-based differential testing of Lean against the Python oracle, controller tests, MCP tests, report tests, and evaluation-command tests. Differential testing generates boundary values and altered event sequences, comparing the complete checker responses rather than only the final state. Validation of the reviewed implementation completed with **269 tests passing in 47.38 seconds**, with the Lean executable available and no skipped tests reported. A fresh `lake build` also completed successfully across 36 jobs, including the proof axiom audit. These checks validate implementation and integration behavior; the saved experimental latency figures above come from a separate evaluation run. [8, 12]

### Interpretation and remaining limits

The strongest supported result is a verified publication boundary combined with observed agreement between its Lean and Python implementations on the controlled cases. The project also provides the infrastructure needed to evaluate evidence-based model behavior reproducibly. It does not yet establish that adding news and macro data improves explanations: that conclusion requires the model-run ablation and completed human ratings. It also reports no portfolio backtest, realized return, drawdown, transaction-cost analysis, or risk-adjusted performance result. [10, 11]

Several implementation boundaries affect how the system should be interpreted. Freshness and evidence existence do not establish that a claim accurately describes an observation. Historical cutoff filtering does not eliminate all revision or publication-lag uncertainty. The controller’s default judgment time is the snapshot date’s end-of-day cutoff, including when a live snapshot is supplied; a caller must provide an appropriate `now` value when testing actual wall-clock freshness. Snapshot metadata and the Python-to-Lean integration remain trusted components. [3, 4, 7, 8]

The resulting contribution is a working architecture in which a language model can propose and explain an allocation while a separately specified, machine-checked policy governs publication. The controlled results support that safety objective. The next empirical step is to execute the existing multi-arm model protocol and human evaluation, preserving the distinction between formally enforced constraints, observed model quality, and financial outcomes.

## References

1. Project proposal. [AI Portfolio Manager with Verified Allocation Rules](../proposal/proposal.md).
2. Portfolio mandate and rules. [`config/portfolio.yaml`](../config/portfolio.yaml).
3. Shared contracts and checker snapshot construction. [`src/aipm/models.py`](../src/aipm/models.py); [generated schemas](../schemas/).
4. Data pipeline. [Ingestion registry](../src/aipm/ingest/__init__.py); [source configuration](../config/sources.yaml); [snapshot builder](../src/aipm/snapshot.py); [feature calculations](../src/aipm/features.py); [source limitations](../docs/data_sources.md).
5. Snapshot-backed tools. [MCP server interface](../src/aipm/mcp_servers/README.md); [snapshot store implementation](../src/aipm/mcp_servers/_store.py).
6. Historical data artifacts. [Saved snapshots](../snapshots/); [December 2 manifest and coverage notes](../snapshots/2026-12-02/manifest.json). Counts in this report refer to the 20 historical manifests in the reviewed checkout.
7. Model orchestration and deployment. [Controller](../src/aipm/controller.py); [model client](../src/aipm/llm.py); [Modal/vLLM deployment](../deploy/vllm_qwen.py); [prompts](../prompts/).
8. Formal specification and implementation. [Specification and trusted assumptions](../docs/lean_spec.md); [Lean checker guide](../lean/README.md); [allocation](../lean/Aipm/Allocation.lean); [freshness](../lean/Aipm/Freshness.lean); [workflow](../lean/Aipm/Workflow.lean); [proofs](../lean/Aipm/Proofs/); [toolchain](../lean/lean-toolchain).
9. Reporting artifacts. [Renderer](../src/aipm/report.py); [sample report index](samples/index.html); [synthetic sample generator](../tests/fixtures/build_sample_reports.py).
10. Completed controlled evaluation. [Results summary](../eval/results/summary.md); [case-level measurements](../eval/results/cases.csv); [case generator](../eval/build_cases.py); [evaluation runner](../eval/run_eval.py).
11. Model-run and evidence-evaluation protocol. [Evaluation guide](../eval/README.md); [model-run analysis](../eval/model_runs.py).
12. Dependencies and tests. [Python project configuration](../pyproject.toml); [locked environment](../uv.lock); [test suite](../tests/); [differential tests](../tests/test_differential.py); [CI workflow](../.github/workflows/ci.yml).
13. Avigad, J., de Moura, L., Kong, S., and Ullrich, S., with the Lean community. [Theorem Proving in Lean 4](https://lean-lang.org/theorem_proving_in_lean4/). Background reference for Lean’s proof system; the project’s pinned version is specified separately in its toolchain file.
14. Model Context Protocol. [What is the Model Context Protocol](https://modelcontextprotocol.io/docs/getting-started/intro). Official protocol overview.
15. Qwen team. [Qwen3-8B model card](https://huggingface.co/Qwen/Qwen3-8B). Official model reference.
16. Federal Reserve Bank of St. Louis. [FRED API documentation](https://fred.stlouisfed.org/docs/api/fred/). Official documentation for FRED and ALFRED data access used by the economic-data adapter.
