"""Treasury FiscalData ingestion: auction results (bid-to-cover, high yield,
the auction-tail signal) and total public debt outstanding. No API key.
"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import requests

from fable_macro.resilience import with_retries

FISCAL_BASE = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service"

# Metrics pulled out of the wide auction record into the thin
# series_observations layout, namespaced TREASURY:AUCTION:<term>:<metric>.
_AUCTION_METRICS = ["high_yield", "bid_to_cover_ratio"]


def _is_null(v) -> bool:
    return v is None or v == "" or v == "null"


def fetch_auction_results(days_back: int = 120) -> pd.DataFrame:
    since = (date.today() - timedelta(days=days_back)).isoformat()
    params = {
        "filter": f"auction_date:gte:{since}",
        "sort": "-auction_date",
        "page[size]": "500",
    }
    resp = with_retries(
        lambda: requests.get(f"{FISCAL_BASE}/v1/accounting/od/auctions_query", params=params, timeout=30),
        label="treasury_fiscal",
    )
    resp.raise_for_status()
    data = resp.json().get("data", [])

    rows = []
    for rec in data:
        if _is_null(rec.get("high_yield")) and _is_null(rec.get("bid_to_cover_ratio")):
            continue  # auction not yet settled
        term = rec.get("security_term", "unknown").replace(" ", "_")
        for metric in _AUCTION_METRICS:
            val = rec.get(metric)
            if _is_null(val):
                continue
            rows.append(
                {
                    "series_id": f"TREASURY:AUCTION:{term}:{metric}",
                    "source": "treasury_fiscal",
                    "obs_date": rec["auction_date"],
                    "value": float(val),
                    "vintage_date": "1970-01-01",
                    "metadata": rec.get("cusip"),
                }
            )
    return pd.DataFrame(rows)


def fetch_debt_outstanding(days_back: int = 30) -> pd.DataFrame:
    since = (date.today() - timedelta(days=days_back)).isoformat()
    params = {
        "filter": f"record_date:gte:{since}",
        "sort": "-record_date",
        "page[size]": "500",
    }
    resp = with_retries(
        lambda: requests.get(f"{FISCAL_BASE}/v2/accounting/od/debt_to_penny", params=params, timeout=30),
        label="treasury_fiscal",
    )
    resp.raise_for_status()
    data = resp.json().get("data", [])

    rows = [
        {
            "series_id": "TREASURY:DEBT_OUTSTANDING",
            "source": "treasury_fiscal",
            "obs_date": rec["record_date"],
            "value": float(rec["tot_pub_debt_out_amt"]),
            "vintage_date": "1970-01-01",
            "metadata": None,
        }
        for rec in data
        if not _is_null(rec.get("tot_pub_debt_out_amt"))
    ]
    return pd.DataFrame(rows)


def fetch_all_configured() -> pd.DataFrame:
    frames = [fetch_auction_results(), fetch_debt_outstanding()]
    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)
