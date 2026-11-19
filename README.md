# fable-macro

Data pipeline for a Grok-powered daily/weekly macro newsletter. This is
the Week 1 slice of the full build spec: free Tier-1 government/market
sources, ingested into a local time-series store.

## Status

- **Storage**: Supabase (hosted Postgres), accessed via the `supabase-py`
  client over PostgREST (`storage/db.py`) rather than a direct Postgres
  connection -- Supabase's direct-connection host is IPv6-only, which isn't
  reachable from every deployment environment, while the REST API is plain
  HTTPS and works everywhere. The 11 tables are created once via the
  Supabase SQL Editor (paste in `storage/schema.sql` and run it); PostgREST
  is a data API and can't run DDL, so that step isn't automated.
- **Ingested today** (`src/fable_macro/ingest/`): FRED/ALFRED (now
  including `SP500`), Treasury FiscalData (auctions + debt outstanding),
  BLS, EIA (petroleum/natgas stocks, refinery utilization, rig count),
  CFTC Commitments of Traders (legacy/disaggregated/TFF -- now also
  natgas/platinum/palladium/corn/wheat/soybeans), yfinance daily OHLCV
  (broad indices, all 11 Select Sector SPDRs, a 6-name mega-cap watchlist,
  metals/ags/energy futures, CoinGecko + DefiLlama + Farside
  crypto/stablecoins/ETF flows), a market-wide top-gainers/losers snapshot
  (`market_movers.py` -- yfinance's screener API, a different set of
  tickers every day rather than a fixed watchlist), NY Fed ACM term
  premium, OFR repo-market rates/volumes + dealer fails
  (`dealer_positioning.py`), the Caldara & Iacoviello Geopolitical Risk
  Index (`gpr.py`), Federal Register documents from macro-relevant
  agencies (`federal_register.py`), Congress.gov bill tracking
  (`congress.py` -- needs its own free `CONGRESS_API_KEY`; skips
  gracefully if unset), OFAC SDN sanctions-list additions
  (`ofac_sanctions.py`), a catalyst calendar (FOMC dates, upcoming
  Treasury auctions, a hand-maintained macro release calendar --
  CPI/Employment Situation (NFP)/JOLTS/GDP/PCE, verified 2026-08-06 --
  and live mega-cap earnings-date estimates via yfinance, `calendar.py`),
  four RSS wires (WSJ, CNBC,
  MarketWatch, FT Alphaville), CME futures daily OHLCV via Databento
  (`databento_futures.py` -- ES/NQ/ZN/ZB/ZT/ZQ/CL/GC/HG continuous
  front-month; **not live-tested**, no API key available in this
  environment -- see its docstring), and Kalshi prediction-market prices
  (`kalshi.py` -- public API, no key; daily candles for human-curated
  event markets, stored into `market_prices` as `KALSHI:<market_ticker>`
  on a 0-100 probability scale).
- **Also built**: a trigger registry (`triggers.py` + `config/triggers.yaml`,
  62 rules over the ingested data, including a 42-trigger "big move"
  sweep across broad indices/sector SPDRs/the mega-cap watchlist) with
  persisted trigger state for transition-only alerting, a scorecard
  ledger (`scorecard.py`), a
  regime-state doc + "book" reference doc template (`docs/regime_state.md`,
  `docs/book.md` -- both human-maintained, seeded empty), context assembly
  (`context.py`), the draft/verify/publish passes (`draft.py`, `verify.py`,
  `publish.py`) that call xAI's Grok (grok-4.5) via the `openai` package
  pointed at api.x.ai, the same formatted issue sent to Slack (mrkdwn via
  `chat.postMessage`, chunked at ~4000 chars) and Telegram (Telegram-safe
  HTML, chunked at 4096 chars) via `formatting.py` + `notify_slack.py` +
  `notify_telegram.py`, a Modal deployment running the daily job on a
  cron schedule (`deploy/modal_app.py`, `docs/scheduling.md`),
  a retry/backoff wrapper used by every ingestion module (`resilience.py`),
  and a pytest suite (`tests/`, 68 tests).
- **Not yet built**: *live* BLS/BEA/Census release-date automation -- bls.gov
  blocks automated fetching site-wide (confirmed 403 via both direct
  requests and WebFetch), which is exactly why the build spec lists Trading
  Economics as a paid Month-1 addition. The dates themselves are covered
  now via a hand-maintained calendar (same pattern as FOMC meetings, see
  above) -- what's missing is only a live-fetched version that doesn't
  need re-verifying/updating by hand each time BLS/BEA reschedule
  something. X ingestion (the curated-account
  detection layer, build spec §5) was scoped and intentionally dropped.
  Remaining paid Month-1/Quarter-1 sources (Polygon, Trading Economics,
  boutique research, OPRA options via Databento, SpotGamma, Kpler/Vortexa,
  PitchBook) need your own paid accounts.

## Setup

```bash
cp .env.example .env
# fill in SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY (from your Supabase
# project's Settings -> API), then paste storage/schema.sql into the
# Supabase SQL Editor and run it once to create the tables; also fill in
# FRED_API_KEY and EIA_API_KEY (both free, see .env.example for
# registration links); BLS_API_KEY and CONGRESS_API_KEY are optional
# (each module skips gracefully with a warning if unset); GROK_API_KEY is
# required for the draft/verify pass (billed, not free -- also needs
# credits purchased in the xAI console, separate from just having a key)
uv sync
```

## Running the snapshot job

```bash
uv run scripts/run_snapshot.py            # all modules
uv run scripts/run_snapshot.py --only fred,cftc
uv run scripts/run_snapshot.py --skip eia  # e.g. if you haven't set EIA_API_KEY yet
```

Each module fetches independently and failures don't abort the run --
check the per-module summary line and `ingestion_runs` table.

## Running the draft-to-publish pass

Requires the snapshot job to have run first (it reads from the same
Supabase store), and `GROK_API_KEY` set (plus credits purchased in the xAI
console -- a valid key with no credits returns a 403, not an auth error):

```bash
uv run scripts/run_issue.py
```

This assembles context (regime doc + trigger sweep + data deltas + recent
headlines + open scorecard calls + prior issues), drafts the issue with
Grok, verifies every numeric claim in a separate call, and either
publishes to `issues/YYYY-MM-DD.md` or -- if verification finds unresolved
claims -- stages it at `issues/drafts/YYYY-MM-DD.md` with the findings
inlined as HTML comments, unpublished, for human review.

To inspect just the trigger sweep or the assembled context without calling
the model:

```bash
uv run python -m fable_macro.triggers   # prints fired/cooling/quiet status for all 62 rules
uv run python -m fable_macro.context    # prints the full context bundle markdown
```

The regime-state doc (`docs/regime_state.md`) is the one piece of this
pipeline that isn't generated -- it's a human-maintained template. Fill it
in with your actual standing view; the draft pass reads it verbatim and
will say so plainly if it's still the empty template.

## Schema

11 tables, all upserted idempotently (safe to re-run the same day):

| Table | Grain | Used by |
|---|---|---|
| `series_observations` | series_id x obs_date x vintage_date | fred, treasury_fiscal, bls, eia, fed_scrapes, dealer_positioning, gpr |
| `market_prices` | ticker x price_date | market_prices, databento_futures, kalshi |
| `cot_positioning` | report_type x cftc_code x report_date x field_name | cftc |
| `crypto_flows` | metric x entity x obs_date x source | crypto |
| `news_headlines` | id (hash of link/document_number/bill id) | rss_wires, federal_register, congress |
| `calendar_events` | event_id | calendar -- FOMC meetings, upcoming Treasury auctions, macro releases, mega-cap earnings |
| `sanctions_actions` | list_name x entity_id x action_date x action | ofac_sanctions |
| `market_movers` | obs_date x direction x rank | market_movers -- same-day-overwrite snapshot, not a historical series |
| `ingestion_runs` | run_id x module | orchestrator log |
| `scorecard_calls` | call_id | scorecard.py -- dated calls made in an issue |
| `trigger_state` | trigger_id | triggers.py -- last-seen status, for transition-only alerting |

`series_id` is namespaced by source, e.g. `FRED:DGS10`, `BLS:CUUR0000SA0`,
`TREASURY:AUCTION:10-Year:bid_to_cover_ratio`, `NYFED:ACM:term_premium:10Y`,
`GPR:INDEX`.

News headlines store title/link/timestamp/RSS-teaser only, never full
article text -- see build spec §3b on the legal boundary for wire content.

## Known fragility

- **Farside ETF flow scrape** (`ingest/crypto.py`): no public API, parses
  the homepage table with `pandas.read_html`. Will break silently (empty
  result, logged as a warning) if Farside restyles the page.
- **NY Fed ACM term premium** (`ingest/fed_scrapes.py`): downloads a ~10MB
  `.xls` file from a fixed URL; no versioned API.
- `feeds.a.dj.com/rss/RSSMarketsMain.xml` (an obvious WSJ RSS URL) returns
  200 but serves frozen Jan-2025 content -- config uses
  `feeds.content.dowjones.io/public/rss/RSSMarketsMain` instead, confirmed
  live 2026-08-05.
- **Kalshi markets** (`ingest/kalshi.py`): `config/sources.yaml`'s
  `kalshi.markets` block is human-curated and nothing detects a market
  settling -- prune an entry once its event resolves (the Fed-meeting
  example rolls to a new market ticker every ~6 weeks), or it just keeps
  re-fetching an unchanging price. `KALSHI_BASE` is `api.elections.kalshi.com`
  rather than the officially-documented `external-api.kalshi.com`, which
  403s every request from this dev environment regardless of auth (IP-based
  gate, not a key problem) -- both hosts serve the identical ticker
  namespace/schema, confirmed live 2026-08-06, so this is a straight
  swap-in, not a workaround with different data. Live-verified end-to-end
  via `uv run scripts/run_snapshot.py --only kalshi`.
- **GPR index** (`ingest/gpr.py`): monthly cadence (~10th), so WoW deltas
  in the context bundle will often show no change between runs. Only the
  3 headline series are ingested; the file's ~45 country-level
  sub-indices are unused for now.
- **Federal Register agency slugs** (`ingest/federal_register.py`,
  `config/sources.yaml`): not the obvious human-readable guess -- come
  from `/api/v1/agencies.json`, e.g. USTR is
  `trade-representative-office-of-united-states`. Re-verify against that
  endpoint before adding more agencies to the config.
- **OFAC sanctions actions** (`ingest/ofac_sanctions.py`): the delta feed
  has no per-row date, so `action_date` is the date *we* observed the
  addition, not necessarily OFAC's own effective/listing date.

## Config

`config/sources.yaml` is the registry of what gets pulled: FRED/BLS/EIA/OFR
series IDs, CFTC report/market filters, yfinance tickers, RSS feed URLs,
Federal Register agencies/terms, Congress.gov policy-area allowlist, and
the GPR/OFAC fixed URLs. Add a series by adding a line there -- no code
change needed for FRED/BLS/EIA/OFR/CFTC/market_prices.
`config/triggers.yaml` and `config/calendar.yaml` are the trigger registry
and FOMC meeting schedule respectively.

## Testing

```bash
uv run pytest
```

68 tests: schema/upsert idempotency, all 8 trigger condition evaluators
plus status-transition logic, scorecard round-trips, context-assembly pure
functions, the retry/backoff wrapper, markdown/Telegram-HTML formatting +
chunking, and HTTP/API-mocked tests for most ingestion modules (BLS,
Treasury, Kalshi, GPR, Federal Register, Congress.gov, OFAC sanctions,
market movers, RSS wires). Most external calls are pure-function tests or
mocked with `responses` (or a monkeypatched library call for the two that
aren't bare `requests` -- yfinance's screener, feedparser), but the
storage/trigger/scorecard tests are an exception:
there's no practical local stand-in for Postgres-over-PostgREST, so those
hit the real (shared) Supabase project directly. Every row they write uses
a `TEST:`-prefixed identifier, and `conftest.py`'s `db_conn` fixture
deletes anything matching that prefix across all 9 tables both before and
after each test, so runs stay isolated from real data without needing a
separate database.

## Resilience

Every ingestion module's HTTP calls go through `resilience.with_retries`:
3 attempts with exponential backoff on connection errors, timeouts, and
429/5xx; a 4xx other than 429 (bad request, bad key, 404) fails immediately
since retrying won't fix it. A single transient blip in one module doesn't
fail the day's run for that module.
