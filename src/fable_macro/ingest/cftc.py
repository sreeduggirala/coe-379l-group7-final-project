"""CFTC Commitments of Traders ingestion (legacy, disaggregated, TFF).

No API key. Socrata (SODA) API on publicreporting.cftc.gov; resource IDs
and confirmed live in config/sources.yaml (verified 2026-08-05).

Report schemas differ (legacy: noncommercial/commercial categories;
disaggregated: producer/merchant/swap/managed-money categories; TFF:
dealer/asset-manager/leveraged-money categories -- the dealer category is
the direct dealer-positioning read called out in build spec §10a). Rather
than hardcode a metric list per schema, every numeric field is kept and
stored in the long `cot_positioning` layout, keyed by field_name.
"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import requests

from fable_macro.config import load_sources
from fable_macro.resilience import with_retries

CFTC_BASE = "https://publicreporting.cftc.gov/resource"

_IDENTIFIER_FIELDS = {
    "id",
    "market_and_exchange_names",
    "report_date_as_yyyy_mm_dd",
    "yyyy_report_week_ww",
    "contract_market_name",
    "cftc_contract_market_code",
    "cftc_market_code",
    "cftc_region_code",
    "cftc_commodity_code",
    "commodity_name",
    "commodity_group_name",
    "commodity_subgroup_name",
    "contract_units",
    "futonly_or_combined",
}


def fetch_report(report_type: str, resource_id: str, markets: list[str], weeks_back: int = 26) -> pd.DataFrame:
    since = (date.today() - timedelta(weeks=weeks_back)).strftime("%Y-%m-%dT00:00:00.000")
    market_clause = " OR ".join(f"starts_with(market_and_exchange_names, '{m}')" for m in markets)
    params = {
        "$where": f"report_date_as_yyyy_mm_dd >= '{since}' AND ({market_clause})",
        "$limit": "5000",
        "$order": "report_date_as_yyyy_mm_dd DESC",
    }
    resp = with_retries(
        lambda: requests.get(f"{CFTC_BASE}/{resource_id}.json", params=params, timeout=60),
        label="cftc",
    )
    resp.raise_for_status()
    records = resp.json()

    rows = []
    for rec in records:
        report_date = rec["report_date_as_yyyy_mm_dd"][:10]
        market_name = rec["market_and_exchange_names"]
        cftc_code = rec.get("cftc_contract_market_code", "")
        for field, value in rec.items():
            if field in _IDENTIFIER_FIELDS:
                continue
            try:
                fvalue = float(value)
            except (TypeError, ValueError):
                continue
            rows.append(
                {
                    "report_type": report_type,
                    "market_name": market_name,
                    "cftc_code": cftc_code,
                    "report_date": report_date,
                    "field_name": field,
                    "value": fvalue,
                }
            )
    return pd.DataFrame(rows)


def fetch_all_configured(weeks_back: int = 26) -> pd.DataFrame:
    cftc_cfg = load_sources()["cftc"]
    markets = cftc_cfg["markets"]

    frames = []
    for report_type, resource_id in cftc_cfg["reports"].items():
        try:
            frames.append(fetch_report(report_type, resource_id, markets, weeks_back))
        except requests.HTTPError as e:
            print(f"[cftc] WARNING: failed to fetch {report_type}: {e}")
    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)
