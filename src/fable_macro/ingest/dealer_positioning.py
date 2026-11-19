"""Dealer positioning / funding-stress ingestion -- build spec §10a/§10e:
"the synthetic dealer dashboard (free proxy stack)". Office of Financial
Research (OFR) Short-Term Funding Monitor API -- free, no key.

The NY Fed Primary Dealer Statistics financing series (repo/reverse-repo
totals, mnemonic suffix -A) went stale after the 2022 FR2004 form revision
and are excluded here; only the fails-to-deliver/receive series and the
daily repo-market rate/volume series (suffix -P) are current -- verified
live 2026-08-05.
"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import requests

from fable_macro.config import load_sources
from fable_macro.resilience import with_retries

OFR_BASE = "https://data.financialresearch.gov/v1/series/full"


def fetch_series(mnemonic: str, days_back: int = 400) -> pd.DataFrame:
    since = (date.today() - timedelta(days=days_back)).isoformat()
    resp = with_retries(
        lambda: requests.get(
            OFR_BASE,
            params={
                "mnemonic": mnemonic,
                "start_date": since,
                "end_date": date.today().isoformat(),
            },
            timeout=30,
        ),
        label="dealer_positioning",
    )
    resp.raise_for_status()
    points = resp.json().get(mnemonic, {}).get("timeseries", {}).get("aggregation", [])

    rows = [
        {
            "series_id": f"OFR:{mnemonic}",
            "source": "ofr",
            "obs_date": obs_date,
            "value": float(value),
            "vintage_date": "1970-01-01",
            "metadata": None,
        }
        for obs_date, value in points
        if value is not None
    ]
    return pd.DataFrame(rows)


def fetch_all_configured() -> pd.DataFrame:
    series_map = load_sources()["ofr_dealer"]["series"]

    frames = []
    for mnemonic in series_map:
        try:
            frames.append(fetch_series(mnemonic))
        except requests.HTTPError as e:
            print(f"[dealer_positioning] WARNING: failed to fetch {mnemonic}: {e}")
    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)
