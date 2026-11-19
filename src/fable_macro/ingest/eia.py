"""EIA ingestion: weekly petroleum/natgas status report series.

Free API key: https://www.eia.gov/opendata/register.php

The v2 API's `/v2/seriesid/{id}` legacy shortcut 404s for every series
tried here (WCESTUS1, WCSSTUS1, WCRFPUS2, NW2_EPG0_SWO_R48_BCF) even
though each is a real, current series -- verified live 2026-08-05 with a
real key. Route + `facets[series][]` works instead and is what this
module uses; each series in config/sources.yaml carries its own route
since stocks/production/storage live under different v2 routes.
"""

from __future__ import annotations

import pandas as pd
import requests

from fable_macro.config import load_sources, require_env
from fable_macro.resilience import with_retries

EIA_BASE = "https://api.eia.gov/v2"


def fetch_series(
    series_id: str, route: str, api_key: str, length: int = 300, frequency: str = "weekly"
) -> pd.DataFrame:
    params = {
        "api_key": api_key,
        "frequency": frequency,
        "data[0]": "value",
        "facets[series][0]": series_id,
        "sort[0][column]": "period",
        "sort[0][direction]": "desc",
        "length": length,
    }
    resp = with_retries(
        lambda: requests.get(f"{EIA_BASE}/{route}/data/", params=params, timeout=30),
        label="eia",
    )
    resp.raise_for_status()
    data = resp.json().get("response", {}).get("data", [])

    rows = []
    for rec in data:
        value = rec.get("value")
        if value in (None, ""):
            continue
        period = rec["period"]
        # Monthly/annual routes (e.g. petroleum/crd/drill rig counts) return
        # "YYYY-MM"/"YYYY", not a full date -- obs_date is a DATE column.
        if len(period) == 7:
            period = f"{period}-01"
        elif len(period) == 4:
            period = f"{period}-01-01"
        rows.append(
            {
                "series_id": f"EIA:{series_id}",
                "source": "eia",
                "obs_date": period,
                "value": float(value),
                "vintage_date": "1970-01-01",
                "metadata": rec.get("units"),
            }
        )
    return pd.DataFrame(rows)


def fetch_all_configured() -> pd.DataFrame:
    api_key = require_env("EIA_API_KEY")
    series_map = load_sources()["eia"]["series"]

    frames = []
    for series_id, meta in series_map.items():
        try:
            frames.append(
                fetch_series(
                    series_id, meta["route"], api_key, frequency=meta.get("frequency", "weekly")
                )
            )
        except requests.HTTPError as e:
            print(f"[eia] WARNING: failed to fetch {series_id}: {e}")
    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)
