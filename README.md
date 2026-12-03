# AI Portfolio Manager with Verified Allocation Rules

An AI agent (Qwen3-8B behind three MCP servers for prices, news, and macro data) proposes daily ETF and cash allocations with source-linked evidence. A Lean 4 checker and state machine decide what may be published: allocations must use only allowed assets with integer basis-point weights summing to at most 10,000, every required input must be fresh at publication time, and publication requires approval of the exact candidate and data snapshot.

- Proposal: [proposal/proposal.md](proposal/proposal.md)
- Implementation plan and PR stack: [docs/PLAN.md](docs/PLAN.md)
- Team roles: [docs/ROLES.md](docs/ROLES.md)
- Contributing (stacked PRs): [CONTRIBUTING.md](CONTRIBUTING.md)

> **Status:** under construction. Setup, quickstart, and evaluation instructions land in the final PR of the stack.

## Development

```bash
cp .env.example .env   # fill in keys as needed
uv sync
uv run pytest
```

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
