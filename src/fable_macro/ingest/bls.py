"""BLS ingestion: CPI/PPI, payrolls, JOLTS.

Works without a key (v1 API, rate-limited, single series per call). Set
BLS_API_KEY for the v2 API (multi-series batching, higher rate limit):
https://data.bls.gov/registrationEngine/
"""

from __future__ import annotations

import os

import pandas as pd
import requests

from fable_macro.config import load_sources
from fable_macro.resilience import with_retries

BLS_BASE = "https://api.bls.gov/publicAPI/v2/timeseries/data/"


def fetch_series(series_id: str, start_year: int, end_year: int) -> pd.DataFrame:
    payload = {
        "seriesid": [series_id],
        "startyear": str(start_year),
        "endyear": str(end_year),
    }
    api_key = os.environ.get("BLS_API_KEY")
    if api_key:
        payload["registrationkey"] = api_key

    resp = with_retries(lambda: requests.post(BLS_BASE, json=payload, timeout=30), label="bls")
    resp.raise_for_status()
    body = resp.json()
    if body.get("status") != "REQUEST_SUCCEEDED":
        print(f"[bls] WARNING: {series_id} -> {body.get('status')}: {body.get('message')}")
        return pd.DataFrame()

    rows = []
    for series in body.get("Results", {}).get("series", []):
        for obs in series.get("data", []):
            period = obs["period"]
            if not period.startswith("M") or period == "M13":
                continue  # skip annual-average pseudo-period
            if obs["value"] in ("-", "", None):
                continue
            month = int(period[1:])
            obs_date = f"{obs['year']}-{month:02d}-01"
            rows.append(
                {
                    "series_id": f"BLS:{series_id}",
                    "source": "bls",
                    "obs_date": obs_date,
                    "value": float(obs["value"]),
                    "vintage_date": "1970-01-01",
                    "metadata": None,
                }
            )
    return pd.DataFrame(rows)


def fetch_all_configured(start_year: int = 2020, end_year: int | None = None) -> pd.DataFrame:
    from datetime import date

    end_year = end_year or date.today().year
    series_map = load_sources()["bls"]["series"]

    frames = []
    for series_id in series_map:
        try:
            frames.append(fetch_series(series_id, start_year, end_year))
        except requests.HTTPError as e:
            print(f"[bls] WARNING: failed to fetch {series_id}: {e}")
    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)
