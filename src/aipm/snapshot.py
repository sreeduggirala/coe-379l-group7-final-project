"""Snapshot builder (PR 7): run every ingest module, timestamp every row by
its *source* publication time, freeze the result under snapshots/<as_of>/.

    uv run python -m aipm.snapshot --as-of 2026-11-20      # historical, point-in-time
    uv run python -m aipm.snapshot --live                  # as_of = today
    uv run python -m aipm.snapshot --as-of 2026-11-20 --only market_prices,fred --out /tmp/snaps

Layout of snapshots/<as_of>/ (every data row carries its `input_id`):

    manifest.json      SnapshotManifest (src/aipm/models.py): the citable inputs
    prices.csv         input_id,source,ticker,date,close,adj_close,volume
                       (observed_at = the date's 16:00 ET close; see the manifest)
                       (yfinance ETFs/stocks/indices/futures, Kalshi, Databento)
    macro.csv          input_id,source,series_id,obs_date,value,metadata,
                       release_basis,observed_at  (FRED, BLS, EIA, Treasury, NY Fed ACM,
                       OFR, GPR; metadata = units or CUSIP where the source gives one)
    positioning.csv    input_id,source,report_type,market_name,cftc_code,report_date,
                       <position fields...>,observed_at  (CFTC COT, wide: one row per
                       report/market/date; long/short positions per trader category
                       and open interest)
    crypto.csv         input_id,source,metric,entity,date,value,unit,provider,observed_at
    movers.csv         input_id,source,date,direction,rank,ticker,name,pct_change,
                       price,volume,observed_at  (live snapshots only)
    (CSV files omit `key`: it is the input_id up to "@".)
    news.jsonl         {input_id,key,source,feed,title,link,published_at,summary,observed_at}
    calendar.jsonl     {input_id,key,source,category,event_date,title,detail,provider,
                       observed_at}
    sanctions.jsonl    {input_id,key,source,list_name,entity_id,entity_name,program,
                       action,action_date,detail,observed_at}
    features.json      [{input_id,key,subject,name,value,date,cls,observed_at,inputs,
                       description}]  (aipm.features)

Which inputs go in the manifest. Data files keep history for features and
context, but only these are citable, which keeps manifests small:
  - time series (prices, macro, positioning, crypto): the latest observation
    of each key, plus any observation still within its class's freshness
    limit at the as-of cutoff;
  - news, calendar, sanctions, movers: every retained item;
  - features: all.

observed_at rules (source time, never download time):
  - yfinance bars: the bar date's 16:00 America/New_York close; Databento
    17:00 ET; market movers 16:00 ET.
  - FRED: the observation's initial-release date from ALFRED (output_type=4),
    at 00:00 UTC of that date. Date-granular, so it overstates age by under a
    day (conservative for freshness). A daily series ALFRED can't serve with
    vintages is dated the next calendar day; a non-daily one is dropped.
  - Sources that publish dated observations without a release timestamp use
    a publication-lag rule, chosen as an upper bound on the usual lag so an
    as-of snapshot never sees data before it was released (see _LAG_RULES).
  - News: the feed's pubDate / publication_date / updateDate.
  - Calendar and OFAC rows have no source publication time: observed_at is
    the snapshot's as-of cutoff, freshness class `reference`.

As-of mode keeps only rows with observed_at <= the as-of cutoff (23:59:59 ET
on the as-of date). RSS feeds only return recent items, so historical
snapshots have thinner news; the manifest's coverage_notes say how thin.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import pandas as pd

from aipm.config import REPO_ROOT, load_sources
from aipm.features import compute_features
from aipm.ingest import REGISTRY
from aipm.models import ManifestInput, SnapshotManifest, load_portfolio_config

ET = ZoneInfo("America/New_York")
SNAPSHOTS_DIR = REPO_ROOT / "snapshots"

PRICE_LOOKBACK_ROWS = 260  # trading days per ticker
MACRO_LOOKBACK_YEARS = 5
DAILY_MACRO_LOOKBACK_YEARS = 2
NEWS_LOOKBACK_DAYS = 30
SUMMARY_MAX_CHARS = 400

# CFTC fields kept (the raw reports carry ~100 numeric fields per row).
_CFTC_FIELD = re.compile(
    r"^(open_interest_all|"
    r"(noncomm|comm|prod_merc|swap|m_money|dealer|asset_mgr|lev_money)"
    r"_positions_(long|short)(_all)?)$"
)
CFTC_LOOKBACK_WEEKS = 26
CRYPTO_LOOKBACK_DAYS = 90

# NY Fed ACM: keep the term premium at the benchmark maturities only.
_ACM_KEEP = {f"NYFED:ACM:term_premium:{m:02d}Y" for m in (2, 5, 10)}


# --------------------------------------------------------------------------
# Timestamps
# --------------------------------------------------------------------------


def _et(d: date | str, hh: int, mm: int = 0) -> pd.Timestamp:
    """`d` at hh:mm America/New_York, as a UTC Timestamp."""
    d = date.fromisoformat(str(d)[:10]) if not isinstance(d, date) else d
    return pd.Timestamp(datetime.combine(d, time(hh, mm), tzinfo=ET)).tz_convert("UTC")


def _utc_midnight(d: date | str) -> pd.Timestamp:
    d = date.fromisoformat(str(d)[:10]) if not isinstance(d, date) else d
    return pd.Timestamp(datetime.combine(d, time(0, 0), tzinfo=timezone.utc))


def as_of_cutoff(as_of: date) -> pd.Timestamp:
    """End of the as-of day in New York, UTC."""
    return pd.Timestamp(datetime.combine(as_of, time(23, 59, 59), tzinfo=ET)).tz_convert("UTC")


def _period_end(d: date) -> date:
    """Last day of the month containing d."""
    nxt = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    return nxt - timedelta(days=1)


def _plus_bdays(d: date, n: int) -> date:
    return (pd.Timestamp(d) + pd.offsets.BDay(n)).date()


@dataclass(frozen=True)
class LagRule:
    """observed_at = base(obs_date) + days, at hh:mm ET. `base` is the
    observation date itself, or the end of its month for monthly data."""

    days: int
    hh: int = 18
    month_end: bool = False
    business_days: bool = False
    note: str = ""

    def apply(self, obs_date: str) -> pd.Timestamp:
        d = date.fromisoformat(obs_date[:10])
        if self.month_end:
            d = _period_end(d)
        d = _plus_bdays(d, self.days) if self.business_days else d + timedelta(days=self.days)
        return _et(d, self.hh)

    @property
    def basis(self) -> str:
        unit = "bday" if self.business_days else "d"
        base = "month_end" if self.month_end else "obs_date"
        return f"lag_rule:{base}+{self.days}{unit}"


# series_id prefix -> rule. Upper bounds on usual publication lags.
_LAG_RULES: list[tuple[str, LagRule]] = [
    ("BLS:CU", LagRule(15, month_end=True, note="CPI: ~10-15 days after month end")),
    ("BLS:CE", LagRule(10, month_end=True, note="Employment Situation: first Friday after month")),
    ("BLS:LN", LagRule(10, month_end=True, note="Employment Situation: first Friday after month")),
    ("BLS:JT", LagRule(42, month_end=True, note="JOLTS: ~5-6 weeks after month end")),
    ("BLS:", LagRule(45, month_end=True, note="other BLS monthly series")),
    ("EIA:", LagRule(7, note="weekly reports: Wed/Thu after the week ending date")),
    ("TREASURY:AUCTION", LagRule(0, note="auction results: same afternoon")),
    ("TREASURY:DEBT", LagRule(1, business_days=True, note="Debt to the Penny: next business day")),
    ("OFR:NYPD", LagRule(9, note="primary dealer weekly statistics: ~8 days after week end")),
    ("OFR:", LagRule(1, business_days=True, note="repo rates/volumes: next business day")),
    ("NYFED:ACM", LagRule(1, business_days=True,
                          note="ACM: publication lag not documented; assumes next business day")),
    ("GPR:", LagRule(15, month_end=True, note="GPR index: updated ~10th of the next month")),
]


def _lag_rule(series_id: str) -> LagRule | None:
    for prefix, rule in _LAG_RULES:
        if series_id.startswith(prefix):
            return rule
    return None


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

_SECRET_PARAMS = {"api_key", "apikey", "registrationkey", "token", "key"}


def scrub_url(url: str | None) -> str:
    """Drop any credential-looking query parameter from a URL."""
    if not url:
        return ""
    parts = urlsplit(str(url))
    q = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() not in _SECRET_PARAMS]
    return urlunsplit(parts._replace(query=urlencode(q)))


def _sha256(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


def _h12(s: str) -> str:
    return hashlib.sha1(s.encode()).hexdigest()[:12]


def infer_cls(dates: pd.Series) -> str:
    """Freshness class from the median spacing of observation dates."""
    d = pd.to_datetime(pd.Series(sorted(set(dates))))
    if len(d) < 2:
        return "monthly"
    gap = d.diff().dt.days.median()
    if gap <= 4:
        return "daily"
    if gap <= 10:
        return "weekly"
    if gap <= 45:
        return "monthly"
    return "quarterly"


def period_label(obs_date: str, cls: str) -> str:
    d = date.fromisoformat(obs_date[:10])
    if cls == "monthly":
        return f"{d.year}-{d.month:02d}"
    if cls == "quarterly":
        return f"{d.year}-Q{(d.month - 1) // 3 + 1}"
    return d.isoformat()


def _clean_text(s, limit: int = SUMMARY_MAX_CHARS) -> str:
    if s is None or (isinstance(s, float) and math.isnan(s)):
        return ""
    s = re.sub(r"<[^>]+>", " ", str(s))
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _parse_published(v) -> pd.Timestamp | None:
    """News timestamps: ISO datetimes keep their zone; bare dates mean 00:00 ET."""
    if v is None or (isinstance(v, float) and math.isnan(v)) or v == "":
        return None
    s = str(v)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return _et(s, 0)
    ts = pd.to_datetime(s, utc=True, errors="coerce")
    return None if pd.isna(ts) else ts


# --------------------------------------------------------------------------
# Normalizers: module DataFrame -> standardized rows
#
# Every normalized frame has the meta columns
#   input_id, key, cls, observed_at (UTC Timestamp), source, source_url, period
# plus the payload columns written to its data file.
# --------------------------------------------------------------------------

META = ["input_id", "key", "cls", "observed_at", "source", "source_url", "period"]


@dataclass
class Ctx:
    as_of: date
    live: bool
    cutoff: pd.Timestamp
    notes: list[str] = field(default_factory=list)


def _yahoo_url(ticker: str) -> str:
    return f"https://finance.yahoo.com/quote/{quote(ticker, safe='')}/history"


def norm_prices(df: pd.DataFrame, ctx: Ctx, module: str) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()
    # A live snapshot taken before the close gets a partial row for today with
    # volume but no close: not an observation yet, and dated in the future.
    df = df[df["close"].notna()].copy()
    if df.empty:
        return pd.DataFrame()
    df["date"] = df["price_date"].astype(str).str[:10]
    df["key"] = "PRICE:" + df["ticker"].astype(str)
    df["input_id"] = df["key"] + "@" + df["date"]
    df["cls"] = "daily"
    hh = 17 if module == "databento_futures" else 16
    df["observed_at"] = [_et(d, hh) for d in df["date"]]
    if module == "kalshi":
        df["source_url"] = [
            f"https://api.elections.kalshi.com/trade-api/v2/markets/{t.split(':', 1)[1]}" for t in df["ticker"]
        ]
    elif module == "databento_futures":
        df["source_url"] = "https://databento.com/datasets/GLBX.MDP3"
    else:
        df["source_url"] = [_yahoo_url(t) for t in df["ticker"]]
    df["period"] = df["date"]
    df["source"] = module
    cols = ["ticker", "date", "close", "adj_close", "volume"]
    return df[META + cols]


def _macro_source_url(series_id: str) -> str:
    src = load_sources()
    ns, _, rest = series_id.partition(":")
    if ns == "FRED":
        return f"https://fred.stlouisfed.org/series/{rest}"
    if ns == "BLS":
        return f"https://data.bls.gov/timeseries/{rest}"
    if ns == "EIA":
        meta = src["eia"]["series"].get(rest, {})
        return (f"https://api.eia.gov/v2/{meta.get('route', '')}/data/"
                f"?frequency={meta.get('frequency', 'weekly')}&data[0]=value&facets[series][]={rest}")
    if ns == "TREASURY":
        if rest.startswith("AUCTION"):
            return "https://fiscaldata.treasury.gov/datasets/treasury-securities-auctions-data/"
        return "https://fiscaldata.treasury.gov/datasets/debt-to-the-penny/"
    if ns == "OFR":
        return f"https://data.financialresearch.gov/v1/series/full?mnemonic={rest}"
    if ns == "NYFED":
        return src["fed_scrapes"]["nyfed_acm_term_premium"]["url"]
    if ns == "GPR":
        return src["gpr"]["url"]
    return ""


def norm_macro(df: pd.DataFrame, ctx: Ctx, module: str) -> pd.DataFrame:
    """series_observations-shaped frames (FRED, BLS, EIA, Treasury, NY Fed, OFR, GPR)."""
    if df.empty:
        return pd.DataFrame()
    df = df.copy()
    if module == "fed_scrapes":
        df = df[df["series_id"].isin(_ACM_KEEP)]
    out = []
    for sid, g in df.groupby("series_id", sort=True):
        g = g.drop_duplicates(subset=["obs_date"], keep="last").sort_values("obs_date").copy()
        cls = infer_cls(g["obs_date"])
        if module == "fred":
            vint = g["vintage_date"].astype(str)
            if (vint != "1970-01-01").all():
                g["observed_at"] = [_utc_midnight(v) for v in vint]
                g["release_basis"] = "alfred_initial_release"
            elif cls == "daily":
                g["observed_at"] = [_utc_midnight(date.fromisoformat(d) + timedelta(days=1)) for d in g["obs_date"]]
                g["release_basis"] = "lag_rule:obs_date+1d(no_alfred_vintages)"
                ctx.notes.append(f"fred: {sid} has no ALFRED vintages; dated obs_date+1 day")
            else:
                ctx.notes.append(f"fred: {sid} has no ALFRED vintages and is not daily; excluded "
                                 "(no source release time)")
                continue
        else:
            rule = _lag_rule(sid)
            if rule is None:
                ctx.notes.append(f"{module}: no publication-lag rule for {sid}; excluded")
                continue
            g["observed_at"] = [rule.apply(d) for d in g["obs_date"]]
            g["release_basis"] = rule.basis
        g["cls"] = cls
        g["period"] = [period_label(d, cls) for d in g["obs_date"]]
        if g["period"].duplicated().any():
            # Irregular series (e.g. Treasury auctions: several per month for
            # some terms) would collide on a month label; use the date instead.
            g["period"] = g["obs_date"].astype(str).str[:10]
        out.append(g)
    if not out:
        return pd.DataFrame()
    df = pd.concat(out, ignore_index=True)
    df["key"] = df["series_id"]
    df["input_id"] = df["key"] + "@" + df["period"]
    df["source"] = module
    df["source_url"] = [_macro_source_url(s) for s in df["series_id"]]
    df = df.drop_duplicates(subset=["input_id"], keep="last")
    cols = ["series_id", "obs_date", "value", "metadata", "release_basis"]
    return df[META + cols]


def norm_cftc(df: pd.DataFrame, ctx: Ctx, module: str) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()
    df = df[df["field_name"].str.match(_CFTC_FIELD)].copy()
    if df.empty:
        return pd.DataFrame()
    # Wide: one row per report/market/date (= one input), one column per field.
    idx = ["report_type", "market_name", "cftc_code", "report_date"]
    df = df.pivot_table(index=idx, columns="field_name", values="value", aggfunc="last").reset_index()
    df.columns.name = None
    fields = sorted(c for c in df.columns if c not in idx)
    res_ids = load_sources()["cftc"]["reports"]
    df["key"] = "CFTC:" + df["report_type"] + ":" + df["cftc_code"].astype(str)
    df["input_id"] = df["key"] + "@" + df["report_date"]
    df["cls"] = "weekly"
    # COT positions as of Tuesday are released Friday 15:30 ET.
    df["observed_at"] = [_et(date.fromisoformat(d) + timedelta(days=3), 18) for d in df["report_date"]]
    df["source"] = module
    df["source_url"] = [f"https://publicreporting.cftc.gov/resource/{res_ids[r]}.json" for r in df["report_type"]]
    df["period"] = df["report_date"]
    return df[META + idx + fields]


def norm_crypto(df: pd.DataFrame, ctx: Ctx, module: str) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()
    df = df.copy()
    df["date"] = df["obs_date"].astype(str).str[:10]
    df["key"] = "CRYPTO:" + df["metric"] + ":" + df["entity"].astype(str)
    df["input_id"] = df["key"] + "@" + df["date"]
    df["cls"] = "daily"
    # A daily value is complete at the end of its UTC day.
    df["observed_at"] = [_utc_midnight(date.fromisoformat(d) + timedelta(days=1)) for d in df["date"]]
    farside = load_sources()["crypto"]["farside"]
    urls = {
        "defillama": "https://stablecoins.llama.fi/stablecoincharts/all",
    }

    def url(row) -> str:
        if row["provider"] == "coingecko":
            return f"https://www.coingecko.com/en/coins/{row['entity']}"
        if row["provider"] == "farside":
            return farside["eth_url"] if str(row["entity"]).lower().startswith("eth") else farside["btc_url"]
        return urls.get(row["provider"], "")

    df["provider"] = df["source"]
    df["source"] = module
    df["source_url"] = df.apply(url, axis=1)
    df["period"] = df["date"]
    df = df.drop_duplicates(subset=["input_id"], keep="last")
    cols = ["metric", "entity", "date", "value", "unit", "provider"]
    return df[META + cols]


def norm_movers(df: pd.DataFrame, ctx: Ctx, module: str) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()
    df = df.copy()
    df["date"] = df["obs_date"].astype(str).str[:10]
    df["key"] = "MOVER:" + df["direction"] + ":" + df["rank"].astype(str)
    df["input_id"] = df["key"] + "@" + df["date"]
    df["cls"] = "daily"
    df["observed_at"] = [_et(d, 16) for d in df["date"]]
    df["source"] = module
    df["source_url"] = [
        f"https://finance.yahoo.com/markets/stocks/{'gainers' if str(d).startswith('gainer') else 'losers'}/"
        for d in df["direction"]
    ]
    df["period"] = df["date"]
    cols = ["date", "direction", "rank", "ticker", "name", "pct_change", "price", "volume"]
    return df[META + cols]


def news_key(source: str) -> str:
    return "NEWS:FED" if source.startswith("fed_") else f"NEWS:{source}"


def norm_news(df: pd.DataFrame, ctx: Ctx, module: str) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()
    df = df.copy()
    df["observed_at"] = [_parse_published(v) for v in df["published_at"]]
    missing = int(df["observed_at"].isna().sum())
    if missing:
        ctx.notes.append(f"{module}: {missing} item(s) without a publication time excluded")
    df = df[df["observed_at"].notna()].copy()
    if df.empty:
        return pd.DataFrame()
    df["feed"] = df["source"]
    df["source"] = module
    df["key"] = [news_key(s) for s in df["feed"]]
    df["input_id"] = [f"{k}:{_h12(str(i))}" for k, i in zip(df["key"], df["id"])]
    df["cls"] = "news"
    df["source_url"] = df["link"].fillna("")
    df["period"] = [ts.date().isoformat() for ts in df["observed_at"]]
    df["published_at"] = [ts.isoformat() for ts in df["observed_at"]]
    df["title"] = [_clean_text(t, 300) for t in df["title"]]
    df["summary"] = [_clean_text(s) for s in df["summary"]]
    df = df.drop_duplicates(subset=["input_id"], keep="first")
    cols = ["feed", "title", "link", "published_at", "summary"]
    return df[META + cols]


_CAL_URLS = {
    "fomc": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
    "macro_release": "https://www.bls.gov/schedule/news_release/",
    "treasury_auction": "https://fiscaldata.treasury.gov/datasets/upcoming-auctions/",
    "mega_cap_earnings": "https://finance.yahoo.com/calendar/earnings",
}


def norm_calendar(df: pd.DataFrame, ctx: Ctx, module: str) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()
    df = df.copy()
    df["event_date"] = df["event_date"].astype(str).str[:10]
    # Context about what is coming: events from the as-of date onward, 60 days out.
    lo, hi = ctx.as_of.isoformat(), (ctx.as_of + timedelta(days=60)).isoformat()
    df = df[(df["event_date"] >= lo) & (df["event_date"] <= hi)].copy()
    if df.empty:
        return pd.DataFrame()
    df["key"] = "CAL:" + df["category"]
    df["input_id"] = "CAL:" + df["event_id"].astype(str).map(_h12)
    df["cls"] = "reference"
    df["observed_at"] = ctx.cutoff
    df["provider"] = df["source"]
    df["source"] = module
    df["source_url"] = [_CAL_URLS.get(c, "") for c in df["category"]]
    df["period"] = df["event_date"]
    cols = ["category", "event_date", "title", "detail", "provider"]
    return df[META + cols]


def norm_sanctions(df: pd.DataFrame, ctx: Ctx, module: str) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()
    df = df.copy()
    df["action_date"] = df["action_date"].astype(str).str[:10]
    df = df[df["action_date"] <= ctx.as_of.isoformat()].copy()
    if df.empty:
        return pd.DataFrame()
    df["key"] = "OFAC:" + df["list_name"]
    df["input_id"] = "OFAC:" + df["entity_id"].astype(str) + "@" + df["action_date"]
    df["cls"] = "reference"
    df["observed_at"] = ctx.cutoff
    df["source_url"] = load_sources()["ofac_sanctions"]["url"]
    df["source"] = module
    df["period"] = df["action_date"]
    cols = ["list_name", "entity_id", "entity_name", "program", "action", "action_date", "detail"]
    return df[META + cols]


# module -> (normalizer, output file)
ROUTES = {
    "market_prices": (norm_prices, "prices.csv"),
    "kalshi": (norm_prices, "prices.csv"),
    "databento_futures": (norm_prices, "prices.csv"),
    "market_movers": (norm_movers, "movers.csv"),
    "crypto": (norm_crypto, "crypto.csv"),
    "rss_wires": (norm_news, "news.jsonl"),
    "federal_register": (norm_news, "news.jsonl"),
    "congress": (norm_news, "news.jsonl"),
    "ofac_sanctions": (norm_sanctions, "sanctions.jsonl"),
    "calendar": (norm_calendar, "calendar.jsonl"),
    "fred": (norm_macro, "macro.csv"),
    "bls": (norm_macro, "macro.csv"),
    "eia": (norm_macro, "macro.csv"),
    "treasury_fiscal": (norm_macro, "macro.csv"),
    "fed_scrapes": (norm_macro, "macro.csv"),
    "dealer_positioning": (norm_macro, "macro.csv"),
    "gpr": (norm_macro, "macro.csv"),
    "cftc": (norm_cftc, "positioning.csv"),
}
assert set(ROUTES) == set(REGISTRY), "every ingest module needs a snapshot route"

TIME_SERIES_FILES = {"prices.csv", "macro.csv", "positioning.csv", "crypto.csv"}


# --------------------------------------------------------------------------
# Fetching (network)
# --------------------------------------------------------------------------


def fetch_module(module: str, as_of: date, live: bool) -> pd.DataFrame:
    """Call one ingest module with lookbacks sized to reach back past `as_of`."""
    m = importlib.import_module(f"aipm.ingest.{module}")
    days_back = max(0, (date.today() - as_of).days)
    if module == "market_prices":
        return m.fetch_all_configured(period="2y")
    if module == "fred":
        start = as_of.replace(year=as_of.year - MACRO_LOOKBACK_YEARS).isoformat()
        return m.fetch_all_configured(observation_start=start, as_of=None if live else as_of.isoformat(),
                                      vintaged=True)
    if module == "bls":
        return m.fetch_all_configured(start_year=as_of.year - MACRO_LOOKBACK_YEARS)
    if module == "treasury_fiscal":
        frames = [m.fetch_auction_results(days_back=120 + days_back), m.fetch_debt_outstanding(days_back=30 + days_back)]
        frames = [f for f in frames if not f.empty]
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if module == "cftc":
        return m.fetch_all_configured(weeks_back=26 + days_back // 7 + 1)
    if module == "crypto":
        return m.fetch_all_configured(days=min(365, 30 + days_back))
    if module == "calendar":
        return m.fetch_all_configured(as_of=None if live else as_of)
    if module == "federal_register":
        return m.fetch_all_configured(published_lte=None if live else as_of.isoformat(), per_page=50)
    return m.fetch_all_configured()


# --------------------------------------------------------------------------
# Build (pure, given fetched frames)
# --------------------------------------------------------------------------


def _trim(name: str, df: pd.DataFrame, ctx: Ctx) -> pd.DataFrame:
    if df.empty:
        return df
    if name == "prices.csv":
        df = df.sort_values("date").groupby("ticker", group_keys=False).tail(PRICE_LOOKBACK_ROWS)
    elif name == "macro.csv":
        daily_floor = ctx.as_of.replace(year=ctx.as_of.year - DAILY_MACRO_LOOKBACK_YEARS).isoformat()
        floor = ctx.as_of.replace(year=ctx.as_of.year - MACRO_LOOKBACK_YEARS).isoformat()
        keep = ((df["cls"] == "daily") & (df["obs_date"] >= daily_floor)) | (
            (df["cls"] != "daily") & (df["obs_date"] >= floor))
        df = df[keep]
    elif name == "news.jsonl":
        floor = ctx.cutoff - pd.Timedelta(days=NEWS_LOOKBACK_DAYS)
        df = df[df["observed_at"] >= floor]
    elif name == "positioning.csv":
        floor = (ctx.as_of - timedelta(weeks=CFTC_LOOKBACK_WEEKS)).isoformat()
        df = df[df["report_date"] >= floor]
    elif name == "crypto.csv":
        floor = (ctx.as_of - timedelta(days=CRYPTO_LOOKBACK_DAYS)).isoformat()
        df = df[df["date"] >= floor]
    return df


def _select_manifest_rows(name: str, df: pd.DataFrame, ctx: Ctx, limits_s: dict[str, int]) -> pd.DataFrame:
    """Which rows of a data file are citable (one manifest entry per input_id)."""
    one = df.drop_duplicates(subset=["input_id"], keep="last")
    if name not in TIME_SERIES_FILES:
        return one
    age_s = (ctx.cutoff - one["observed_at"]).dt.total_seconds()
    within = age_s <= one["cls"].map(limits_s)
    latest = one["observed_at"] == one.groupby("key")["observed_at"].transform("max")
    return one[within | latest]


def _manifest_input(row: pd.Series, sha: str) -> ManifestInput:
    return ManifestInput(
        id=row["input_id"],
        key=row["key"],
        cls=row["cls"],
        observed_at=row["observed_at"].to_pydatetime(),
        source=row["source"],
        source_url=scrub_url(row["source_url"]),
        sha256=sha,
        period=row.get("period"),
    )


def build_snapshot(frames: dict[str, pd.DataFrame], as_of: date, live: bool,
                   notes: list[str] | None = None, created_at: datetime | None = None
                   ) -> tuple[SnapshotManifest, dict[str, pd.DataFrame], list[dict]]:
    """Normalize, filter to the as-of cutoff, trim, compute features, and
    pick the citable inputs. Pure: no network, no disk."""
    ctx = Ctx(as_of=as_of, live=live, cutoff=as_of_cutoff(as_of), notes=list(notes or []))
    by_file: dict[str, list[pd.DataFrame]] = {}
    for module, df in frames.items():
        normalizer, fname = ROUTES[module]
        n = normalizer(df, ctx, module) if df is not None else pd.DataFrame()
        if n.empty:
            continue
        n = n[n["observed_at"] <= ctx.cutoff]
        by_file.setdefault(fname, []).append(n)

    files: dict[str, pd.DataFrame] = {}
    for fname, parts in by_file.items():
        df = pd.concat(parts, ignore_index=True)
        df = _trim(fname, df, ctx)
        if not df.empty:
            files[fname] = df.reset_index(drop=True)

    prices = files.get("prices.csv", pd.DataFrame())
    macro = files.get("macro.csv", pd.DataFrame())
    feats = compute_features(prices, macro.assign(date=macro["period"]) if not macro.empty else macro)

    cfg = load_portfolio_config()
    limits_s = {c: d * 86400 for c, d in cfg.freshness_days.items()}
    inputs: list[ManifestInput] = []
    payload_cols = {}
    for fname, df in sorted(files.items()):
        payload = [c for c in df.columns if c not in ("cls", "observed_at", "source_url", "period")]
        payload_cols[fname] = payload
        shas = {iid: _sha256(g[payload].to_dict(orient="records")) for iid, g in df.groupby("input_id")}
        for _, row in _select_manifest_rows(fname, df, ctx, limits_s).iterrows():
            inputs.append(_manifest_input(row, shas[row["input_id"]]))
    for f in feats:
        inputs.append(ManifestInput(
            id=f["input_id"], key=f["key"], cls=f["cls"], observed_at=f["observed_at"].to_pydatetime(),
            source="features", source_url=scrub_url(f["source_url"]),
            sha256=_sha256({k: f[k] for k in ("input_id", "value", "inputs")}), period=f["date"],
        ))

    news = files.get("news.jsonl", pd.DataFrame())
    n_news = len(news)
    n_fed = int((news["key"] == "NEWS:FED").sum()) if n_news else 0
    if not live:
        ctx.notes.append(f"as-of mode: {n_news} news item(s) on or before the cutoff ({n_fed} Fed); "
                         "RSS feeds only return recent items, so news coverage is thinner than live")
    ctx.notes.append("macro releases without source timestamps use upper-bound publication-lag rules "
                     "(release_basis column in macro.csv)")

    manifest = SnapshotManifest(
        snapshot_id=f"{as_of.isoformat()}-{'live' if live else 'asof'}",
        as_of=as_of.isoformat(),
        created_at=created_at or datetime.now(timezone.utc),
        mode="live" if live else "as_of",
        coverage_notes=ctx.notes,
        inputs=sorted(inputs, key=lambda i: i.id),
    )
    return manifest, files, feats


# --------------------------------------------------------------------------
# Writing
# --------------------------------------------------------------------------


def _jsonable(v):
    if isinstance(v, pd.Timestamp):
        return v.isoformat()
    if isinstance(v, float) and math.isnan(v):
        return None
    return v


def write_snapshot(out_dir: Path, manifest: SnapshotManifest, files: dict[str, pd.DataFrame],
                   feats: list[dict]) -> Path:
    d = out_dir / manifest.as_of
    d.mkdir(parents=True, exist_ok=True)
    for stale in d.iterdir():
        if stale.is_file():
            stale.unlink()
    (d / "manifest.json").write_text(manifest.model_dump_json(indent=2) + "\n")
    for fname, df in files.items():
        # `key` is input_id up to "@"; prices' observed_at is the documented
        # 16:00 ET close rule (and is in the manifest for citable rows).
        drop = ["cls", "source_url", "period"] + (["key"] if fname.endswith(".csv") else [])
        drop += ["observed_at"] if fname == "prices.csv" else []
        df = df.drop(columns=drop, errors="ignore").copy()
        if "observed_at" in df:
            df["observed_at"] = [ts.isoformat() for ts in df["observed_at"]]
        for c in ("close", "adj_close", "volume", "value", "price", "pct_change"):
            if c in df:
                df[c] = pd.to_numeric(df[c], errors="coerce")
        if "volume" in df:
            df["volume"] = df["volume"].round().astype("Int64")
        df = df.round(4 if fname == "prices.csv" else 6)
        if fname.endswith(".csv"):
            df.to_csv(d / fname, index=False)
        else:
            with open(d / fname, "w") as fh:
                for rec in df.to_dict(orient="records"):
                    fh.write(json.dumps({k: _jsonable(v) for k, v in rec.items()}) + "\n")
    feats_out = [{k: _jsonable(v) for k, v in f.items() if k != "source_url"} for f in feats]
    # One feature per line: diffable and greppable without pretty-print bloat.
    (d / "features.json").write_text("[\n" + ",\n".join(json.dumps(f) for f in feats_out) + "\n]\n")
    return d


def run(as_of: date, live: bool, only: set[str] | None, skip: set[str], out_dir: Path) -> Path:
    frames: dict[str, pd.DataFrame] = {}
    notes: list[str] = []
    for module in REGISTRY:
        if (only and module not in only) or module in skip:
            continue
        try:
            df = fetch_module(module, as_of, live)
            frames[module] = df
            status = f"{len(df)} rows" if not df.empty else "no rows"
            notes.append(f"{module}: ok ({status})")
            print(f"  [{module:18s}] ok      {len(df):7d} rows")
        except Exception as e:  # each module fails independently
            msg = str(e).splitlines()[0][:200]
            notes.append(f"{module}: FAILED: {msg}")
            print(f"  [{module:18s}] FAILED  {msg}")
    manifest, files, feats = build_snapshot(frames, as_of, live, notes)
    d = write_snapshot(out_dir, manifest, files, feats)
    size = sum(p.stat().st_size for p in d.iterdir())
    print(f"=== wrote {d} ({len(manifest.inputs)} citable inputs, {size / 1e6:.2f} MB) ===")
    return d


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build a frozen data snapshot.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--as-of", help="YYYY-MM-DD: point-in-time snapshot as of that date's close")
    g.add_argument("--live", action="store_true", help="snapshot as of today")
    ap.add_argument("--only", help="comma-separated ingest modules to run")
    ap.add_argument("--skip", help="comma-separated ingest modules to skip")
    ap.add_argument("--out", default=str(SNAPSHOTS_DIR), help="output root (default: snapshots/)")
    args = ap.parse_args(argv)

    live = bool(args.live)
    as_of = date.today() if live else date.fromisoformat(args.as_of)
    if as_of > date.today():
        ap.error("--as-of cannot be in the future")
    only = set(args.only.split(",")) if args.only else None
    skip = set(args.skip.split(",")) if args.skip else set()
    unknown = ((only or set()) | skip) - set(REGISTRY)
    if unknown:
        ap.error(f"unknown module(s): {', '.join(sorted(unknown))}")
    print(f"=== snapshot as_of={as_of} mode={'live' if live else 'as_of'} ===")
    run(as_of, live, only, skip, Path(args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
