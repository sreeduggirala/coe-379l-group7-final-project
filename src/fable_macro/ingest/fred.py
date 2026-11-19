"""FRED (and ALFRED vintage) ingestion.

Free API key: https://fred.stlouisfed.org/docs/api/api_key.html
"""

from __future__ import annotations

import pandas as pd
import requests

from fable_macro.config import load_sources, require_env
from fable_macro.resilience import with_retries

FRED_BASE = "https://api.stlouisfed.org/fred"


def fetch_series(series_id: str, api_key: str, observation_start: str | None = None) -> pd.DataFrame:
    """Fetch one FRED series as a DataFrame with columns
    [series_id, source, obs_date, value, vintage_date, metadata].
    """
    params = {
        "series_id": series_id,
        "api_key": api_key,
        "file_type": "json",
    }
    if observation_start:
        params["observation_start"] = observation_start

    resp = with_retries(
        lambda: requests.get(f"{FRED_BASE}/series/observations", params=params, timeout=30),
        label="fred",
    )
    resp.raise_for_status()
    obs = resp.json().get("observations", [])

    rows = []
    for o in obs:
        if o["value"] in (".", "", None):
            continue
        rows.append(
            {
                "series_id": f"FRED:{series_id}",
                "source": "fred",
                "obs_date": o["date"],
                "value": float(o["value"]),
                "vintage_date": "1970-01-01",
                "metadata": None,
            }
        )
    return pd.DataFrame(rows)


def fetch_all_configured(observation_start: str | None = "auto") -> pd.DataFrame:
    """`observation_start`: a 'YYYY-MM-DD' floor, `None` for full history
    (slow -- ~130k rows / ~70s across the configured series, use for the
    initial backfill), or the default `"auto"` for a 3-year rolling window
    sized for fast daily re-runs.
    """
    if observation_start == "auto":
        from datetime import date

        observation_start = date.today().replace(year=date.today().year - 3).isoformat()

    api_key = require_env("FRED_API_KEY")
    series_map = load_sources()["fred"]["series"]

    frames = []
    for series_id in series_map:
        try:
            frames.append(fetch_series(series_id, api_key, observation_start))
        except requests.HTTPError as e:
            print(f"[fred] WARNING: failed to fetch {series_id}: {e}")
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)
