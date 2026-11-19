from datetime import datetime, timezone

import responses

from fable_macro.ingest import kalshi


def _ts(iso_date: str) -> int:
    return int(datetime.fromisoformat(iso_date).replace(tzinfo=timezone.utc).timestamp())


@responses.activate
def test_fetch_market_candles_scales_price_to_percentage_and_casts_volume_to_float():
    # Kalshi's real candlesticks endpoint returns every *_dollars/volume_fp
    # value as a numeric string (e.g. "0.6500"), not a JSON number --
    # confirmed live 2026-08-06 against api.elections.kalshi.com.
    responses.add(
        responses.GET,
        f"{kalshi.KALSHI_BASE}/series/KXTEST/markets/KXTEST-26/candlesticks",
        json={
            "candlesticks": [
                {
                    "end_period_ts": _ts("2026-06-15"),
                    "price": {
                        "open_dollars": "0.6000",
                        "low_dollars": "0.5800",
                        "high_dollars": "0.6600",
                        "close_dollars": "0.6500",
                    },
                    "yes_bid": {"close_dollars": "0.6400"},
                    "yes_ask": {"close_dollars": "0.6600"},
                    "volume_fp": "120.00",
                }
            ]
        },
        status=200,
    )

    df = kalshi.fetch_market_candles("KXTEST", "KXTEST-26")

    assert len(df) == 1
    row = df.iloc[0]
    assert row["ticker"] == "KALSHI:KXTEST-26"
    assert row["source"] == "kalshi"
    assert row["price_date"] == "2026-06-15"
    assert row["close"] == 65.0
    assert row["open"] == 60.0
    assert row["volume"] == 120.0
    assert isinstance(row["volume"], float)  # must be numeric for the market_prices upsert, not str


@responses.activate
def test_fetch_market_candles_falls_back_to_bid_ask_mean_when_no_trades():
    # Real no-trade days omit the price open/high/low/close keys entirely
    # (only previous_dollars is present) rather than sending explicit nulls.
    responses.add(
        responses.GET,
        f"{kalshi.KALSHI_BASE}/series/KXTEST/markets/KXTEST-26/candlesticks",
        json={
            "candlesticks": [
                {
                    "end_period_ts": _ts("2026-06-16"),
                    "price": {"previous_dollars": "0.6000"},
                    "yes_bid": {"close_dollars": "0.6000"},
                    "yes_ask": {"close_dollars": "0.6400"},
                    "volume_fp": "0.00",
                }
            ]
        },
        status=200,
    )

    df = kalshi.fetch_market_candles("KXTEST", "KXTEST-26")

    assert len(df) == 1
    assert df.iloc[0]["close"] == 62.0  # mean(0.60, 0.64) * 100
    assert df.iloc[0]["volume"] == 0.0


@responses.activate
def test_fetch_market_candles_drops_days_with_no_price_and_no_quote():
    responses.add(
        responses.GET,
        f"{kalshi.KALSHI_BASE}/series/KXTEST/markets/KXTEST-26/candlesticks",
        json={
            "candlesticks": [
                {
                    "end_period_ts": _ts("2026-06-14"),
                    "price": {},
                    "yes_bid": {},
                    "yes_ask": {},
                    "volume_fp": "0.00",
                },
                {
                    "end_period_ts": _ts("2026-06-15"),
                    "price": {"close_dollars": "0.5000"},
                    "volume_fp": "10.00",
                },
            ]
        },
        status=200,
    )

    df = kalshi.fetch_market_candles("KXTEST", "KXTEST-26")

    assert len(df) == 1
    assert df.iloc[0]["price_date"] == "2026-06-15"


@responses.activate
def test_fetch_market_candles_returns_empty_on_no_candlesticks():
    responses.add(
        responses.GET,
        f"{kalshi.KALSHI_BASE}/series/KXTEST/markets/KXTEST-26/candlesticks",
        json={"candlesticks": []},
        status=200,
    )

    df = kalshi.fetch_market_candles("KXTEST", "KXTEST-26")
    assert df.empty
