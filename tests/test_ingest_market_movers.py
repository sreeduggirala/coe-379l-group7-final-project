from fable_macro.ingest import market_movers

_GAINERS = {
    "quotes": [
        {"symbol": "AAA", "shortName": "Alpha Corp", "regularMarketPrice": 10.0,
         "regularMarketChangePercent": 12.5, "regularMarketVolume": 1000},
        {"symbol": "BBB", "shortName": "Beta Inc", "regularMarketPrice": 20.0,
         "regularMarketChangePercent": 8.0, "regularMarketVolume": 2000},
    ]
}
_LOSERS = {
    "quotes": [
        {"symbol": "CCC", "shortName": None, "longName": "Gamma LLC", "regularMarketPrice": 5.0,
         "regularMarketChangePercent": -15.0, "regularMarketVolume": 3000},
    ]
}


def test_fetch_movers_assigns_rank_and_direction(monkeypatch):
    def fake_screen(query, count=5):
        return _GAINERS if query == "day_gainers" else _LOSERS

    monkeypatch.setattr(market_movers.yf, "screen", fake_screen)

    df = market_movers.fetch_movers(top_n=5)

    gainers = df[df["direction"] == "gainer"].sort_values("rank")
    assert gainers["ticker"].tolist() == ["AAA", "BBB"]
    assert gainers["rank"].tolist() == [1, 2]

    losers = df[df["direction"] == "loser"]
    assert losers.iloc[0]["ticker"] == "CCC"
    assert losers.iloc[0]["name"] == "Gamma LLC"  # falls back to longName when shortName is None
    assert losers.iloc[0]["pct_change"] == -15.0


def test_fetch_all_configured_returns_empty_on_screener_error(monkeypatch):
    def fake_screen(query, count=5):
        raise RuntimeError("boom")

    monkeypatch.setattr(market_movers.yf, "screen", fake_screen)

    df = market_movers.fetch_all_configured()
    assert df.empty
