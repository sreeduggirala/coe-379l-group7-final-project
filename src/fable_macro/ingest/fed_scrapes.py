"""Fed data not otherwise available as a FRED series.

GDPNow, Atlanta Fed sticky CPI, and Cleveland Fed median CPI are all
mirrored onto FRED (GDPNOW, STICKCPIM157SFRBATL, MEDCPIM159SFRBCLE) so
they're pulled through fable_macro.ingest.fred instead of scraped here.

The NY Fed ACM term premium (the "$4.1T-thesis series" per the build
spec) has no FRED mirror and is only published as a spreadsheet -- that's
what this module fetches.
"""

from __future__ import annotations

import io

import pandas as pd
import requests

from fable_macro.config import load_sources
from fable_macro.resilience import with_retries

_BROWSER_HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}

# Column prefix -> human label, for the metadata field.
_ACM_COLUMN_GROUPS = {
    "ACMTP": "term_premium",
    "ACMY": "fitted_yield",
    "ACMRNY": "risk_neutral_yield",
}


def fetch_acm_term_premium(days_back: int = 730) -> pd.DataFrame:
    cfg = load_sources()["fed_scrapes"]["nyfed_acm_term_premium"]
    resp = with_retries(
        lambda: requests.get(cfg["url"], headers=_BROWSER_HEADERS, timeout=60),
        label="fed_scrapes",
    )
    resp.raise_for_status()

    xl = pd.ExcelFile(io.BytesIO(resp.content))
    df = xl.parse("ACM Daily")
    df["DATE"] = pd.to_datetime(df["DATE"], format="%d-%b-%Y")
    if days_back:
        cutoff = df["DATE"].max() - pd.Timedelta(days=days_back)
        df = df[df["DATE"] >= cutoff]

    rows = []
    for _, row in df.iterrows():
        obs_date = row["DATE"].strftime("%Y-%m-%d")
        for col in df.columns:
            if col == "DATE":
                continue
            # Match the longer prefix first (ACMRNY before ACMY, ACMTP is
            # already unambiguous) so e.g. ACMRNY01 isn't matched as ACMY.
            group, maturity = None, None
            for prefix in ("ACMRNY", "ACMTP", "ACMY"):
                if col.startswith(prefix):
                    group = _ACM_COLUMN_GROUPS[prefix]
                    maturity = col[len(prefix):]
                    break
            if group is None:
                continue
            value = row[col]
            if pd.isna(value):
                continue
            rows.append(
                {
                    "series_id": f"NYFED:ACM:{group}:{maturity}Y",
                    "source": "nyfed",
                    "obs_date": obs_date,
                    "value": float(value),
                    "vintage_date": "1970-01-01",
                    "metadata": None,
                }
            )
    return pd.DataFrame(rows)


def fetch_all_configured() -> pd.DataFrame:
    try:
        return fetch_acm_term_premium()
    except requests.HTTPError as e:
        print(f"[fed_scrapes] WARNING: NY Fed ACM term premium failed: {e}")
        return pd.DataFrame()
