from fable_macro.scorecard import add_call, list_open_calls, resolve_call


def test_add_and_list_open_calls_respects_due_by(db_conn):
    add_call(
        "2026-08-05", "TEST: call due soon", category="rates",
        horizon_date="2026-08-10", conn=db_conn,
    )
    add_call(
        "2026-08-05", "TEST: call far out", category="credit",
        horizon_date="2026-12-01", conn=db_conn,
    )

    due_soon = list_open_calls(due_by="2026-08-31", conn=db_conn)
    due_soon = due_soon[due_soon["statement"].str.startswith("TEST:")]
    assert len(due_soon) == 1
    assert due_soon.iloc[0]["statement"] == "TEST: call due soon"


def test_resolve_call_removes_from_open_list(db_conn):
    call_id = add_call("2026-08-05", "TEST: resolve me", horizon_date="2026-08-05", conn=db_conn)
    resolve_call(call_id, "correct", "it happened", conn=db_conn)

    open_calls = list_open_calls(due_by="2026-12-31", conn=db_conn)
    open_calls = open_calls[open_calls["statement"] == "TEST: resolve me"]
    assert open_calls.empty

    resp = db_conn.table("scorecard_calls").select("status,outcome").eq("call_id", call_id).execute()
    assert resp.data == [{"status": "resolved", "outcome": "correct"}]


def test_call_without_horizon_is_always_due(db_conn):
    add_call("2026-08-05", "TEST: no horizon set", conn=db_conn)
    due = list_open_calls(due_by="2026-08-05", conn=db_conn)
    due = due[due["statement"] == "TEST: no horizon set"]
    assert len(due) == 1
