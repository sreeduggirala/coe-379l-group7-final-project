-- Core schema for the macro newsletter data stack.
-- Runs on Postgres (Supabase) today. Originally written to run on DuckDB
-- and kept close to standard SQL, which is why the swap to Postgres
-- (storage/db.py) was a connection-layer change plus one type fix
-- (DOUBLE -> DOUBLE PRECISION), not a schema rewrite.

-- Economic/official time series: FRED, BLS, EIA, Treasury FiscalData, NY Fed, etc.
-- series_id is namespaced by source, e.g. 'FRED:DGS10', 'BLS:CUUR0000SA0'.
CREATE TABLE IF NOT EXISTS series_observations (
    series_id    VARCHAR NOT NULL,
    source       VARCHAR NOT NULL,
    obs_date     DATE NOT NULL,
    value        DOUBLE PRECISION,
    -- vintage_date supports ALFRED-style as-released data. Defaulted to
    -- '1970-01-01' (not NULL) because DuckDB/ClickHouse primary keys don't
    -- treat NULL as a stable dedup key.
    vintage_date DATE NOT NULL DEFAULT DATE '1970-01-01',
    metadata     VARCHAR,
    ingested_at  TIMESTAMP DEFAULT current_timestamp,
    PRIMARY KEY (series_id, obs_date, vintage_date)
);

-- Daily OHLCV market prices: yfinance/Stooq today, Polygon/Databento later.
CREATE TABLE IF NOT EXISTS market_prices (
    ticker      VARCHAR NOT NULL,
    source      VARCHAR NOT NULL,
    price_date  DATE NOT NULL,
    open        DOUBLE PRECISION,
    high        DOUBLE PRECISION,
    low         DOUBLE PRECISION,
    close       DOUBLE PRECISION,
    adj_close   DOUBLE PRECISION,
    volume      DOUBLE PRECISION,
    ingested_at TIMESTAMP DEFAULT current_timestamp,
    PRIMARY KEY (ticker, price_date)
);

-- CFTC Commitments of Traders, one row per (report, market, week, field).
-- Long/thin layout so new report fields don't require schema migrations.
CREATE TABLE IF NOT EXISTS cot_positioning (
    report_type VARCHAR NOT NULL,
    market_name VARCHAR NOT NULL,
    cftc_code   VARCHAR NOT NULL,
    report_date DATE NOT NULL,
    field_name  VARCHAR NOT NULL,
    value       DOUBLE PRECISION,
    ingested_at TIMESTAMP DEFAULT current_timestamp,
    PRIMARY KEY (report_type, cftc_code, report_date, field_name)
);

-- Crypto/digital-asset metrics: prices, stablecoin supply, ETF flows.
CREATE TABLE IF NOT EXISTS crypto_flows (
    metric      VARCHAR NOT NULL,
    entity      VARCHAR NOT NULL,
    obs_date    DATE NOT NULL,
    value       DOUBLE PRECISION,
    unit        VARCHAR,
    source      VARCHAR NOT NULL,
    ingested_at TIMESTAMP DEFAULT current_timestamp,
    PRIMARY KEY (metric, entity, obs_date, source)
);

-- Headline metadata only (title/link/timestamp) -- never article text.
-- See §3b of the build spec: ingest headlines, verify facts against the
-- primary source, write original sentences.
CREATE TABLE IF NOT EXISTS news_headlines (
    id           VARCHAR NOT NULL,
    source       VARCHAR NOT NULL,
    title        VARCHAR,
    link         VARCHAR,
    published_at TIMESTAMP,
    summary      VARCHAR,
    ingested_at  TIMESTAMP DEFAULT current_timestamp,
    PRIMARY KEY (id)
);

-- Catalyst calendar -- build spec §7. FOMC meetings (fixed, hand-maintained)
-- and upcoming Treasury auctions today; see ingest/calendar.py for why
-- BLS/BEA/Census release dates aren't automated here.
CREATE TABLE IF NOT EXISTS calendar_events (
    event_id    VARCHAR NOT NULL,
    event_date  DATE NOT NULL,
    category    VARCHAR NOT NULL,
    title       VARCHAR NOT NULL,
    detail      VARCHAR,
    source      VARCHAR NOT NULL,
    ingested_at TIMESTAMP DEFAULT current_timestamp,
    PRIMARY KEY (event_id)
);

-- Bookkeeping: one row per ingestion module run, for the daily run-loop log.
CREATE TABLE IF NOT EXISTS ingestion_runs (
    run_id       VARCHAR NOT NULL,
    module       VARCHAR NOT NULL,
    started_at   TIMESTAMP NOT NULL,
    finished_at  TIMESTAMP,
    status       VARCHAR,
    rows_written INTEGER,
    error        VARCHAR,
    PRIMARY KEY (run_id, module)
);

-- Last-seen status per trigger, so scripts/trigger_alert.py can tell a
-- newly-fired trigger (state transition) from one that's been fired for
-- days -- see build spec §8: "Slack -- intraday alert channel when a
-- trigger fires between issues".
CREATE TABLE IF NOT EXISTS trigger_state (
    trigger_id  VARCHAR NOT NULL,
    last_status VARCHAR NOT NULL,
    last_value  DOUBLE PRECISION,
    last_date   DATE,
    checked_at  TIMESTAMP DEFAULT current_timestamp,
    PRIMARY KEY (trigger_id)
);

-- One row per dated, checkable call made in an issue -- build spec §8
-- "run loop" step 6. Populated by the publish step (or by hand); resolved
-- later by whoever/whatever reviews outcomes against horizon_date.
CREATE TABLE IF NOT EXISTS scorecard_calls (
    call_id         VARCHAR NOT NULL,
    issue_date      DATE NOT NULL,
    category        VARCHAR,
    statement       VARCHAR NOT NULL,
    horizon_date    DATE,
    status          VARCHAR DEFAULT 'open',
    outcome         VARCHAR,
    resolved_at     TIMESTAMP,
    resolution_note VARCHAR,
    created_at      TIMESTAMP DEFAULT current_timestamp,
    PRIMARY KEY (call_id)
);

-- Sanctions-list additions (OFAC SDN today; list_name leaves room for
-- other list-diff sources, e.g. BIS Entity List, later). A list-membership
-- event, not a numeric series or a citable headline -- see ingest/ofac_sanctions.py.
CREATE TABLE IF NOT EXISTS sanctions_actions (
    list_name    VARCHAR NOT NULL,
    entity_id    VARCHAR NOT NULL,
    entity_name  VARCHAR NOT NULL,
    program      VARCHAR,
    action       VARCHAR NOT NULL,
    action_date  DATE NOT NULL,
    detail       VARCHAR,
    source       VARCHAR NOT NULL,
    ingested_at  TIMESTAMP DEFAULT current_timestamp,
    PRIMARY KEY (list_name, entity_id, action_date, action)
);

-- Daily snapshot of the market's top gainers/losers (yfinance screener),
-- not a fixed watchlist -- a different set of tickers every day, so it's
-- a same-day-overwrite snapshot rather than a historical series. See
-- ingest/market_movers.py; contrast with the fixed mega-cap/sector/index
-- tickers in market_prices, which ARE trended over time via triggers.py.
CREATE TABLE IF NOT EXISTS market_movers (
    obs_date     DATE NOT NULL,
    direction    VARCHAR NOT NULL,
    rank         INTEGER NOT NULL,
    ticker       VARCHAR NOT NULL,
    name         VARCHAR,
    pct_change   DOUBLE PRECISION NOT NULL,
    price        DOUBLE PRECISION,
    volume       DOUBLE PRECISION,
    source       VARCHAR NOT NULL,
    ingested_at  TIMESTAMP DEFAULT current_timestamp,
    PRIMARY KEY (obs_date, direction, rank)
);
