import pandas as pd

from fable_macro.storage.db import log_run, select_all, upsert_dataframe

EXPECTED_TABLES = {
    "series_observations",
    "market_prices",
    "cot_positioning",
    "crypto_flows",
    "news_headlines",
    "ingestion_runs",
    "scorecard_calls",
    "trigger_state",
    "calendar_events",
    "sanctions_actions",
    "market_movers",
}


def test_all_expected_tables_are_reachable(db_conn):
    # Schema is created once via the Supabase SQL Editor, not by this
    # codebase -- PostgREST is a data API, not a DDL API. This just
    # confirms every table the pipeline expects actually exists and the
    # client can query it.
    for table in EXPECTED_TABLES:
        resp = db_conn.table(table).select("*").limit(1).execute()
        assert isinstance(resp.data, list)


def test_upsert_inserts_new_rows(db_conn):
    df = pd.DataFrame(
        [
            {
                "series_id": "TEST:PING",
                "source": "test",
                "obs_date": "2026-08-04",
                "value": 4.25,
                "vintage_date": "1970-01-01",
                "metadata": None,
            }
        ]
    )
    n = upsert_dataframe(db_conn, "series_observations", df)
    assert n == 1

    result = select_all(
        db_conn, "series_observations", "value",
        build=lambda q: q.eq("series_id", "TEST:PING"),
    )
    assert result["value"].tolist() == [4.25]


def test_upsert_updates_on_conflict_not_duplicate(db_conn):
    base = {
        "series_id": "TEST:PING",
        "source": "test",
        "obs_date": "2026-08-04",
        "vintage_date": "1970-01-01",
        "metadata": None,
    }
    upsert_dataframe(db_conn, "series_observations", pd.DataFrame([{**base, "value": 4.25}]))
    upsert_dataframe(db_conn, "series_observations", pd.DataFrame([{**base, "value": 4.30}]))

    result = select_all(
        db_conn, "series_observations", "value",
        build=lambda q: q.eq("series_id", "TEST:PING"),
    )
    assert result["value"].tolist() == [4.30]  # updated in place, not a second row


def test_upsert_empty_dataframe_is_noop(db_conn):
    n = upsert_dataframe(db_conn, "series_observations", pd.DataFrame())
    assert n == 0


def test_log_run_records_status(db_conn):
    log_run(db_conn, module="TEST:module", status="ok", rows_written=42, run_id="test-run")
    result = select_all(
        db_conn, "ingestion_runs", "module,status,rows_written",
        build=lambda q: q.eq("run_id", "test-run"),
    )
    assert result[["module", "status", "rows_written"]].to_dict("records") == [
        {"module": "TEST:module", "status": "ok", "rows_written": 42}
    ]
