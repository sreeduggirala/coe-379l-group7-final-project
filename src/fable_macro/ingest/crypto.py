"""Crypto ingestion: CoinGecko prices, DefiLlama stablecoin supply,
Farside BTC/ETH ETF flows. All free, no keys. Writes to crypto_flows.
"""

from __future__ import annotations

import io
from datetime import datetime, timezone

import pandas as pd
import requests

# Farside blocks the default urllib user-agent pandas.read_html would use;
# fetch with a browser-like UA ourselves and hand read_html the HTML text.
_BROWSER_HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}

from fable_macro.config import load_sources
from fable_macro.resilience import with_retries

COINGECKO_BASE = "https://api.coingecko.com/api/v3"
DEFILLAMA_STABLECOINS_URL = "https://stablecoins.llama.fi/stablecoincharts/all"


def fetch_coingecko_prices(coin_id: str, days: int = 30) -> pd.DataFrame:
    resp = with_retries(
        lambda: requests.get(
            f"{COINGECKO_BASE}/coins/{coin_id}/market_chart",
            params={"vs_currency": "usd", "days": days, "interval": "daily"},
            timeout=30,
        ),
        label="crypto/coingecko",
    )
    resp.raise_for_status()
    prices = resp.json().get("prices", [])

    rows = [
        {
            "metric": "price",
            "entity": coin_id,
            "obs_date": datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d"),
            "value": price,
            "unit": "usd",
            "source": "coingecko",
        }
        for ts_ms, price in prices
    ]
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    # CoinGecko's free tier ignores interval=daily for 2-90 day ranges and
    # returns hourly points instead, so a single calendar day can appear
    # several times -- collapse to one row per day (last/latest point,
    # i.e. that day's closing price) to match the crypto_flows primary key
    # (metric, entity, obs_date, source) and avoid an ON CONFLICT DO UPDATE
    # "affect row a second time" error from upserting duplicate keys.
    return df.groupby("obs_date", as_index=False).last()


def fetch_stablecoin_supply() -> pd.DataFrame:
    resp = with_retries(
        lambda: requests.get(DEFILLAMA_STABLECOINS_URL, timeout=30),
        label="crypto/defillama",
    )
    resp.raise_for_status()
    data = resp.json()

    rows = []
    for rec in data:
        usd = (rec.get("totalCirculatingUSD") or {}).get("peggedUSD")
        if usd is None:
            continue
        rows.append(
            {
                "metric": "stablecoin_supply",
                "entity": "total",
                "obs_date": datetime.fromtimestamp(int(rec["date"]), tz=timezone.utc).strftime("%Y-%m-%d"),
                "value": float(usd),
                "unit": "usd",
                "source": "defillama",
            }
        )
    return pd.DataFrame(rows)


def _clean_flow_value(raw) -> float | None:
    v = str(raw).strip()
    if v in ("-", "", "nan", "NaN"):
        return None
    negative = v.startswith("(") and v.endswith(")")
    v = v.strip("()").replace(",", "")
    try:
        f = float(v)
    except ValueError:
        return None
    return -f if negative else f


def fetch_farside_flows(url: str, entity_prefix: str) -> pd.DataFrame:
    """Scrape a Farside ETF-flow page. No public API (see build spec §2
    Crypto & Digital Assets); the site's daily flow table is the free path.
    Fragile by nature -- Farside can restyle the page without notice.
    """
    resp = with_retries(
        lambda: requests.get(url, headers=_BROWSER_HEADERS, timeout=30),
        label="crypto/farside",
    )
    resp.raise_for_status()
    tables = pd.read_html(io.StringIO(resp.text))
    df = tables[0]

    cols = list(df.columns.get_level_values(1))
    cols[0] = "date"
    cols[-1] = "Total"
    df.columns = cols

    trailer_labels = {"Total", "Average", "Maximum", "Minimum"}
    df = df[~df["date"].astype(str).isin(trailer_labels)]

    rows = []
    for _, row in df.iterrows():
        try:
            obs_date = pd.to_datetime(row["date"], format="%d %b %Y").strftime("%Y-%m-%d")
        except ValueError:
            continue
        for ticker in cols[1:]:
            value = _clean_flow_value(row[ticker])
            if value is None:
                continue
            entity = "TOTAL" if ticker == "Total" else ticker
            rows.append(
                {
                    "metric": "etf_flow",
                    "entity": f"{entity_prefix}:{entity}",
                    "obs_date": obs_date,
                    "value": value,
                    "unit": "usd_millions",
                    "source": "farside",
                }
            )
    return pd.DataFrame(rows)


def fetch_all_configured(days: int = 30) -> pd.DataFrame:
    cfg = load_sources()["crypto"]
    frames = []

    for coin_id in cfg["coingecko_ids"]:
        try:
            frames.append(fetch_coingecko_prices(coin_id, days=days))
        except requests.HTTPError as e:
            print(f"[crypto] WARNING: coingecko {coin_id} failed: {e}")

    try:
        frames.append(fetch_stablecoin_supply())
    except requests.HTTPError as e:
        print(f"[crypto] WARNING: defillama stablecoins failed: {e}")

    farside_cfg = cfg.get("farside", {})
    for prefix, key in (("BTC", "btc_url"), ("ETH", "eth_url")):
        url = farside_cfg.get(key)
        if not url:
            continue
        try:
            frames.append(fetch_farside_flows(url, prefix))
        except Exception as e:  # site restyle / parse failure shouldn't kill the run
            print(f"[crypto] WARNING: farside {prefix} failed: {e}")

    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)
