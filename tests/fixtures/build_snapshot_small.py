"""Regenerate the synthetic MCP test snapshot:

    uv run python tests/fixtures/build_snapshot_small.py

Writes tests/fixtures/snapshot_small/2026-11-20/ by feeding SYNTHETIC frames
(shaped like each ingest module's output, values made up) through the real
aipm.snapshot.build_snapshot pipeline. Not market data.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from aipm import snapshot as S

AS_OF = date(2026, 11, 20)
OUT = Path(__file__).parent / "snapshot_small"


def _bdays(n: int, end: date = AS_OF) -> list[str]:
    return [d.date().isoformat() for d in pd.bdate_range(end=pd.Timestamp(end), periods=n)]


def frames() -> dict[str, pd.DataFrame]:
    days = _bdays(90)
    prices = pd.DataFrame([
        {"ticker": t, "source": "yfinance", "price_date": d, "open": None, "high": None, "low": None,
         "close": round(base * (1 + 0.001 * i + 0.01 * ((i % 7) - 3) / 3), 4),
         "adj_close": round(base * (1 + 0.001 * i), 4), "volume": 1_000_000 + i}
        for t, base in (("SPY", 500.0), ("TLT", 90.0), ("GLD", 250.0), ("IBIT", 50.0), ("SMH", 280.0),
                        ("^VIX", 16.0), ("CL=F", 70.0))
        for i, d in enumerate(days)
    ])
    kalshi = pd.DataFrame([
        {"ticker": "KALSHI:KXFEDDECISION-26DEC-C25", "source": "kalshi", "price_date": d, "open": None,
         "high": None, "low": None, "close": 40.0 + i, "adj_close": None, "volume": 100.0}
        for i, d in enumerate(_bdays(10))
    ])
    movers = pd.DataFrame([
        {"obs_date": AS_OF.isoformat(), "direction": dr, "rank": r, "ticker": f"SYN{dr[0].upper()}{r}",
         "name": f"Synthetic {dr} {r}", "pct_change": (10 - r) * (1 if dr == "gainers" else -1),
         "price": 10.0 + r, "volume": 1000 * r, "source": "yfinance_screener"}
        for dr in ("gainers", "losers") for r in (1, 2)
    ])
    crypto = pd.DataFrame(
        [{"metric": "price", "entity": "bitcoin", "obs_date": d, "value": 90000.0 + 100 * i, "unit": "usd",
          "source": "coingecko"} for i, d in enumerate(_bdays(20))]
        + [{"metric": "etf_flow", "entity": "BTC:IBIT", "obs_date": d, "value": 50.0 - 5 * i, "unit": "usd_millions",
            "source": "farside"} for i, d in enumerate(_bdays(20))]
        + [{"metric": "stablecoin_supply", "entity": "total", "obs_date": d, "value": 3.0e11 + 1e8 * i,
            "unit": "usd", "source": "defillama"} for i, d in enumerate(_bdays(20))]
    )
    rss = pd.DataFrame([
        {"id": f"fed{i}", "source": "fed_press_all", "title": f"Synthetic Fed release {i}",
         "link": f"https://www.federalreserve.gov/synthetic/{i}", "published_at": f"2026-11-{19 - 3 * i:02d}T19:00:00+00:00",
         "summary": "Synthetic test item."} for i in range(4)
    ] + [
        {"id": "sp1", "source": "fed_speeches", "title": "Synthetic speech", "link": "https://www.federalreserve.gov/s/1",
         "published_at": "2026-11-17T15:00:00+00:00", "summary": "x" * 300},
        {"id": "w1", "source": "wsj_markets", "title": "Synthetic wire headline", "link": "https://example.com/w1",
         "published_at": "2026-11-20T13:00:00+00:00", "summary": None},
    ])
    fr = pd.DataFrame([{"id": "fr1", "source": "federal_register", "title": "[Treasury] Synthetic sanctions notice",
                        "link": "https://www.federalregister.gov/d/synthetic", "published_at": "2026-11-18",
                        "summary": "Synthetic abstract."}])
    ofac = pd.DataFrame([{"list_name": "OFAC_SDN", "entity_id": "99999", "entity_name": "SYNTHETIC ENTITY",
                          "program": "SYN", "action": "add", "action_date": "2026-11-19", "detail": None,
                          "source": "ofac"}])
    cal = pd.DataFrame([
        {"event_id": "fomc-dec", "category": "fomc", "event_date": "2026-12-09", "title": "FOMC meeting",
         "detail": "synthetic", "source": "manual"},
        {"event_id": "cpi-dec", "category": "macro_release", "event_date": "2026-12-10", "title": "CPI (Nov)",
         "detail": "synthetic", "source": "manual"},
    ])
    fred_rows = []
    for i, d in enumerate(_bdays(80)):
        rel = (date.fromisoformat(d) + timedelta(days=1)).isoformat()
        for sid, v in (("DGS2", 3.6 - i * 0.002), ("DGS10", 4.1 + i * 0.001), ("DGS30", 4.6), ("DFF", 3.63),
                       ("SOFR", 3.65), ("RRPONTSYD", 150.0 - i), ("BAMLH0A0HYM2", 3.0 + (i % 5) * 0.01)):
            fred_rows.append({"series_id": f"FRED:{sid}", "source": "fred", "obs_date": d, "value": v,
                              "vintage_date": rel, "metadata": None})
    for k, m in enumerate(pd.period_range("2025-09", "2026-10", freq="M")):
        rel = (m.end_time + pd.Timedelta(days=13)).date().isoformat()
        fred_rows.append({"series_id": "FRED:CPIAUCSL", "source": "fred", "obs_date": f"{m}-01",
                          "value": 320.0 + 0.8 * k, "vintage_date": rel, "metadata": None})
        fred_rows.append({"series_id": "FRED:UNRATE", "source": "fred", "obs_date": f"{m}-01",
                          "value": 4.2 + 0.01 * k, "vintage_date": (m.end_time + pd.Timedelta(days=6)).date().isoformat(),
                          "metadata": None})
    bls = pd.DataFrame([{"series_id": "BLS:CES0000000001", "source": "bls", "obs_date": f"{m}-01",
                         "value": 159000.0 + 50 * k, "vintage_date": "1970-01-01", "metadata": None}
                        for k, m in enumerate(pd.period_range("2026-01", "2026-10", freq="M"))])
    treasury = pd.DataFrame(
        [{"series_id": f"TREASURY:AUCTION:10-Year:{mt}", "source": "treasury_fiscal", "obs_date": d, "value": v,
          "vintage_date": "1970-01-01", "metadata": "SYNCUSIP"}
         for d in ("2026-10-08", "2026-11-12") for mt, v in (("high_yield", 4.1), ("bid_to_cover_ratio", 2.5))]
        + [{"series_id": "TREASURY:DEBT_OUTSTANDING", "source": "treasury_fiscal", "obs_date": d,
            "value": 3.8e13, "vintage_date": "1970-01-01", "metadata": None} for d in _bdays(5, date(2026, 11, 19))]
    )
    cftc = pd.DataFrame([
        {"report_type": rt, "market_name": mkt, "cftc_code": code, "report_date": d, "field_name": f, "value": v}
        for rt, mkt, code in (("legacy_futures_only", "GOLD - COMMODITY EXCHANGE INC.", "088691"),
                              ("tff_futures_and_options", "S&P 500 Consolidated - CHICAGO MERCANTILE EXCHANGE", "13874+"))
        for k, d in enumerate(("2026-11-03", "2026-11-10", "2026-11-17"))
        for f, v in (("noncomm_positions_long_all", 300.0 + 10 * k), ("noncomm_positions_short_all", 100.0),
                     ("lev_money_positions_long", 50.0), ("lev_money_positions_short", 80.0 + k),
                     ("open_interest_all", 1000.0))
    ])
    acm = pd.DataFrame([{"series_id": "NYFED:ACM:term_premium:10Y", "source": "nyfed", "obs_date": d,
                         "value": 0.5 + 0.001 * i, "vintage_date": "1970-01-01", "metadata": None}
                        for i, d in enumerate(_bdays(30, date(2026, 11, 19)))])
    ofr = pd.DataFrame([{"series_id": "OFR:REPO-DVP_AR_OO-P", "source": "ofr", "obs_date": d, "value": 3.7,
                         "vintage_date": "1970-01-01", "metadata": None} for d in _bdays(30, date(2026, 11, 19))])
    gpr = pd.DataFrame([{"series_id": "GPR:INDEX", "source": "gpr", "obs_date": f"{m}-01", "value": 100.0 + k,
                         "vintage_date": "1970-01-01", "metadata": None}
                        for k, m in enumerate(pd.period_range("2026-01", "2026-10", freq="M"))])
    return {
        "market_prices": prices, "kalshi": kalshi, "market_movers": movers, "crypto": crypto,
        "rss_wires": rss, "federal_register": fr, "ofac_sanctions": ofac, "calendar": cal,
        "fred": pd.DataFrame(fred_rows), "bls": bls, "treasury_fiscal": treasury, "cftc": cftc,
        "fed_scrapes": acm, "dealer_positioning": ofr, "gpr": gpr,
    }


def main() -> Path:
    manifest, files, feats = S.build_snapshot(
        frames(), AS_OF, live=False, notes=["SYNTHETIC TEST DATA: values are made up, not market data"],
        created_at=datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc),
    )
    return S.write_snapshot(OUT, manifest, files, feats)


if __name__ == "__main__":
    print(main())
