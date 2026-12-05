from datetime import date

from aipm.ingest import calendar


def test_fomc_meetings_reads_real_config():
    df = calendar.fomc_meetings()
    assert not df.empty
    assert set(df["category"]) == {"fomc"}
    assert (df["title"] == "FOMC meeting").all()


def test_macro_releases_reads_real_config():
    df = calendar.macro_releases()
    assert not df.empty
    assert set(df["category"]) == {"macro_release"}
    assert {"CPI", "PCE", "GDP", "Employment Situation (NFP)", "JOLTS"} <= set(df["title"])
    # event_id must be stable/deterministic for the same config content --
    # upsert idempotency depends on this not changing run to run.
    assert calendar.macro_releases()["event_id"].tolist() == df["event_id"].tolist()


def test_mega_cap_earnings_builds_one_row_per_ticker_date(monkeypatch):
    class _FakeTicker:
        def __init__(self, symbol):
            self.symbol = symbol

        @property
        def calendar(self):
            if self.symbol == "AAPL":
                return {"Earnings Date": [date(2026, 10, 29)]}
            if self.symbol == "MSFT":
                return {"Earnings Date": [date(2026, 10, 27), date(2026, 10, 28)]}
            return {}

    monkeypatch.setattr(calendar.yf, "Ticker", _FakeTicker)
    monkeypatch.setattr(calendar, "MEGA_CAP_TICKERS", ["AAPL", "MSFT", "NVDA"])

    df = calendar.mega_cap_earnings()

    assert set(df["category"]) == {"mega_cap_earnings"}
    assert len(df[df["title"] == "AAPL earnings"]) == 1
    assert len(df[df["title"] == "MSFT earnings"]) == 2  # a date range -> one row per candidate
    assert df[df["title"] == "NVDA earnings"].empty  # no calendar data -- skipped, not an error


def test_mega_cap_earnings_skips_ticker_gracefully_on_error(monkeypatch):
    class _FakeTicker:
        def __init__(self, symbol):
            self.symbol = symbol

        @property
        def calendar(self):
            raise RuntimeError("boom")

    monkeypatch.setattr(calendar.yf, "Ticker", _FakeTicker)
    monkeypatch.setattr(calendar, "MEGA_CAP_TICKERS", ["AAPL"])

    df = calendar.mega_cap_earnings()
    assert df.empty


def test_treasury_auctions_are_point_in_time_and_deduplicated(monkeypatch):
    calls = []
    rec = {"auction_date": "2026-10-15", "security_type": "Bill", "security_term": "4-Week", "cusip": "X1"}

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [rec]}

    def fake_get(url, params, timeout):
        calls.append((url, params["filter"]))
        return _Resp()

    monkeypatch.setattr(calendar.requests, "get", fake_get)
    df = calendar.upcoming_treasury_auctions(date(2026, 10, 14))
    assert len(calls) == 2  # upcoming_auctions and auctions_query
    for _, f in calls:
        assert "auction_date:gte:2026-10-14" in f and "announcemt_date:lte:2026-10-14" in f
    assert len(df) == 1  # the same auction in both datasets appears once


def test_backfill_skips_earnings_but_live_keeps_them(monkeypatch):
    called = []
    monkeypatch.setattr(calendar, "upcoming_treasury_auctions", lambda as_of=None: calendar.pd.DataFrame())
    monkeypatch.setattr(calendar, "mega_cap_earnings", lambda: called.append(1) or calendar.pd.DataFrame())
    calendar.fetch_all_configured(as_of=date(2026, 11, 4))
    assert called == []
    calendar.fetch_all_configured()
    assert called == [1]
