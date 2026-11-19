"""CME futures ingestion via Databento -- daily OHLCV bars on continuous
front-month contracts, not raw ticks (this is a daily/weekly newsletter,
not an intraday desk). Requires a paid Databento subscription and
DATABENTO_API_KEY.

Verified against the installed `databento` client's source directly
(TimeseriesHttpAPI.get_range's schema options, OHLCVMsg's field list --
confirming the DataFrame index is `ts_event` with no `ts_recv` for this
schema, and DBNStore.to_df()'s default `map_symbols=True` adding a
`symbol` column) 2026-08-05. NOT live-tested end-to-end: no API key was
available in this environment. Confirm the first real run's output shape
against this module's assumptions before trusting it in production.
"""

from __future__ import annotations

import os
from datetime import date, timedelta

import pandas as pd

from fable_macro.config import load_sources


def fetch_all_configured(days_back: int = 730) -> pd.DataFrame:
    api_key = os.environ.get("DATABENTO_API_KEY")
    if not api_key:
        print("[databento_futures] DATABENTO_API_KEY not set -- skipping")
        return pd.DataFrame()

    import databento as db  # deferred: keep this an optional dependency at runtime

    cfg = load_sources()["databento"]
    symbols = list(cfg["symbols"].keys())
    start = (date.today() - timedelta(days=days_back)).isoformat()

    client = db.Historical(api_key)
    try:
        data = client.timeseries.get_range(
            dataset=cfg["dataset"],
            symbols=symbols,
            schema=cfg["schema"],
            stype_in="continuous",
            start=start,
        )
    except Exception as e:  # databento raises its own BentoError hierarchy
        print(f"[databento_futures] WARNING: fetch failed: {e}")
        return pd.DataFrame()

    df = data.to_df()  # index: ts_event (tz-aware UTC); adds a 'symbol' column
    if df.empty:
        return pd.DataFrame()

    df = df.reset_index().rename(columns={"index": "ts_event"})
    if "symbol" not in df.columns:
        print(f"[databento_futures] WARNING: no 'symbol' column in response, got: {list(df.columns)}")
        return pd.DataFrame()

    return pd.DataFrame(
        {
            "ticker": "DATABENTO:" + df["symbol"].astype(str),
            "source": "databento",
            "price_date": pd.to_datetime(df["ts_event"]).dt.strftime("%Y-%m-%d"),
            "open": df["open"].astype(float),
            "high": df["high"].astype(float),
            "low": df["low"].astype(float),
            "close": df["close"].astype(float),
            "adj_close": df["close"].astype(float),
            "volume": df["volume"].astype(float),
        }
    )
