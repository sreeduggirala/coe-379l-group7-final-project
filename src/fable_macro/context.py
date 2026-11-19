"""Context assembly -- build spec §8 "run loop" step 3.

Bundles the regime-state doc, the trigger sweep, data deltas (latest vs
week-ago/month-ago) for every ingested series and price, the last 24h of
headlines, open scorecard calls, upcoming catalysts, and the last 2
published issues into one object the draft pass can read start to finish.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pandas as pd

from fable_macro.config import REPO_ROOT
from fable_macro.scorecard import list_open_calls
from fable_macro.storage.db import get_connection, select_all
from fable_macro.triggers import evaluate_all

REGIME_STATE_PATH = REPO_ROOT / "docs" / "regime_state.md"
BOOK_PATH = REPO_ROOT / "docs" / "book.md"
ISSUES_DIR = REPO_ROOT / "issues"

# The 11 Select Sector SPDR ETFs market_prices.py already tracks (config/
# sources.yaml). yfinance's screener 'sector' field came back unreliable/
# None on individual equity quotes (verified live 2026-08-06), so "today's
# biggest sector mover" is derived from these already-tracked tickers'
# own daily price moves instead of a live sector-scoped screen.
SECTOR_ETF_TICKERS = {
    "XLE": "Energy",
    "XLF": "Financials",
    "XLK": "Technology",
    "XLV": "Health Care",
    "XLI": "Industrials",
    "XLY": "Consumer Discretionary",
    "XLP": "Consumer Staples",
    "XLU": "Utilities",
    "XLB": "Materials",
    "XLRE": "Real Estate",
    "XLC": "Communication Services",
}


def load_regime_state() -> str:
    if not REGIME_STATE_PATH.exists():
        return "(no regime-state doc found at docs/regime_state.md)"
    return REGIME_STATE_PATH.read_text()


def load_book() -> str:
    if not BOOK_PATH.exists():
        return "(no book doc found at docs/book.md)"
    return BOOK_PATH.read_text()


def load_prior_issues(n: int = 2) -> list[dict]:
    if not ISSUES_DIR.exists():
        return []
    files = sorted(ISSUES_DIR.glob("*.md"), reverse=True)[:n]
    return [{"filename": f.name, "content": f.read_text()} for f in files]


def _nearest_before(series: pd.Series, target) -> tuple | None:
    eligible = series[series.index <= target]
    if eligible.empty:
        return None
    return eligible.index[-1], float(eligible.iloc[-1])


def _series_delta(series: pd.Series) -> dict | None:
    if series.empty:
        return None
    latest_date = series.index[-1]
    latest_value = float(series.iloc[-1])
    result = {"latest_date": latest_date.strftime("%Y-%m-%d"), "latest_value": latest_value}

    wow = _nearest_before(series, latest_date - pd.Timedelta(days=7))
    if wow and wow[0] != latest_date:
        result["wow_change"] = latest_value - wow[1]
        result["wow_date"] = wow[0].strftime("%Y-%m-%d")

    mom = _nearest_before(series, latest_date - pd.Timedelta(days=30))
    if mom and mom[0] != latest_date:
        result["mom_change"] = latest_value - mom[1]
        result["mom_date"] = mom[0].strftime("%Y-%m-%d")

    return result


def collect_series_deltas(conn) -> dict[str, dict]:
    df = select_all(conn, "series_observations", "series_id,obs_date,value")
    if df.empty:
        return {}
    df = df.sort_values(["series_id", "obs_date"])
    deltas = {}
    for series_id, sub in df.groupby("series_id"):
        s = pd.Series(sub["value"].values, index=pd.to_datetime(sub["obs_date"]))
        d = _series_delta(s)
        if d:
            deltas[series_id] = d
    return deltas


def collect_price_deltas(conn) -> dict[str, dict]:
    df = select_all(conn, "market_prices", "ticker,price_date,close")
    if df.empty:
        return {}
    df = df.sort_values(["ticker", "price_date"])
    deltas = {}
    for ticker, sub in df.groupby("ticker"):
        s = pd.Series(sub["close"].values, index=pd.to_datetime(sub["price_date"]))
        d = _series_delta(s)
        if d:
            deltas[ticker] = d
    return deltas


def collect_recent_news(conn, hours: int = 24) -> pd.DataFrame:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    df = select_all(
        conn, "news_headlines", "source,title,link,published_at",
        build=lambda q: q.gte("published_at", cutoff),
    )
    if df.empty:
        return df
    return df.sort_values("published_at", ascending=False).reset_index(drop=True)


def collect_upcoming_catalysts(conn, days_ahead: int = 14) -> pd.DataFrame:
    until = (date.today() + timedelta(days=days_ahead)).isoformat()
    df = select_all(
        conn, "calendar_events", "event_date,category,title,detail",
        build=lambda q: q.gte("event_date", date.today().isoformat()).lte("event_date", until),
    )
    if df.empty:
        return df
    return df.sort_values("event_date").reset_index(drop=True)


def collect_recent_sanctions(conn, days: int = 7) -> pd.DataFrame:
    # A longer window than collect_recent_news' 24h -- sanctions actions
    # are lower-frequency than daily wire volume, so "this week's OFAC
    # actions" is more useful than "today's."
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    df = select_all(
        conn, "sanctions_actions", "action_date,action,entity_name,program,detail",
        build=lambda q: q.gte("action_date", cutoff),
    )
    if df.empty:
        return df
    return df.sort_values("action_date", ascending=False).reset_index(drop=True)


def collect_market_movers(conn) -> pd.DataFrame:
    today = date.today().isoformat()
    df = select_all(
        conn, "market_movers", "direction,rank,ticker,name,pct_change,price",
        build=lambda q: q.eq("obs_date", today),
    )
    if df.empty:
        return df
    return df.sort_values(["direction", "rank"]).reset_index(drop=True)


def collect_sector_movers(conn) -> dict | None:
    """Today's biggest-moving sector SPDR, both directions -- derived from
    market_prices (already-tracked sector tickers), not a live screener.
    """
    df = select_all(
        conn, "market_prices", "ticker,price_date,close",
        build=lambda q: q.in_("ticker", list(SECTOR_ETF_TICKERS)),
    )
    if df.empty:
        return None
    df = df.sort_values(["ticker", "price_date"])

    changes = {}
    for ticker, sub in df.groupby("ticker"):
        if len(sub) < 2:
            continue
        prev_close, latest_close = sub["close"].iloc[-2], sub["close"].iloc[-1]
        if prev_close:
            changes[ticker] = (latest_close - prev_close) / prev_close * 100
    if not changes:
        return None

    top_up_ticker = max(changes, key=changes.get)
    top_down_ticker = min(changes, key=changes.get)
    return {
        "top_up": {"ticker": top_up_ticker, "name": SECTOR_ETF_TICKERS[top_up_ticker], "pct_change": changes[top_up_ticker]},
        "top_down": {"ticker": top_down_ticker, "name": SECTOR_ETF_TICKERS[top_down_ticker], "pct_change": changes[top_down_ticker]},
    }


def assemble_context(conn=None) -> dict:
    conn = conn or get_connection()
    return {
        "as_of": date.today().isoformat(),
        "regime_state": load_regime_state(),
        "book": load_book(),
        "triggers": evaluate_all(conn),
        "series_deltas": collect_series_deltas(conn),
        "price_deltas": collect_price_deltas(conn),
        "recent_news": collect_recent_news(conn).to_dict("records"),
        "open_calls": list_open_calls(conn=conn).to_dict("records"),
        "upcoming_catalysts": collect_upcoming_catalysts(conn).to_dict("records"),
        "recent_sanctions": collect_recent_sanctions(conn).to_dict("records"),
        "market_movers": collect_market_movers(conn).to_dict("records"),
        "sector_movers": collect_sector_movers(conn),
        "prior_issues": load_prior_issues(),
    }


def _fmt_change(value) -> str:
    if value is None:
        return "--"
    sign = "+" if value >= 0 else ""
    return f"{sign}{value:.3f}"


def render_context_markdown(ctx: dict) -> str:
    parts = [f"# Context bundle -- as of {ctx['as_of']}\n"]

    parts.append("## Regime state\n")
    parts.append(ctx["regime_state"] + "\n")

    parts.append("## The book (standing frameworks)\n")
    parts.append(ctx["book"] + "\n")

    triggers = ctx["triggers"]
    fired = [t for t in triggers if t["status"] == "fired"]
    cooling = [t for t in triggers if t["status"] == "cooling"]
    quiet_count = len(triggers) - len(fired) - len(cooling)
    parts.append("## Trigger sweep\n")
    if fired:
        parts.append("**Fired:**")
        for t in fired:
            parts.append(f"- `{t['id']}` ({t['category']}): {t['description']} -- latest {t['latest_value']} @ {t['latest_date']}")
    if cooling:
        parts.append("**Cooling (fired recently, not today):**")
        for t in cooling:
            parts.append(f"- `{t['id']}` ({t['category']}): {t['description']} -- latest {t['latest_value']} @ {t['latest_date']}")
    parts.append(f"_{quiet_count} other triggers quiet or lacking sufficient data._\n")

    parts.append("## Data deltas (series_observations)\n")
    parts.append("| series_id | latest_date | latest | WoW | MoM |")
    parts.append("|---|---|---|---|---|")
    for series_id, d in sorted(ctx["series_deltas"].items()):
        parts.append(
            f"| {series_id} | {d['latest_date']} | {d['latest_value']:.4f} "
            f"| {_fmt_change(d.get('wow_change'))} | {_fmt_change(d.get('mom_change'))} |"
        )
    parts.append("")

    parts.append("## Data deltas (market_prices, close)\n")
    parts.append("| ticker | latest_date | latest | WoW | MoM |")
    parts.append("|---|---|---|---|---|")
    for ticker, d in sorted(ctx["price_deltas"].items()):
        parts.append(
            f"| {ticker} | {d['latest_date']} | {d['latest_value']:.4f} "
            f"| {_fmt_change(d.get('wow_change'))} | {_fmt_change(d.get('mom_change'))} |"
        )
    parts.append("")

    parts.append("## Today's biggest movers\n")
    movers = ctx["market_movers"]
    gainers = [m for m in movers if m["direction"] == "gainer"]
    losers = [m for m in movers if m["direction"] == "loser"]
    if gainers:
        parts.append("**Stocks -- top gainers:**")
        for m in gainers:
            parts.append(f"- {m['ticker']} ({m['name']}): +{m['pct_change']:.2f}% @ {m['price']}")
    if losers:
        parts.append("**Stocks -- top losers:**")
        for m in losers:
            parts.append(f"- {m['ticker']} ({m['name']}): {m['pct_change']:.2f}% @ {m['price']}")
    if not gainers and not losers:
        parts.append("_No market-movers snapshot available._")
    sector = ctx["sector_movers"]
    if sector:
        up, down = sector["top_up"], sector["top_down"]
        parts.append(
            f"\n**Sectors:** {up['name']} ({up['ticker']}) leads +{up['pct_change']:.2f}%; "
            f"{down['name']} ({down['ticker']}) lags {down['pct_change']:.2f}%."
        )
    parts.append("")

    parts.append("## Headlines, last 24h\n")
    if ctx["recent_news"]:
        for n in ctx["recent_news"]:
            parts.append(f"- [{n['source']}] [{n['title']}]({n['link']})")
    else:
        parts.append("_No headlines in the last 24h._")
    parts.append("")

    parts.append("## Recent sanctions actions (OFAC SDN), last 7 days\n")
    if ctx["recent_sanctions"]:
        for s in ctx["recent_sanctions"]:
            parts.append(f"- {s['action_date']} ({s['action']}): {s['entity_name']} -- {s['program']} ({s['detail']})")
    else:
        parts.append("_No new OFAC SDN actions in the last 7 days._")
    parts.append("")

    parts.append("## Upcoming catalysts (next 14 days)\n")
    if ctx["upcoming_catalysts"]:
        for c in ctx["upcoming_catalysts"]:
            event_date = pd.Timestamp(c["event_date"]).strftime("%Y-%m-%d")
            parts.append(f"- {event_date} ({c['category']}): {c['title']} -- {c['detail']}")
    else:
        parts.append("_No catalysts in the calendar for the next 14 days._")
    parts.append("")

    parts.append("## Open scorecard calls\n")
    if ctx["open_calls"]:
        for c in ctx["open_calls"]:
            parts.append(f"- ({c['issue_date']}, {c['category']}) {c['statement']} -- horizon {c['horizon_date']}")
    else:
        parts.append("_No open calls due._")
    parts.append("")

    parts.append("## Prior issues\n")
    if ctx["prior_issues"]:
        for issue in ctx["prior_issues"]:
            parts.append(f"### {issue['filename']}\n")
            parts.append(issue["content"])
    else:
        parts.append("_No prior issues published yet._")

    return "\n".join(parts)


if __name__ == "__main__":
    print(render_context_markdown(assemble_context()))
