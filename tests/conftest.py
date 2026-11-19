import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from fable_macro.storage.db import get_connection  # noqa: E402

# All DB-touching tests write under this prefix so cleanup can target
# exactly the rows a test created without touching real data in the same
# (shared, real) Supabase project -- there's no local/in-memory Postgres
# standing in anymore now that storage talks to Supabase over PostgREST.
TEST_PREFIX = "TEST:"

_CLEANUP_TARGETS = [
    ("series_observations", "series_id"),
    ("market_prices", "ticker"),
    ("cot_positioning", "market_name"),
    ("crypto_flows", "entity"),
    ("news_headlines", "id"),
    ("ingestion_runs", "module"),
    ("scorecard_calls", "statement"),
    ("trigger_state", "trigger_id"),
    ("calendar_events", "event_id"),
    ("sanctions_actions", "entity_name"),
    ("market_movers", "ticker"),
]


def _cleanup(conn) -> None:
    for table, column in _CLEANUP_TARGETS:
        conn.table(table).delete().like(column, f"{TEST_PREFIX}%").execute()


@pytest.fixture
def db_conn():
    conn = get_connection()
    _cleanup(conn)  # in case a previous run failed mid-test and left rows behind
    yield conn
    _cleanup(conn)
