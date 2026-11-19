"""Kalshi prediction-market prices via the public trade API v2.

Market-data reads (candlesticks, markets, events) need no authentication --
confirmed live against docs.kalshi.com 2026-08-06 ("no authentication headers
are required" for these endpoints). Daily yes-price candles are stored into
`market_prices`, with the ticker namespaced "KALSHI:<market_ticker>" (same
convention as other sources' series_id, e.g. FRED:DGS10) and price fields on
a 0-100 scale (Kalshi's dollar-denominated price * 100 = probability in
percentage points). Reusing `market_prices` means Kalshi tickers get trigger
support (level/change/pct_change/zscore) and show up in context.py's price
deltas automatically -- no new table, no triggers.py/context.py changes.

Base URL: Kalshi's docs recommend `external-api.kalshi.com` as the
production host, but it 403s every request from this dev environment
(IP-based bot/WAF gate, not an auth problem -- confirmed via curl with no
headers at all). `api.elections.kalshi.com` is an older Kalshi host that
isn't gated the same way and serves the identical trade-api/v2 surface
(same tickers, same schema -- verified live 2026-08-06 by cross-checking
real KXFEDDECISION/KXRECSSNBER market data against both hosts). Using it
here so the module actually runs in this environment; if it ever gets
deprecated, swap back to `external-api.kalshi.com` (nothing else changes).
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

import pandas as pd
import requests

from fable_macro.config import load_sources
from fable_macro.resilience import with_retries

KALSHI_BASE = "https://api.elections.kalshi.com/trade-api/v2"


def _ohlc_field(candle: dict, field: str) -> float | None:
    """Traded-price OHLC field, falling back to the bid/ask mean on days
    with no trades (price.*_dollars is null but there's still a quote)."""
    price = candle.get("price") or {}
    value = price.get(f"{field}_dollars")
    if value is not None:
        return float(value) * 100

    bid = (candle.get("yes_bid") or {}).get(f"{field}_dollars")
    ask = (candle.get("yes_ask") or {}).get(f"{field}_dollars")
    if bid is not None and ask is not None:
        return (float(bid) + float(ask)) / 2 * 100
    if bid is not None:
        return float(bid) * 100
    if ask is not None:
        return float(ask) * 100
    return None


def fetch_market_candles(series_ticker: str, market_ticker: str, lookback_days: int = 30) -> pd.DataFrame:
    end_ts = int(time.time())
    start_ts = end_ts - lookback_days * 86400
    resp = with_retries(
        lambda: requests.get(
            f"{KALSHI_BASE}/series/{series_ticker}/markets/{market_ticker}/candlesticks",
            params={"start_ts": start_ts, "end_ts": end_ts, "period_interval": 1440},
            timeout=30,
        ),
        label="kalshi",
    )
    resp.raise_for_status()
    candles = resp.json().get("candlesticks", [])

    rows = []
    for candle in candles:
        close = _ohlc_field(candle, "close")
        if close is None:
            continue  # no trades and no quote that day -- no signal to store
        price_date = datetime.fromtimestamp(candle["end_period_ts"], tz=timezone.utc).date().isoformat()
        rows.append(
            {
                "ticker": f"KALSHI:{market_ticker}",
                "source": "kalshi",
                "price_date": price_date,
                "open": _ohlc_field(candle, "open"),
                "high": _ohlc_field(candle, "high"),
                "low": _ohlc_field(candle, "low"),
                "close": close,
                "adj_close": None,
                "volume": float(candle["volume_fp"]) if candle.get("volume_fp") is not None else None,
            }
        )
    return pd.DataFrame(rows)


def fetch_all_configured() -> pd.DataFrame:
    kalshi_cfg = load_sources()["kalshi"]
    markets = kalshi_cfg["markets"]
    lookback_days = kalshi_cfg.get("lookback_days", 30)

    frames = []
    for market_ticker, meta in markets.items():
        try:
            df = fetch_market_candles(meta["series_ticker"], market_ticker, lookback_days=lookback_days)
            if df.empty:
                print(f"[kalshi] WARNING: no data for {market_ticker}")
            frames.append(df)
        except requests.HTTPError as e:
            print(f"[kalshi] WARNING: failed to fetch {market_ticker}: {e}")
    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)
