"""Geopolitical Risk (GPR) Index -- Caldara & Iacoviello, free, no key.

Single fixed-URL Excel file, updated monthly (~10th). Only the 3 headline
columns are ingested (overall GPR, GPR Threats, GPR Acts) -- the file also
carries ~45 country-specific sub-indices, out of scope for now but a cheap
follow-up later since the data's already downloaded.
"""

from __future__ import annotations

import io

import pandas as pd
import requests

from fable_macro.config import load_sources
from fable_macro.resilience import with_retries

_BROWSER_HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}

# Excel column -> (series name, human label).
_HEADLINE_COLUMNS = {
    "GPR": ("INDEX", "Geopolitical Risk Index"),
    "GPRT": ("THREAT", "Geopolitical Risk Index -- Threats sub-index"),
    "GPRA": ("ACT", "Geopolitical Risk Index -- Acts sub-index"),
}


def fetch_gpr_index() -> pd.DataFrame:
    cfg = load_sources()["gpr"]
    resp = with_retries(
        lambda: requests.get(cfg["url"], headers=_BROWSER_HEADERS, timeout=60),
        label="gpr",
    )
    resp.raise_for_status()

    df = pd.ExcelFile(io.BytesIO(resp.content)).parse("Sheet1")
    df["month"] = pd.to_datetime(df["month"])

    rows = []
    for _, row in df.iterrows():
        obs_date = row["month"].strftime("%Y-%m-%d")
        for col, (name, _label) in _HEADLINE_COLUMNS.items():
            value = row[col]
            if pd.isna(value):
                continue
            rows.append(
                {
                    "series_id": f"GPR:{name}",
                    "source": "gpr",
                    "obs_date": obs_date,
                    "value": float(value),
                    "vintage_date": "1970-01-01",
                    "metadata": None,
                }
            )
    return pd.DataFrame(rows)


def fetch_all_configured() -> pd.DataFrame:
    try:
        return fetch_gpr_index()
    except requests.HTTPError as e:
        print(f"[gpr] WARNING: GPR index fetch failed: {e}")
        return pd.DataFrame()
