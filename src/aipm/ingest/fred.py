"""FRED (and ALFRED vintage) ingestion.

Free API key: https://fred.stlouisfed.org/docs/api/api_key.html
"""

from __future__ import annotations

import pandas as pd
import requests

from aipm.config import load_sources, require_env
from aipm.resilience import with_retries

FRED_BASE = "https://api.stlouisfed.org/fred"


def fetch_series(
    series_id: str,
    api_key: str,
    observation_start: str | None = None,
    *,
    observation_end: str | None = None,
    realtime_start: str | None = None,
    realtime_end: str | None = None,
    output_type: int | None = None,
) -> pd.DataFrame:
    """Fetch one FRED series as a DataFrame with columns
    [series_id, source, obs_date, value, vintage_date, metadata].

    With `output_type=4` (ALFRED "initial release only") and a realtime
    window, `vintage_date` is the date each observation was *first
    released* (FRED's `realtime_start`), which aipm.snapshot uses as the
    observation's publication time. Otherwise `vintage_date` is the
    placeholder "1970-01-01".
    """
    params = {
        "series_id": series_id,
        "api_key": api_key,
        "file_type": "json",
    }
    if observation_start:
        params["observation_start"] = observation_start
    if observation_end:
        params["observation_end"] = observation_end
    if realtime_start:
        params["realtime_start"] = realtime_start
    if realtime_end:
        params["realtime_end"] = realtime_end
    if output_type is not None:
        params["output_type"] = output_type
    vintaged = output_type == 4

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
                "vintage_date": o.get("realtime_start", "1970-01-01") if vintaged else "1970-01-01",
                "metadata": None,
            }
        )
    return pd.DataFrame(rows)


def fetch_all_configured(
    observation_start: str | None = "auto", as_of: str | None = None, vintaged: bool = False
) -> pd.DataFrame:
    """`observation_start`: a 'YYYY-MM-DD' floor, `None` for full history,
    or the default `"auto"` for a 3-year rolling window.

    `vintaged=True` asks ALFRED for each observation's initial release
    (output_type=4), so `vintage_date` is its first-publication date. With
    `as_of`, observations and releases are both capped at that date, so
    nothing published later leaks in. A series that ALFRED can't serve
    this way (HTTP 400) is retried without vintages; its rows then carry
    the placeholder vintage_date and aipm.snapshot handles them.
    """
    from datetime import date

    if observation_start == "auto":
        observation_start = date.today().replace(year=date.today().year - 3).isoformat()

    api_key = require_env("FRED_API_KEY")
    series_map = load_sources()["fred"]["series"]
    rt_end = as_of or date.today().isoformat()

    frames = []
    for series_id in series_map:
        try:
            if vintaged:
                try:
                    frames.append(
                        fetch_series(
                            series_id,
                            api_key,
                            observation_start,
                            observation_end=as_of,
                            realtime_start=observation_start or "1776-07-04",
                            realtime_end=rt_end,
                            output_type=4,
                        )
                    )
                    continue
                except requests.HTTPError as e:
                    if e.response is None or e.response.status_code != 400:
                        raise
                    print(f"[fred] WARNING: no ALFRED vintages for {series_id}; fetching without")
            frames.append(fetch_series(series_id, api_key, observation_start, observation_end=as_of))
        except requests.HTTPError as e:
            print(f"[fred] WARNING: failed to fetch {series_id}: {e}")
    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)
