# Data sources: known fragility

Notes carried over from the original ingestion pipeline. Each applies to a module in `src/aipm/ingest/`.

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

