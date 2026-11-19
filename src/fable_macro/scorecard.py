"""Scorecard ledger: dated, checkable calls made in an issue.
Build spec §8 "run loop" step 6.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

import pandas as pd

from fable_macro.storage.db import get_connection, select_all, upsert_dataframe

_SCORECARD_COLUMNS = [
    "call_id",
    "issue_date",
    "category",
    "statement",
    "horizon_date",
    "status",
    "outcome",
    "resolved_at",
    "resolution_note",
    "created_at",
]


def add_call(
    issue_date: str,
    statement: str,
    category: str | None = None,
    horizon_date: str | None = None,
    conn=None,
) -> str:
    call_id = str(uuid.uuid4())
    conn = conn or get_connection()
    df = pd.DataFrame(
        [
            {
                "call_id": call_id,
                "issue_date": issue_date,
                "category": category,
                "statement": statement,
                "horizon_date": horizon_date,
                "status": "open",
                "outcome": None,
                "resolved_at": None,
                "resolution_note": None,
                "created_at": datetime.now(timezone.utc),
            }
        ]
    )
    upsert_dataframe(conn, "scorecard_calls", df)
    return call_id


def resolve_call(call_id: str, outcome: str, resolution_note: str | None = None, conn=None) -> None:
    conn = conn or get_connection()
    conn.table("scorecard_calls").update(
        {
            "status": "resolved",
            "outcome": outcome,
            "resolution_note": resolution_note,
            "resolved_at": datetime.now(timezone.utc).isoformat(),
        }
    ).eq("call_id", call_id).execute()


def list_open_calls(due_by: str | None = None, conn=None) -> pd.DataFrame:
    """Open calls, optionally filtered to those with horizon_date <= due_by
    (default: today) -- the calls a new issue should be following up on.
    """
    due_by = due_by or date.today().isoformat()
    conn = conn or get_connection()
    df = select_all(
        conn,
        "scorecard_calls",
        build=lambda q: q.eq("status", "open").or_(
            f"horizon_date.is.null,horizon_date.lte.{due_by}"
        ),
    )
    if df.empty:
        return pd.DataFrame(columns=_SCORECARD_COLUMNS)
    return df.sort_values("issue_date", ascending=False).reset_index(drop=True)
