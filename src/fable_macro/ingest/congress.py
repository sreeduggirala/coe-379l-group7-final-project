"""Congress.gov bill tracking -- free, but needs a registered key (unlike
Federal Register/GPR), same api.data.gov style as any other Tier-1 key.
Register: https://api.congress.gov/sign-up. Skipped (with a warning) if
CONGRESS_API_KEY is unset, same graceful-degradation pattern as
databento_futures.py.

The bill-list endpoint doesn't carry `policyArea` (confirmed live
2026-08-06) -- only the per-bill detail endpoint does, so this is a
two-step fetch: list the most recently updated bills, then detail-fetch
each one to filter by policyArea. Capped at `max_bills_checked_per_run`
to bound the N+1 calls well within the 5,000/hr rate limit.

Both endpoint shapes (list fields, and policyArea/legislationUrl on the
detail endpoint) were verified live 2026-08-06 using api.data.gov's shared
DEMO_KEY -- that key's own rate limit is low and shared across everyone
using it for casual testing, so it got 429'd partway through this session
and end-to-end verification with a real, non-shared CONGRESS_API_KEY is
still outstanding (same "not live-tested" caveat as databento_futures.py).

Lands in `news_headlines` (not a new table): re-upserting a bill's row on
every status change means it naturally reappears in the 24h headlines
window whenever its status transitions (introduced -> committee -> floor
-> signed), which is exactly the "policy tracker" behavior wanted, with
no new collector code.
"""

from __future__ import annotations

import hashlib
import os

import pandas as pd
import requests

from fable_macro.config import load_sources
from fable_macro.resilience import with_retries

CONGRESS_BASE = "https://api.congress.gov/v3"


def _fetch_recent_bill_list(api_key: str, limit: int) -> list[dict]:
    resp = with_retries(
        lambda: requests.get(
            f"{CONGRESS_BASE}/bill",
            params={"api_key": api_key, "sort": "updateDate desc", "limit": limit},
            timeout=30,
        ),
        label="congress",
    )
    resp.raise_for_status()
    return resp.json().get("bills", [])


def _fetch_bill_detail(api_key: str, congress: int, bill_type: str, number: str) -> dict:
    resp = with_retries(
        lambda: requests.get(
            f"{CONGRESS_BASE}/bill/{congress}/{bill_type.lower()}/{number}",
            params={"api_key": api_key},
            timeout=30,
        ),
        label="congress",
    )
    resp.raise_for_status()
    return resp.json().get("bill", {})


def fetch_recent_bills(api_key: str, policy_areas: list[str], max_bills: int = 50) -> pd.DataFrame:
    allowlist = set(policy_areas)
    rows = []
    for summary in _fetch_recent_bill_list(api_key, max_bills):
        detail = _fetch_bill_detail(api_key, summary["congress"], summary["type"], summary["number"])
        policy_area = (detail.get("policyArea") or {}).get("name")
        if policy_area not in allowlist:
            continue

        bill_id = f"{detail['congress']}-{detail['type']}-{detail['number']}"
        status = (detail.get("latestAction") or {}).get("text", "")
        rows.append(
            {
                "id": hashlib.sha1(f"congress_gov:{bill_id}".encode()).hexdigest(),
                "source": "congress_gov",
                "title": f"[{policy_area}] {status}: {detail['title']}",
                "link": detail.get("legislationUrl"),
                "published_at": detail.get("updateDate"),
                "summary": status,
            }
        )
    return pd.DataFrame(rows)


def fetch_all_configured() -> pd.DataFrame:
    api_key = os.environ.get("CONGRESS_API_KEY")
    if not api_key:
        print("[congress] CONGRESS_API_KEY not set -- skipping")
        return pd.DataFrame()

    cfg = load_sources()["congress"]
    try:
        return fetch_recent_bills(
            api_key, cfg["policy_areas"], max_bills=cfg.get("max_bills_checked_per_run", 50)
        )
    except requests.HTTPError as e:
        print(f"[congress] WARNING: fetch failed: {e}")
        return pd.DataFrame()
