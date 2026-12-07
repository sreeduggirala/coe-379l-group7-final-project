"""Price MCP server: portfolio assets, market context, features, crypto,
prediction markets. Reads only the snapshot in $AIPM_SNAPSHOT.

    AIPM_SNAPSHOT=snapshots/2026-11-20 uv run python -m aipm.mcp_servers.prices
"""

from __future__ import annotations

from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from aipm.config import load_sources
from aipm.mcp_servers._store import Store, dumps, num, server_log_level, snapshot_dir_from_env

MAX_LOOKBACK = 260
FEATURE_SUMMARY = ("ret_1d", "ret_5d", "ret_20d", "vol_20d")


def _feature_items(store: Store, subject: str, names=None) -> list[dict]:
    out = []
    for f in store.features_by_subject.get(subject, []):
        if names and f["name"] not in names:
            continue
        out.append({"name": f["name"], "value": num(f["value"]), "description": f["description"],
                    **store.freshness(f["input_id"], f["observed_at"], f["cls"])})
    return out


def _latest_price(store: Store, ticker: str) -> dict | None:
    g = store.prices[store.prices["ticker"] == ticker]
    if g.empty:
        return None
    row = g.iloc[-1]
    return {"ticker": ticker, "date": row["date"], "close": num(row["close"]),
            **store.freshness(row["input_id"], store.price_observed_at(row), "daily")}


def build_server(snapshot_dir: Path | str | None = None) -> MCPServer:
    store = Store(Path(snapshot_dir) if snapshot_dir else snapshot_dir_from_env())
    server = MCPServer(
        "aipm-prices",
        log_level=server_log_level(),
        instructions="Daily closing prices and price-derived features from a frozen snapshot. "
        "Cite the input_id of any number you use; prefer FEAT:* ids for returns and volatility.",
    )
    universe = store.portfolio

    @server.tool(structured_output=False)
    def list_assets(group: str | None = None) -> str:
        """The whole allocatable universe by asset-class group in one reply, with each
        asset's latest close and 1/5/20-day returns and 20-day volatility (percent).
        Call it once with no group; `group` (e.g. us_sectors, commodities) only filters."""
        groups = universe.groups
        if group is not None and group not in groups:
            raise ToolError(f"unknown group {group!r}; groups: {', '.join(groups)}")
        out: dict[str, list[dict]] = {}
        for gname, g in groups.items():
            if group and gname != group:
                continue
            for t, name in g.assets.items():
                # 2 decimals of a percent is basis-point precision, and it keeps the whole
                # universe under the controller's per-reply limit (MAX_TOOL_CHARS).
                feats = {f["name"]: num(f["value"], 2)
                         for f in _feature_items(store, t, FEATURE_SUMMARY)}
                latest = _latest_price(store, t)
                out.setdefault(gname, []).append({
                    "ticker": t, "name": name, "close": latest["close"] if latest else None,
                    "price_input_id": latest["input_id"] if latest else None,
                    "stale": latest["stale"] if latest else True, **feats})
        # A real id, not one built from as_of: live snapshots date features to the last close.
        example = next((f["input_id"] for a in out.values() for row in a
                        for f in store.features_by_subject.get(row["ticker"], [])
                        if f["name"] == "ret_5d"), None)
        hint = "cite a return as FEAT:<ticker>:<name>@<date>"
        return dumps({**store.header(), "groups": out,
                      "feature_ids": f"{hint}, e.g. {example}" if example else hint})

    @server.tool(structured_output=False)
    def get_prices(ticker: str, lookback: int = 20) -> str:
        """Daily closes for one ticker (universe or context ticker such as ^VIX, CL=F,
        DX-Y.NYB), newest last. `lookback` is the number of trading days (max 260)."""
        g = store.prices[store.prices["ticker"] == ticker]
        if g.empty:
            raise ToolError(f"no prices for {ticker!r} in this snapshot")
        lookback = max(1, min(int(lookback), MAX_LOOKBACK))
        # History rows stay minimal (observed_at = the date's 16:00 ET close);
        # full freshness is on `latest`. Only manifest inputs are citable.
        rows = [{"input_id": r["input_id"], "date": r["date"], "close": num(r["close"]),
                 "citable": r["input_id"] in store.by_id}
                for _, r in g.tail(lookback).iterrows()]
        return dumps({**store.header(), "ticker": ticker, "latest": _latest_price(store, ticker), "rows": rows})

    @server.tool(structured_output=False)
    def get_features(ticker: str) -> str:
        """Python-computed features for one ticker: 1/5/20-day % returns, 20-day annualized
        volatility %, % below 252-day high, 60-day z-score of the close."""
        items = _feature_items(store, ticker)
        if not items:
            raise ToolError(f"no features for {ticker!r} in this snapshot")
        return dumps({**store.header(), "ticker": ticker, "features": items})

    @server.tool(structured_output=False)
    def get_market_context() -> str:
        """Latest level and returns for non-portfolio context tickers: equity indices,
        VIX, the dollar index, FX pairs, futures (oil, gold, copper, ags), BTC/ETH spot."""
        tickers = sorted(set(store.prices["ticker"]) - set(universe.universe))
        out = []
        for t in tickers:
            if t.startswith("KALSHI:"):
                continue
            latest = _latest_price(store, t)
            feats = {f["name"]: f["value"] for f in _feature_items(store, t, ("ret_1d", "ret_5d", "ret_20d"))}
            out.append({**latest, **feats})
        return dumps({**store.header(), "context": out})

    @server.tool(structured_output=False)
    def get_movers() -> str:
        """Market-wide top gainers and losers for the snapshot day (live snapshots only)."""
        m = store.movers
        items = []
        for _, r in m.iterrows():
            items.append({"direction": r["direction"], "rank": int(r["rank"]), "ticker": r["ticker"],
                          "name": r.get("name"), "pct_change": num(r["pct_change"], 2),
                          **store.freshness(r["input_id"], r.get("observed_at"), "daily")})
        return dumps({**store.header(), "movers": items,
                      "note": None if items else "no movers in this snapshot (historical snapshots have none)"})

    @server.tool(structured_output=False)
    def get_crypto() -> str:
        """Latest crypto data: BTC/ETH spot (CoinGecko), total stablecoin supply (DefiLlama),
        and spot BTC/ETH ETF daily flows in USD millions (Farside), with 7-observation change."""
        df = store.crypto
        items = []
        if not df.empty:
            df = df.sort_values("date")
            for (metric, entity), g in df.groupby(["metric", "entity"], sort=True):
                last = g.iloc[-1]
                prev = g.iloc[-8] if len(g) >= 8 else None
                items.append({"metric": metric, "entity": entity, "date": last["date"],
                              "value": num(last["value"], 2), "unit": last["unit"],
                              "chg_7": num(last["value"] - prev["value"], 2) if prev is not None else None,
                              **store.freshness(last["input_id"], last.get("observed_at"), "daily")})
        items = items[:40]
        return dumps({**store.header(), "crypto": items})

    @server.tool(structured_output=False)
    def get_prediction_markets() -> str:
        """Kalshi prediction-market prices (0-100 = implied probability %) for curated
        macro events, latest and 5 days earlier."""
        labels = {k: v.get("label", k) for k, v in (load_sources().get("kalshi", {}).get("markets") or {}).items()}
        g_all = store.prices[store.prices["ticker"].str.startswith("KALSHI:")]
        items = []
        for t, g in g_all.groupby("ticker", sort=True):
            last = g.iloc[-1]
            prev = g.iloc[-6] if len(g) >= 6 else None
            market = t.split(":", 1)[1]
            items.append({"market": market, "label": labels.get(market, market), "date": last["date"],
                          "probability": num(last["close"], 1),
                          "probability_5d_ago": num(prev["close"], 1) if prev is not None else None,
                          **store.freshness(last["input_id"], store.price_observed_at(last), "daily")})
        return dumps({**store.header(), "markets": items})

    return server


def main() -> None:
    build_server().run("stdio")


if __name__ == "__main__":
    main()
