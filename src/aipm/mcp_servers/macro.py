"""Macro MCP server: FRED, BLS, EIA, Treasury, NY Fed term premium, OFR repo
and dealer data, the Geopolitical Risk index, and CFTC positioning. Reads
only the snapshot in $AIPM_SNAPSHOT.

    AIPM_SNAPSHOT=snapshots/2026-11-20 uv run python -m aipm.mcp_servers.macro
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import pandas as pd
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from aipm.config import load_sources
from aipm.mcp_servers._store import Store, dumps, num, server_log_level, snapshot_dir_from_env

MAX_LOOKBACK = 60
MAX_SERIES = 80

# Headline series for the dashboard, with the change feature that matters most.
DASHBOARD = [
    ("FRED:DFF", "chg_20"), ("FRED:SOFR", "chg_20"), ("FRED:DGS2", "chg_20"), ("FRED:DGS10", "chg_20"),
    ("FRED:DGS30", "chg_20"), ("FRED:CPIAUCSL", "pct_12"), ("FRED:CPILFESL", "pct_12"),
    ("FRED:PCEPILFE", "pct_12"), ("FRED:UNRATE", "chg_1"), ("FRED:PAYEMS", "chg_1"), ("FRED:ICSA", "chg_4"),
    ("FRED:GDPNOW", "chg_1"), ("FRED:BAMLH0A0HYM2", "chg_20"), ("FRED:BAMLC0A0CM", "chg_20"),
    ("FRED:DTWEXBGS", "pct_20"), ("FRED:VIXCLS", "chg_5"), ("FRED:UMCSENT", "chg_1"), ("GPR:INDEX", "chg_1"),
]
CURVE = ("10s2s", "30s10s", "10y_minus_ffr")
LIQUIDITY_PREFIXES = ("OFR:", "NYFED:ACM", "FRED:RRPONTSYD", "FRED:WALCL", "FRED:SOFR", "FRED:M2SL",
                      "TREASURY:DEBT")
POSITION_CATEGORIES = ("noncomm", "comm", "m_money", "prod_merc", "swap", "lev_money", "asset_mgr", "dealer")


@lru_cache(maxsize=1)
def _labels() -> dict[str, str]:
    src = load_sources()
    out: dict[str, str] = {}
    for sid, label in src["fred"]["series"].items():
        out[f"FRED:{sid}"] = label
    for sid, label in src["bls"]["series"].items():
        out[f"BLS:{sid}"] = label
    for sid, meta in src["eia"]["series"].items():
        out[f"EIA:{sid}"] = meta.get("label", sid) if isinstance(meta, dict) else str(meta)
    for sid, label in src["ofr_dealer"]["series"].items():
        out[f"OFR:{sid}"] = label if isinstance(label, str) else sid
    out.update({"GPR:INDEX": "Geopolitical Risk Index", "GPR:THREAT": "GPR Threats sub-index",
                "GPR:ACT": "GPR Acts sub-index", "TREASURY:DEBT_OUTSTANDING": "Total public debt outstanding, USD"})
    for m in (2, 5, 10):
        out[f"NYFED:ACM:term_premium:{m:02d}Y"] = f"ACM {m}-year Treasury term premium, %"
    return out


def _row_item(store: Store, r) -> dict:
    return {"period": r["input_id"].split("@", 1)[1], "value": num(r["value"]),
            **store.freshness(r["input_id"], r.get("observed_at"))}


def build_server(snapshot_dir: Path | str | None = None) -> MCPServer:
    store = Store(Path(snapshot_dir) if snapshot_dir else snapshot_dir_from_env())
    server = MCPServer(
        "aipm-macro",
        log_level=server_log_level(),
        instructions="Macro, rates, liquidity and positioning data from a frozen snapshot. "
        "Each series is dated by its release time; cite input_ids (FEAT:* ids for changes).",
    )
    macro = store.macro

    def latest(series_id: str) -> pd.Series | None:
        g = macro[macro["series_id"] == series_id]
        return None if g.empty else g.iloc[-1]

    def feature(subject: str, name: str) -> dict | None:
        for f in store.features_by_subject.get(subject, []):
            if f["name"] == name:
                return {"name": name, "value": num(f["value"]),
                        **store.freshness(f["input_id"], f["observed_at"], f["cls"])}
        return None

    @server.tool(structured_output=False)
    def list_series(prefix: str | None = None) -> str:
        """Available macro series (FRED:, BLS:, EIA:, OFR:, NYFED:, GPR:, TREASURY:) with label,
        latest period and value. Optional `prefix` filters (e.g. "FRED:"). Treasury auction
        results are in get_liquidity."""
        out = []
        for sid, g in macro.groupby("series_id", sort=True):
            if sid.startswith("TREASURY:AUCTION") or (prefix and not sid.startswith(prefix)):
                continue
            last = g.iloc[-1]
            out.append({"series_id": sid, "label": _labels().get(sid), **_row_item(store, last)})
        return dumps({**store.header(), "series": out[:MAX_SERIES], "truncated": len(out) > MAX_SERIES})

    @server.tool(structured_output=False)
    def get_series(series_id: str, lookback: int = 12) -> str:
        """Observations of one series, newest last, with release-time freshness.
        `lookback` = number of observations (max 60)."""
        g = macro[macro["series_id"] == series_id]
        if g.empty:
            raise ToolError(f"no series {series_id!r} in this snapshot; see list_series")
        n = max(1, min(int(lookback), MAX_LOOKBACK))
        rows = [_row_item(store, r) for _, r in g.tail(n).iterrows()]
        feats = [f for f in (feature(series_id, nm) for nm in ("chg_1", "pct_1", "chg_12", "pct_12", "chg_4",
                                                                 "pct_4", "chg_5", "chg_20", "pct_20", "zscore_60"))
                 if f]
        return dumps({**store.header(), "series_id": series_id, "label": _labels().get(series_id),
                      "release_basis": g.iloc[-1].get("release_basis"), "rows": rows, "features": feats})

    @server.tool(structured_output=False)
    def get_macro_dashboard() -> str:
        """One-screen macro summary: policy rates, Treasury yields, inflation (YoY %),
        labor, growth nowcast, credit spreads, dollar, VIX, sentiment, geopolitical risk,
        and yield-curve slopes (percentage points)."""
        rows = []
        for sid, feat_name in DASHBOARD:
            last = latest(sid)
            if last is None:
                continue
            rows.append({"series_id": sid, "label": _labels().get(sid), **_row_item(store, last),
                         "change": feature(sid, feat_name)})
        curve = [f for f in (feature("CURVE", n) for n in CURVE) if f]
        return dumps({**store.header(), "dashboard": rows, "curve": curve})

    @server.tool(structured_output=False)
    def get_positioning(market: str | None = None, limit: int = 15) -> str:
        """CFTC Commitments of Traders: net positions (long minus short) by trader category
        and week-over-week change, latest report per market and report type. Optional
        `market` substring (e.g. "GOLD", "S&P 500", "UST 10Y", "EURO FX"); `limit` max 40.
        Without `market`, `markets` lists every available market name."""
        pos = store.positioning
        if pos.empty:
            return dumps({**store.header(), "positioning": []})
        if market:
            pos = pos[pos["market_name"].str.contains(market, case=False, regex=False)]
            if pos.empty:
                markets = sorted(store.positioning["market_name"].unique())
                raise ToolError(f"no market matching {market!r}; markets: {markets[:30]}")
        out = []
        for (rt, code), g in pos.sort_values("report_date").groupby(["report_type", "cftc_code"], sort=True):
            last, prev = g.iloc[-1], (g.iloc[-2] if len(g) >= 2 else None)
            nets = {}
            for cat in POSITION_CATEGORIES:
                lc = next((c for c in (f"{cat}_positions_long_all", f"{cat}_positions_long") if c in g), None)
                sc = next((c for c in (f"{cat}_positions_short_all", f"{cat}_positions_short") if c in g), None)
                if not lc or not sc or pd.isna(last[lc]) or pd.isna(last[sc]):
                    continue
                net = last[lc] - last[sc]
                chg = (net - (prev[lc] - prev[sc])) if prev is not None and not pd.isna(prev[lc]) else None
                nets[cat] = {"net": num(net), "wow": num(chg)}
            out.append({"market": last["market_name"], "report_type": rt, "report_date": last["report_date"],
                        "open_interest": num(last.get("open_interest_all")), "net": nets,
                        **store.freshness(last["input_id"], last.get("observed_at"), "weekly")})
        n = max(1, min(int(limit), 40))
        extra = {} if market else {"markets": sorted(store.positioning["market_name"].unique())}
        return dumps({**store.header(), "positioning": out[:n], "truncated": len(out) > n, **extra})

    @server.tool(structured_output=False)
    def get_liquidity() -> str:
        """Funding and liquidity: Fed balance sheet and reverse repo, SOFR, repo rates and
        volumes (OFR), primary-dealer fails, NY Fed ACM term premiums, Treasury debt
        outstanding, and the latest Treasury auction results (high yield, bid-to-cover)."""
        series = []
        for sid, g in macro.groupby("series_id", sort=True):
            if sid.startswith(LIQUIDITY_PREFIXES):
                last = g.iloc[-1]
                series.append({"series_id": sid, "label": _labels().get(sid), **_row_item(store, last),
                               "change": feature(sid, "chg_20") or feature(sid, "chg_4") or feature(sid, "chg_1")})
        auctions = macro[macro["series_id"].str.startswith("TREASURY:AUCTION")]
        recent = []
        if not auctions.empty:
            a = auctions.sort_values("obs_date").tail(16)
            for _, r in a.iloc[::-1].iterrows():
                _, _, term, metric = r["series_id"].split(":", 3)
                recent.append({"term": term.replace("_", " "), "metric": metric, "auction_date": r["obs_date"],
                               "value": num(r["value"]), **store.freshness(r["input_id"], r.get("observed_at"))})
        return dumps({**store.header(), "series": series, "recent_auctions": recent})

    return server


def main() -> None:
    build_server().run("stdio")


if __name__ == "__main__":
    main()
