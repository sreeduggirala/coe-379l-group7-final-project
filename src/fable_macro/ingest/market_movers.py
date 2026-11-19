"""Market-wide top gainers/losers -- a daily snapshot, not a fixed
watchlist. Different tickers can show up every day, so unlike the fixed
mega-cap/sector/index tickers in market_prices (which ARE trended over
time via triggers.py), this has no history to trend against -- it's a
same-day-overwrite snapshot into `market_movers`, reported fresh each run.

Uses yfinance's screener API (`yfinance.screen`, confirmed working in the
installed yfinance==1.5.2 -- not the same thing as `Ticker(...).history()`,
which only handles single known tickers). The predefined 'day_gainers'/
'day_losers' bodies are Yahoo's own server-side screens
(percentchange > 3 AND region=us AND intradaymarketcap>=2B AND
intradayprice>=5 AND dayvolume>15000, sorted appropriately) -- verified
live 2026-08-06. `sector` came back unreliable/None on individual equity
quotes in that same test, so sector-level movers are derived elsewhere
(context.py, from the sector SPDR tickers market_prices already tracks)
rather than from this screener.
"""

from __future__ import annotations

from datetime import date

import pandas as pd
import yfinance as yf

from fable_macro.config import load_sources


def _quotes_to_rows(quotes: list[dict], direction: str, obs_date: str) -> list[dict]:
    rows = []
    for rank, quote in enumerate(quotes, start=1):
        rows.append(
            {
                "obs_date": obs_date,
                "direction": direction,
                "rank": rank,
                "ticker": quote.get("symbol"),
                "name": quote.get("shortName") or quote.get("longName"),
                "pct_change": quote.get("regularMarketChangePercent"),
                "price": quote.get("regularMarketPrice"),
                "volume": quote.get("regularMarketVolume"),
                "source": "yfinance_screener",
            }
        )
    return rows


def fetch_movers(top_n: int = 5) -> pd.DataFrame:
    obs_date = date.today().isoformat()
    rows = []
    for query, direction in (("day_gainers", "gainer"), ("day_losers", "loser")):
        result = yf.screen(query, count=top_n)
        rows.extend(_quotes_to_rows(result.get("quotes", []), direction, obs_date))
    return pd.DataFrame(rows)


def fetch_all_configured() -> pd.DataFrame:
    top_n = load_sources()["market_movers"]["top_n"]
    try:
        return fetch_movers(top_n=top_n)
    except Exception as e:  # yfinance's screener error types vary, like market_prices.py
        print(f"[market_movers] WARNING: screener fetch failed: {e}")
        return pd.DataFrame()
