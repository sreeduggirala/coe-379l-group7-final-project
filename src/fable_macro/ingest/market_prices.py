"""Daily OHLCV market prices via yfinance. Free, no key."""

from __future__ import annotations

import pandas as pd
import yfinance as yf

from fable_macro.config import load_sources


def fetch_ticker(ticker: str, period: str = "60d") -> pd.DataFrame:
    hist = yf.Ticker(ticker).history(period=period, auto_adjust=False)
    if hist.empty:
        return pd.DataFrame()

    hist = hist.reset_index()
    hist["price_date"] = hist["Date"].dt.strftime("%Y-%m-%d")
    return pd.DataFrame(
        {
            "ticker": ticker,
            "source": "yfinance",
            "price_date": hist["price_date"],
            "open": hist["Open"],
            "high": hist["High"],
            "low": hist["Low"],
            "close": hist["Close"],
            "adj_close": hist.get("Adj Close", hist["Close"]),
            "volume": hist["Volume"],
        }
    )


def fetch_all_configured(period: str = "1y") -> pd.DataFrame:
    # 1y default so z-score triggers (60-day lookback) have enough runway
    # from the first run; daily re-runs just top up the last few rows.
    tickers = load_sources()["market_prices"]["tickers"]

    frames = []
    for ticker in tickers:
        try:
            df = fetch_ticker(ticker, period=period)
            if df.empty:
                print(f"[market_prices] WARNING: no data for {ticker}")
            frames.append(df)
        except Exception as e:  # yfinance raises varied exception types
            print(f"[market_prices] WARNING: failed to fetch {ticker}: {e}")
    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)
