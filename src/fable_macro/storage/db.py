"""Supabase (Postgres via PostgREST) storage layer.

History: DuckDB (Week 1) -> a direct psycopg/Postgres connection
(abandoned: Supabase's direct-connection host is IPv6-only, unreachable
from this environment and likely from Modal too) -> supabase-py talking
to Supabase's REST API over HTTPS, which sidesteps the network issue
entirely and is the officially-supported way for an application (as
opposed to a migration/admin tool) to talk to Supabase.

Schema management (schema.sql) does NOT go through this client --
PostgREST is a data API, not a DDL API. Run schema.sql once via the
Supabase dashboard's SQL Editor; re-run it if the schema changes
(every statement is `CREATE TABLE IF NOT EXISTS`, so re-running is safe).

PostgREST caps rows per response (Supabase's default: 1000) -- `select_all`
pages through with `.range()` so large tables (FRED history, CFTC,
market prices all exceed 1000 rows) don't silently truncate.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from typing import Callable

import pandas as pd
from supabase import Client, create_client

import fable_macro.config  # noqa: F401 -- side effect: loads .env into os.environ

_PAGE_SIZE = 1000

# Primary key columns per table, used as the on_conflict target for upserts.
_PRIMARY_KEYS = {
    "series_observations": ["series_id", "obs_date", "vintage_date"],
    "market_prices": ["ticker", "price_date"],
    "cot_positioning": ["report_type", "cftc_code", "report_date", "field_name"],
    "crypto_flows": ["metric", "entity", "obs_date", "source"],
    "news_headlines": ["id"],
    "ingestion_runs": ["run_id", "module"],
    "scorecard_calls": ["call_id"],
    "trigger_state": ["trigger_id"],
    "calendar_events": ["event_id"],
    "sanctions_actions": ["list_name", "entity_id", "action_date", "action"],
    "market_movers": ["obs_date", "direction", "rank"],
}


def get_connection(url: str | None = None, key: str | None = None) -> Client:
    url = url or os.environ.get("SUPABASE_URL")
    key = key or os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not key:
        raise RuntimeError(
            "SUPABASE_URL/SUPABASE_SERVICE_ROLE_KEY not set. "
            "Copy .env.example to .env and fill it in."
        )
    return create_client(url, key)


def _json_safe(value):
    """PostgREST bodies are JSON -- convert what pandas hands back
    (NaN/NaT, Timestamp, date) into something valid JSON can carry.

    `df.to_dict("records")` already unboxes numpy scalars (int64/float64)
    to native Python types, so the only real cases here are float NaN
    (not valid JSON; `json.dumps` will emit a literal NaN token unless
    caught) and date/datetime/Timestamp objects (need an ISO string).
    """
    if value is None:
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    if hasattr(value, "isoformat"):  # datetime.date / datetime.datetime / pd.Timestamp
        return value.isoformat()
    return value


def _records(df: pd.DataFrame) -> list[dict]:
    return [{k: _json_safe(v) for k, v in row.items()} for row in df.to_dict("records")]


def upsert_dataframe(client: Client, table: str, df: pd.DataFrame, batch_size: int = 500) -> int:
    """Upsert a DataFrame into `table` keyed on that table's primary key.

    Returns the number of rows written. No-op (returns 0) on an empty frame
    so ingestion modules can always call this unconditionally. Batches
    large frames -- a single CFTC pull alone is ~68k rows, too much for
    one HTTP request/response to be the right shape.
    """
    if df.empty:
        return 0
    if table not in _PRIMARY_KEYS:
        raise ValueError(f"Unknown table {table!r}; add it to _PRIMARY_KEYS")

    on_conflict = ",".join(_PRIMARY_KEYS[table])
    records = _records(df)
    for i in range(0, len(records), batch_size):
        batch = records[i : i + batch_size]
        client.table(table).upsert(batch, on_conflict=on_conflict).execute()
    return len(df)


def select_all(
    client: Client,
    table: str,
    columns: str = "*",
    build: Callable | None = None,
) -> pd.DataFrame:
    """Fetch every row from `table` (optionally filtered via `build`, a
    callable that takes the select-query builder and returns it further
    filtered), paging past PostgREST's per-response row cap.

    Does not guarantee row order across pages -- callers that need a
    specific order should sort the returned DataFrame themselves rather
    than rely on this being stable.
    """
    rows: list[dict] = []
    start = 0
    while True:
        query = client.table(table).select(columns)
        if build:
            query = build(query)
        resp = query.range(start, start + _PAGE_SIZE - 1).execute()
        rows.extend(resp.data)
        if len(resp.data) < _PAGE_SIZE:
            break
        start += _PAGE_SIZE
    return pd.DataFrame(rows)


def log_run(
    client: Client,
    module: str,
    status: str,
    rows_written: int = 0,
    error: str | None = None,
    run_id: str | None = None,
    started_at: datetime | None = None,
) -> None:
    run_id = run_id or str(uuid.uuid4())
    started_at = started_at or datetime.now(timezone.utc)
    record = {
        "run_id": run_id,
        "module": module,
        "started_at": started_at.isoformat(),
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "status": status,
        "rows_written": rows_written,
        "error": error,
    }
    client.table("ingestion_runs").upsert(record, on_conflict="run_id,module").execute()
