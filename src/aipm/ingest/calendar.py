"""Catalyst calendar -- build spec §7. Free sources only:

- FOMC meeting dates: fixed annual schedule, hand-maintained in
  config/calendar.yaml (the Fed publishes no API for this -- verified live
  2026-08-05 against federalreserve.gov/monetarypolicy/fomccalendars.htm).
- Macro release dates (CPI, Employment Situation/NFP, JOLTS, GDP, PCE):
  also hand-maintained in config/calendar.yaml, for the same reason as
  FOMC -- BLS blocks automated fetching site-wide (confirmed via both
  direct requests and WebFetch, 403 either way, consistent with their
  stated bot policy, which this pipeline respects rather than works
  around) and BEA has no machine-readable calendar API either, just an
  HTML schedule page. Verified 2026-08-06 against BLS's and BEA's own
  schedule pages. This is exactly why the build spec lists Trading
  Economics as a paid Month-1 addition: a licensed calendar API is the
  practical path to a live-fetched version of this, not scraping.
- Mega-cap earnings dates: live-fetched via yfinance's `Ticker.calendar`
  (free, no key) for the same 6-ticker mega-cap watchlist market_prices.py
  tracks. Unlike FOMC/macro releases, these are estimates that can shift
  as a company's IR department finalizes its date -- a shifted estimate
  lands as a new calendar_events row (event_id hashes in the date) rather
  than updating one in place; the stale row simply ages out of the
  next-14-days window `context.py` reads. Not worth building
  staleness-cleanup for.
- Upcoming Treasury auctions: the same FiscalData endpoint
  treasury_fiscal.py already uses for settled auctions, just filtered to
  future auction_date instead of past.
"""

from __future__ import annotations

import hashlib
from datetime import date, timedelta

import pandas as pd
import requests
import yaml
import yfinance as yf

from aipm.config import REPO_ROOT
from aipm.resilience import with_retries

CALENDAR_YAML = REPO_ROOT / "config" / "calendar.yaml"
FISCAL_BASE = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service"

# Same 6-name mega-cap watchlist as market_prices.py/context.py's trigger
# basket -- kept as its own constant here since calendar.py has no other
# dependency on config/sources.yaml's flat ticker:label map.
MEGA_CAP_TICKERS = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META"]


def _event_id(category: str, event_date: str, detail: str) -> str:
    return hashlib.sha1(f"{category}:{event_date}:{detail}".encode()).hexdigest()


def fomc_meetings() -> pd.DataFrame:
    meetings = yaml.safe_load(CALENDAR_YAML.read_text())["fomc_meetings"]
    rows = [
        {
            "event_id": _event_id("fomc", m["date"], m["detail"]),
            "event_date": m["date"],
            "category": "fomc",
            "title": "FOMC meeting",
            "detail": m["detail"],
            "source": "federalreserve.gov (manual, verified 2026-08-05)",
        }
        for m in meetings
    ]
    return pd.DataFrame(rows)


def macro_releases() -> pd.DataFrame:
    releases = yaml.safe_load(CALENDAR_YAML.read_text())["macro_releases"]
    rows = [
        {
            "event_id": _event_id("macro_release", r["date"], f"{r['indicator']}:{r['detail']}"),
            "event_date": r["date"],
            "category": "macro_release",
            "title": r["indicator"],
            "detail": r["detail"],
            "source": "bls.gov / bea.gov (manual, verified 2026-08-06)",
        }
        for r in releases
    ]
    return pd.DataFrame(rows)


def mega_cap_earnings() -> pd.DataFrame:
    rows = []
    for ticker in MEGA_CAP_TICKERS:
        try:
            earnings_dates = yf.Ticker(ticker).calendar.get("Earnings Date") or []
        except Exception as e:
            print(f"[calendar] WARNING: failed to fetch earnings date for {ticker}: {e}")
            continue
        for d in earnings_dates:
            event_date = d.isoformat()
            detail = f"{ticker} earnings (estimated date)"
            rows.append(
                {
                    "event_id": _event_id("mega_cap_earnings", event_date, ticker),
                    "event_date": event_date,
                    "category": "mega_cap_earnings",
                    "title": f"{ticker} earnings",
                    "detail": detail,
                    "source": "yfinance",
                }
            )
    return pd.DataFrame(rows)


# Treasury publishes auctions in two FiscalData datasets: upcoming_auctions (the
# schedule) and auctions_query (settled results). Both lag, and either can stall
# upstream (both stopped at mid-October 2026 records), so query both.
_AUCTION_ENDPOINTS = ("v1/accounting/od/upcoming_auctions", "v1/accounting/od/auctions_query")


def upcoming_treasury_auctions(as_of: date | None = None, days_ahead: int = 45) -> pd.DataFrame:
    """Auctions known on `as_of` (default today): announced on or before it and
    held from it to `days_ahead` days later. The announcement filter keeps a
    backfilled snapshot from seeing auctions scheduled after its date."""
    as_of = as_of or date.today()
    since, until = as_of.isoformat(), (as_of + timedelta(days=days_ahead)).isoformat()
    params = {
        "filter": f"auction_date:gte:{since},auction_date:lte:{until},announcemt_date:lte:{since}",
        "sort": "auction_date",
        "page[size]": "200",
    }
    rows: dict[str, dict] = {}
    for endpoint in _AUCTION_ENDPOINTS:
        resp = with_retries(
            lambda: requests.get(f"{FISCAL_BASE}/{endpoint}", params=params, timeout=30),
            label="calendar",
        )
        resp.raise_for_status()
        for rec in resp.json().get("data", []):
            term = rec.get("security_term", "")
            sec_type = rec.get("security_type", "")
            detail = f"{sec_type} {term} auction (CUSIP {rec.get('cusip', '')})"
            event_id = _event_id("treasury_auction", rec["auction_date"], detail)
            rows.setdefault(event_id, {  # the same auction can appear in both datasets
                "event_id": event_id,
                "event_date": rec["auction_date"],
                "category": "treasury_auction",
                "title": f"{term} {sec_type} auction".strip(),
                "detail": detail,
                "source": "treasury_fiscaldata",
            })
    return pd.DataFrame(list(rows.values()))


def fetch_all_configured(as_of: date | None = None) -> pd.DataFrame:
    """`as_of` set means a backfill: yfinance only knows today's earnings
    estimates, which a past date could not have seen, so earnings are skipped."""
    frames = [fomc_meetings(), macro_releases(), upcoming_treasury_auctions(as_of)]
    if as_of is None or as_of >= date.today():
        frames.append(mega_cap_earnings())
    else:
        print(f"[calendar] backfill as of {as_of}: skipping earnings (yfinance has only current estimates)")
    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)
