# MCP servers

Three stdio MCP servers (official `mcp` Python SDK v2, `MCPServer`) expose one
frozen snapshot directory to the model. They **never fetch anything**: they
read only the directory named by `AIPM_SNAPSHOT`, so the model sees exactly
what the Lean checker sees.

| Server | Module | Tools |
|---|---|---|
| prices | `aipm.mcp_servers.prices` | `list_assets(group?)`, `get_prices(ticker, lookback=20)`, `get_features(ticker)`, `get_market_context()`, `get_movers()`, `get_crypto()`, `get_prediction_markets()` |
| news | `aipm.mcp_servers.news` | `get_headlines(since?, sources?, limit=15)`, `get_fed_communications(limit=15)`, `get_regulatory(since?, limit=15)`, `get_calendar(days_ahead=30)` |
| macro | `aipm.mcp_servers.macro` | `list_series(prefix?)`, `get_series(series_id, lookback=12)`, `get_macro_dashboard()`, `get_positioning(market?, limit=15)`, `get_liquidity()` |

## Run

```bash
export AIPM_SNAPSHOT=snapshots/2026-11-20          # any snapshot directory
uv run python -m aipm.mcp_servers.prices           # or .news / .macro
```

Inspect one interactively with the MCP Inspector (needs Node):

```bash
npx @modelcontextprotocol/inspector \
  -e AIPM_SNAPSHOT=$PWD/tests/fixtures/snapshot_small/2026-11-20 \
  uv run python -m aipm.mcp_servers.macro
```

A client config entry (Claude Desktop, or the controller in PR 9) looks like:

```json
{"command": "uv", "args": ["run", "python", "-m", "aipm.mcp_servers.prices"],
 "env": {"AIPM_SNAPSHOT": "/abs/path/snapshots/2026-11-20"}}
```

## Reply format

Every tool returns one line of compact JSON, starting with
`snapshot_id`, `as_of` and `reference_time` (the as-of cutoff, 23:59:59 ET,
or the creation time for live snapshots). Every item that carries a number
carries:

| Field | Meaning |
|---|---|
| `input_id` | What the model cites as evidence |
| `observed_at` | Source timestamp, UTC |
| `age_d` | Age in days at `reference_time` |
| `stale` | Older than its freshness class allows (`null` if the class is unknown); the checker rejects citing it |
| `citable` | In the manifest. History rows (older prices, older macro periods) are context only; citing them is rejected as `UnknownEvidence` |

Returns, volatility, drawdowns and macro changes are precomputed
**features** with their own ids (`FEAT:<subject>:<name>@<date>`). Cite those
rather than doing arithmetic over price rows.

Errors (unknown ticker, series, group, feed or market, or a bad date) come back as
tool errors whose message lists the valid choices.

Sizes, measured on a real as-of snapshot without FRED data: most replies are 100–2,300 tokens;
`list_assets` with no group is about 3,100 tokens (63 assets) and is the one
overview call. Lists are capped (`limit` ≤ 30 or 40, `lookback` ≤ 260 for
prices and ≤ 60 for macro), summaries are cut to 200 characters, and numbers
are rounded to 4 decimal places.

## Tests

`tests/test_mcp_servers.py` calls every tool through the SDK's in-memory
`Client` against `tests/fixtures/snapshot_small/`, a **synthetic** snapshot
(made-up values) produced by the real snapshot pipeline. Regenerate it after
changing the snapshot format:

```bash
uv run python tests/fixtures/build_snapshot_small.py
```
