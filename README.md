# AI Portfolio Manager with Verified Allocation Rules

An AI agent (Qwen3-8B behind three MCP servers for prices, news, and macro data) proposes daily ETF and cash allocations with source-linked evidence. A Lean 4 checker and state machine decide what may be published: allocations must use only allowed assets with integer basis-point weights summing to at most 10,000, every required input must be fresh at publication time, and publication requires approval of the exact candidate and data snapshot.

- Documentation: [Mintlify suite](docs/introduction.mdx) · [Quickstart](docs/getting-started/quickstart.mdx) · [Architecture](docs/architecture/overview.mdx)
- Proposal: [proposal/proposal.md](proposal/proposal.md)
- Implementation plan and PR stack: [docs/PLAN.md](docs/PLAN.md)
- Team roles: [docs/ROLES.md](docs/ROLES.md)
- Contributing (stacked PRs): [CONTRIBUTING.md](CONTRIBUTING.md)

> **Documentation:** The implementation, formal guarantees, operations, and evaluation protocol are documented in [docs/](docs/introduction.mdx). Preview the Mintlify suite from `docs/` with `npx mint dev`. The committed evaluation results use synthetic cases; real-model experiment results require collection.

## Development

```bash
cp .env.example .env   # fill in keys as needed
uv sync
uv run pytest
```

## Model endpoint

The controller talks to any OpenAI-compatible Chat Completions endpoint through `src/aipm/llm.py`, configured by three variables in `.env`:

```bash
LLM_BASE_URL=...      # ends in /v1
LLM_MODEL=...
LLM_API_KEY=...       # any non-empty string if the server has no auth
```

Swapping models means changing `LLM_BASE_URL` and `LLM_MODEL`; no code changes.

**Reference deployment: Qwen3-8B on vLLM, on Modal** (`deploy/vllm_qwen.py`). It runs one A10G (about $1.10/hr, billed per second only while up) and scales to zero after 5 idle minutes.

```bash
uv run modal secret create aipm-vllm VLLM_API_KEY=$(openssl rand -hex 24)
uv run modal deploy deploy/vllm_qwen.py
# .env: LLM_BASE_URL=https://<workspace>--aipm-vllm-qwen3-serve.modal.run/v1
#       LLM_MODEL=Qwen/Qwen3-8B
#       LLM_API_KEY=<the VLLM_API_KEY above>
uv run python scripts/llm_smoke.py   # tool-call round trip + Candidate JSON
uv run modal app stop aipm-vllm-qwen3   # stop billing immediately
```

The first request after a cold start waits while weights load (minutes the first time, then 1–3 minutes from the cached Volume). Run `uv run modal run deploy/vllm_qwen.py` to warm it up before a demo.

**Local alternative: Ollama.** `ollama pull qwen3:8b`, then set `LLM_BASE_URL=http://localhost:11434/v1`, `LLM_MODEL=qwen3:8b`, `LLM_API_KEY=ollama`, `LLM_THINKING_CONTROL=reasoning_effort` (Ollama ignores the default `chat_template_kwargs` switch, so without this every call thinks first and runs several times slower). Start the server with `OLLAMA_CONTEXT_LENGTH=16384 ollama serve`: Ollama's default context is much smaller and silently truncates long prompts. If a provider rejects unknown request fields, set `LLM_THINKING_CONTROL=none`.

**Any other OpenAI-compatible endpoint** works the same way, for example the Hugging Face router (`https://router.huggingface.co/v1`), Together or OpenRouter. Hosted providers are not self-hosted, so note that in the report if you use one.

## Running the agent

Prerequisites: a snapshot in `snapshots/<date>/` (`uv run python -m aipm.snapshot --as-of <date>`), the Lean checker built (`cd lean && lake build`), and the `LLM_*` variables pointing at a running endpoint.

```bash
uv run python -m aipm.controller --as-of 2026-11-20 --temperature 0.7                    # full run, Lean decides
uv run python -m aipm.controller --as-of 2026-11-20 --temperature 0.7 --sources prices   # price-only ablation
uv run python -m aipm.controller --as-of 2026-11-20 --temperature 0.7 --no-checker       # baseline: publish anything that parses
uv run python -m aipm.controller --snapshot path/to/snapshot_dir --now 1795000000        # judge at a chosen time
```

**Use `--temperature 0.7` with Qwen3.** The default is 0 so that evaluation runs are reproducible, but Qwen3's model card warns against greedy decoding. At 0, Qwen3-8B often falls into a repetition loop in the final answer and lists the same asset several times, so Lean rejects the candidate (`DuplicateAsset`, often with `TotalOver100`). At 0.7 it published in 3 of 3 runs on 2026-12-02.

What a run's console summary tells you:

- `"tool loop stopped: context budget reached"` in `errors` is normal. The controller stops tool calls before the next reply would overflow the model's context, then asks for the final answer.
- `"tool loop hit the 8-round limit"` means the model spent every round on tools. If you see it often, check that you are on current `main`.
- `TotalOver100` or `UnknownEvidence` from Lean means the model's output broke a rule and the checker did its job. Check the temperature and the Ollama settings above (`LLM_THINKING_CONTROL=reasoning_effort`, and `ollama ps` showing a 16384 context) before blaming the model.
- With `--no-checker`, `final_state` is `published` whatever the model says; `oracle` and `oracle_reasons` show what Lean would have decided.

Each run starts the requested MCP servers over stdio against that snapshot, lets the model call tools (at most 8 rounds), asks for a `Candidate` constrained to its JSON schema, and sends the events to the Lean checker. Only a `published` verdict from Lean publishes. If the checker can't be run, the result is a rejection. The full record goes to `runs/<as_of>/<run_id>.json` (`RunResult`, schema in `schemas/run_result.schema.json`). It includes the candidate, Lean's trace, the Python oracle's verdict, every tool call with the input_ids it returned, per-stage latency and token usage. Historical snapshots are judged at 23:59:59 New York time on their own date unless `--now` is given. Prompts live in `prompts/`.

## Live demo

```bash
./demo.sh warmup   # before presenting: preflight checks, start Ollama if needed, load the model for 2 hours
./demo.sh          # warm up, open the report index, then a narrated live run on the latest snapshot
./demo.sh run      # the live run only; pass a date to pick a snapshot
```

`--live` (which `demo.sh` uses) narrates a controller run for an audience: each tool call as the model makes it, a spinner and timer while the model works, the Lean trace, a verdict box with rejection reasons in plain English, the allocation as a table, and the rationale. It replaces the JSON summary; the run record is the same. A full local run takes several minutes, mostly in the model, so start it before you talk through the existing reports. Each run resets Ollama's keep-alive to its default, so run `./demo.sh warmup` again shortly before presenting if you rehearse.

## Daily reports

```bash
uv run python -m aipm.controller --as-of 2026-11-20 --temperature 0.7 --report   # run, then render the report
uv run python -m aipm.report runs/2026-11-20/<run_id>.json     # render one existing run
uv run python -m aipm.report --all runs/                       # render every run and the index
```

Reports go to `reports/<as_of>/<run_id>.html` (and `.md`), with `reports/index.html` listing every rendered run, newest first. A published report shows the market landscape (the model's rationale), the allocation by asset class with a chart and the cash remainder, the cited evidence with its source, observation time and age, and the Lean trace. A rejected report shows only the rejection reasons; the rejected candidate appears collapsed and labelled "not published". All model text is escaped. Two synthetic examples (one published, one rejected) are in [reports/samples/](reports/samples/index.html); regenerate them with `uv run python tests/fixtures/build_sample_reports.py`.

## Layout

| Path | Contents |
|---|---|
| `src/aipm/ingest/` | 18 data-source fetchers (yfinance, FRED, BLS, EIA, Treasury, CFTC, RSS, Federal Register, ...), each returning a DataFrame. `REGISTRY` maps each to its MCP server. |
| `config/sources.yaml` | Which series, tickers, and feeds each fetcher pulls |
| `config/portfolio.yaml` | Asset universe, freshness limits, required inputs (shared with the Lean checker) |
| `src/aipm/models.py` | Data contracts: model output (`Candidate`), snapshot manifest, Lean checker request/response |
| `schemas/` | JSON Schemas generated from `models.py` (`uv run python -m aipm.models`) |
| `tests/fixtures/` | Worked contract examples, including the expected Lean checker output |
| `docs/data_sources.md` | Known fragility of individual sources |
