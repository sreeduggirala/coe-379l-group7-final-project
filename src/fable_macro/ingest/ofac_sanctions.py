"""OFAC SDN sanctions-list additions -- free, no key, but needs a browser
User-Agent header or requests are blocked.

Fetches the delta-only feed (new SDN additions since the list's last
official update), not the full ~30k-row list -- makes "what sanctions
actions happened recently" tractable without diffing the full list
ourselves. Verified live 2026-08-06: HTTP 200 (empty body that day -- no
new additions, not a broken endpoint); the sibling full-list endpoint
confirms the classic OFAC SDN CSV schema this shares: 12 columns, no
header row, `-0-` as the literal null placeholder --
`ent_num, SDN_Name, SDN_Type, Program, Title, Call_Sign, Vess_type,
Tonnage, GRT, Vess_flag, Vess_owner, Remarks`.

Lands in a new table, `sanctions_actions`, not `news_headlines` -- a
sanctions addition has no genuine per-entity URL to cite (a link to a
generic OFAC search page isn't "the headline's real URL" in the sense
draft.py's system prompt means) and its date is always in the past, so it
would never surface via calendar_events' forward-looking-only query either.

The delta file has no per-row date -- `action_date` is set to today's
ingestion date (the date we observed the addition), not a date OFAC
publishes per entity.
"""

from __future__ import annotations

import io
from datetime import timezone
from datetime import datetime as dt

import pandas as pd
import requests

from fable_macro.config import load_sources
from fable_macro.resilience import with_retries

_BROWSER_HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}

_COLUMNS = [
    "ent_num",
    "sdn_name",
    "sdn_type",
    "program",
    "title",
    "call_sign",
    "vess_type",
    "tonnage",
    "grt",
    "vess_flag",
    "vess_owner",
    "remarks",
]


def _clean(value) -> str | None:
    if pd.isna(value):
        return None
    value = str(value).strip()
    return None if value in ("", "-0-") else value


def fetch_sdn_additions() -> pd.DataFrame:
    cfg = load_sources()["ofac_sanctions"]
    resp = with_retries(
        lambda: requests.get(cfg["url"], headers=_BROWSER_HEADERS, timeout=30),
        label="ofac_sanctions",
    )
    resp.raise_for_status()
    if not resp.content.strip():
        return pd.DataFrame()

    raw = pd.read_csv(io.StringIO(resp.text), header=None, names=_COLUMNS)
    today = dt.now(timezone.utc).date().isoformat()

    rows = []
    for _, rec in raw.iterrows():
        entity_id = _clean(rec["ent_num"])
        entity_name = _clean(rec["sdn_name"])
        if entity_id is None or entity_name is None:
            continue
        rows.append(
            {
                "list_name": "OFAC_SDN",
                "entity_id": entity_id,
                "entity_name": entity_name,
                "program": _clean(rec["program"]),
                "action": "add",
                "action_date": today,
                "detail": _clean(rec["remarks"]),
                "source": "ofac",
            }
        )
    return pd.DataFrame(rows)


def fetch_all_configured() -> pd.DataFrame:
    try:
        return fetch_sdn_additions()
    except requests.HTTPError as e:
        print(f"[ofac_sanctions] WARNING: fetch failed: {e}")
        return pd.DataFrame()
