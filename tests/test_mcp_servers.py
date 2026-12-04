"""Call every tool of the three MCP servers through the SDK's in-memory
client, against the synthetic snapshot in tests/fixtures/snapshot_small
(regenerate with tests/fixtures/build_snapshot_small.py)."""

import json
from pathlib import Path

import anyio
import pytest
from mcp.client.client import Client

from aipm.mcp_servers import SERVERS, macro, news, prices
from aipm.mcp_servers._store import ENV_VAR, snapshot_dir_from_env
from aipm.models import SnapshotManifest

SNAP = Path(__file__).parent / "fixtures" / "snapshot_small" / "2026-11-20"
MANIFEST_IDS = {i.id for i in SnapshotManifest.model_validate_json((SNAP / "manifest.json").read_text()).inputs}

EXPECTED_TOOLS = {
    "prices": {"list_assets", "get_prices", "get_features", "get_market_context", "get_movers", "get_crypto",
               "get_prediction_markets"},
    "news": {"get_headlines", "get_fed_communications", "get_regulatory", "get_calendar"},
    "macro": {"list_series", "get_series", "get_macro_dashboard", "get_positioning", "get_liquidity"},
}
BUILDERS = {"prices": prices.build_server, "news": news.build_server, "macro": macro.build_server}


def call(name: str, tool: str, args: dict | None = None):
    """Returns (is_error, payload): payload is parsed JSON, or the error text."""

    async def go():
        async with Client(BUILDERS[name](SNAP)) as c:
            r = await c.call_tool(tool, args or {})
            text = r.content[0].text
            return r.is_error, (text if r.is_error else json.loads(text))

    return anyio.run(go)


def list_tools(name: str) -> dict:
    async def go():
        async with Client(BUILDERS[name](SNAP)) as c:
            return {t.name: t for t in (await c.list_tools()).tools}

    return anyio.run(go)


def _walk_items(obj):
    """Every dict that carries an input_id."""
    if isinstance(obj, dict):
        if "input_id" in obj:
            yield obj
        for v in obj.values():
            yield from _walk_items(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_items(v)


def _ok(name, tool, args=None):
    err, payload = call(name, tool, args)
    assert not err, payload
    assert payload["snapshot_id"] == "2026-11-20-asof"
    items = list(_walk_items(payload))
    for it in items:
        assert it["citable"] == (it["input_id"] in MANIFEST_IDS), it
        if not (tool == "get_prices" and "close" in it and "age_d" not in it):  # minimal history rows
            assert "observed_at" in it and "age_d" in it and "stale" in it, it
    return payload, items


@pytest.mark.parametrize("name", sorted(EXPECTED_TOOLS))
def test_tool_lists(name):
    tools = list_tools(name)
    assert set(tools) == EXPECTED_TOOLS[name]
    assert all(t.description for t in tools.values())
    assert set(SERVERS) == set(EXPECTED_TOOLS)


# --- prices ------------------------------------------------------------------


def test_list_assets_covers_universe_and_filters_by_group():
    payload, _ = _ok("prices", "list_assets")
    assets = [a for g in payload["groups"].values() for a in g]
    assert len(assets) == 63
    tickers = {a["ticker"] for a in assets}
    assert {"SPY", "IBIT", "XLE"} <= tickers  # XLE is in the universe but not in this snapshot
    spy = next(a for a in assets if a["ticker"] == "SPY")
    assert spy["price_input_id"] == "PRICE:SPY@2026-11-20" and spy["stale"] is False and "ret_20d" in spy
    xle = next(a for a in assets if a["ticker"] == "XLE")
    assert xle["close"] is None and xle["stale"] is True
    crypto, _ = _ok("prices", "list_assets", {"group": "crypto"})
    assert list(crypto["groups"]) == ["crypto"]
    assert {a["ticker"] for a in crypto["groups"]["crypto"]} == {"IBIT", "ETHA"}
    err, msg = call("prices", "list_assets", {"group": "nope"})
    assert err and "unknown group" in msg


def test_list_assets_fits_one_reply_with_concrete_feature_ids():
    """The model should see the whole universe in one call. If the reply passes the
    controller's truncation limit, the model falls back to one call per group and
    spends its tool rounds before it reads any data. Checked on the newest
    committed snapshot, which has every universe asset priced."""
    from aipm.controller import MAX_TOOL_CHARS

    snaps = sorted((Path(__file__).parents[1] / "snapshots").glob("*/manifest.json"))
    if not snaps:
        pytest.skip("no committed snapshots")
    snap = snaps[-1].parent

    async def go():
        async with Client(prices.build_server(snap)) as c:
            return (await c.call_tool("list_assets", {})).content[0].text

    text = anyio.run(go)
    assert len(text) < MAX_TOOL_CHARS, len(text)
    payload = json.loads(text)
    example = payload["feature_ids"].rsplit("e.g. ", 1)[1]
    ids = {i.id for i in SnapshotManifest.model_validate_json(snaps[-1].read_text()).inputs}
    assert example in ids, example


def test_get_prices_history_is_not_citable_but_latest_is():
    payload, items = _ok("prices", "get_prices", {"ticker": "SPY", "lookback": 10})
    assert len(payload["rows"]) == 10
    assert payload["rows"][-1]["input_id"] == "PRICE:SPY@2026-11-20"
    assert payload["latest"]["citable"] and payload["latest"]["age_d"] < 1
    assert not payload["rows"][0]["citable"]
    err, msg = call("prices", "get_prices", {"ticker": "NOPE"})
    assert err and "no prices" in msg
    big, _ = _ok("prices", "get_prices", {"ticker": "SPY", "lookback": 10_000})
    assert len(big["rows"]) == 90  # capped at what exists (<= 260)


def test_get_features_market_context_movers_crypto_kalshi():
    feats, items = _ok("prices", "get_features", {"ticker": "SPY"})
    assert {f["name"] for f in feats["features"]} >= {"ret_1d", "ret_20d", "vol_20d", "zscore_60d"}
    assert all(i["citable"] for i in items)
    ctx, _ = _ok("prices", "get_market_context")
    assert {c["ticker"] for c in ctx["context"]} == {"^VIX", "CL=F"}
    movers, items = _ok("prices", "get_movers")
    assert len(movers["movers"]) == 4 and all(i["citable"] for i in items)
    crypto, _ = _ok("prices", "get_crypto")
    assert {(c["metric"], c["entity"]) for c in crypto["crypto"]} == {
        ("price", "bitcoin"), ("etf_flow", "BTC:IBIT"), ("stablecoin_supply", "total")}
    assert all(c["chg_7"] is not None for c in crypto["crypto"])
    k, _ = _ok("prices", "get_prediction_markets")
    m = k["markets"][0]
    assert m["market"] == "KXFEDDECISION-26DEC-C25" and m["probability"] == 49.0
    assert m["label"].startswith("Fed Dec 2026")


# --- news --------------------------------------------------------------------


def test_headlines_fed_regulatory_calendar():
    h, items = _ok("news", "get_headlines", {"limit": 3})
    assert len(h["headlines"]) == 3
    assert h["headlines"][0]["title"] == "Synthetic wire headline"  # newest first
    only, _ = _ok("news", "get_headlines", {"sources": ["fed_speeches"]})
    assert [x["feed"] for x in only["headlines"]] == ["fed_speeches"]
    assert only["headlines"][0]["summary"].endswith("…") and len(only["headlines"][0]["summary"]) == 200
    since, _ = _ok("news", "get_headlines", {"since": "2026-11-18"})
    assert all(x["observed_at"][:10] >= "2026-11-18" for x in since["headlines"])
    err, msg = call("news", "get_headlines", {"sources": ["nope"]})
    assert err and "unknown feed" in msg
    err, msg = call("news", "get_headlines", {"since": "Nov 18"})
    assert err and "YYYY-MM-DD" in msg

    fed, items = _ok("news", "get_fed_communications")
    assert len(fed["fed"]) == 5 and all(i["input_id"].startswith("NEWS:FED:") for i in items)
    old = [i for i in items if i["age_d"] > 7]
    assert old and all(i["stale"] for i in old)  # the 2026-11-10 release is past the 7-day limit

    reg, _ = _ok("news", "get_regulatory")
    assert reg["documents"][0]["title"].startswith("[Treasury]")
    assert reg["sanctions"][0]["entity_name"] == "SYNTHETIC ENTITY"
    cal, _ = _ok("news", "get_calendar", {"days_ahead": 30})
    assert [e["category"] for e in cal["events"]] == ["fomc", "macro_release"]
    short, _ = _ok("news", "get_calendar", {"days_ahead": 5})
    assert short["events"] == []


# --- macro -------------------------------------------------------------------


def test_series_listing_and_history():
    ls, _ = _ok("macro", "list_series")
    ids = {s["series_id"] for s in ls["series"]}
    assert {"FRED:DGS10", "FRED:CPIAUCSL", "BLS:CES0000000001", "GPR:INDEX", "OFR:REPO-DVP_AR_OO-P"} <= ids
    assert not any(i.startswith("TREASURY:AUCTION") for i in ids)
    fred_only, _ = _ok("macro", "list_series", {"prefix": "FRED:"})
    assert all(s["series_id"].startswith("FRED:") for s in fred_only["series"])
    cpi, items = _ok("macro", "get_series", {"series_id": "FRED:CPIAUCSL", "lookback": 3})
    assert [r["period"] for r in cpi["rows"]] == ["2026-08", "2026-09", "2026-10"]
    assert cpi["release_basis"] == "alfred_initial_release"
    assert any(f["name"] == "pct_12" for f in cpi["features"])
    err, msg = call("macro", "get_series", {"series_id": "FRED:NOPE"})
    assert err and "list_series" in msg


def test_dashboard_positioning_liquidity():
    dash, items = _ok("macro", "get_macro_dashboard")
    got = {r["series_id"] for r in dash["dashboard"]}
    assert {"FRED:DFF", "FRED:DGS10", "FRED:CPIAUCSL", "FRED:UNRATE", "GPR:INDEX"} <= got
    assert {c["name"] for c in dash["curve"]} == {"10s2s", "30s10s", "10y_minus_ffr"}
    cpi = next(r for r in dash["dashboard"] if r["series_id"] == "FRED:CPIAUCSL")
    assert cpi["change"]["name"] == "pct_12" and cpi["change"]["citable"]

    pos, items = _ok("macro", "get_positioning")
    assert len(pos["positioning"]) == 2
    gold, _ = _ok("macro", "get_positioning", {"market": "gold"})
    g = gold["positioning"][0]
    assert g["net"]["noncomm"] == {"net": 220.0, "wow": 10.0}
    assert g["input_id"] == "CFTC:legacy_futures_only:088691@2026-11-17" and g["citable"]
    spx, _ = _ok("macro", "get_positioning", {"market": "S&P 500"})
    assert spx["positioning"][0]["net"]["lev_money"] == {"net": -32.0, "wow": -1.0}
    err, msg = call("macro", "get_positioning", {"market": "UNOBTANIUM"})
    assert err and "no market" in msg

    liq, _ = _ok("macro", "get_liquidity")
    sids = {s["series_id"] for s in liq["series"]}
    assert {"FRED:RRPONTSYD", "FRED:SOFR", "NYFED:ACM:term_premium:10Y", "OFR:REPO-DVP_AR_OO-P",
            "TREASURY:DEBT_OUTSTANDING"} <= sids
    assert liq["recent_auctions"][0]["auction_date"] == "2026-11-12"


def test_env_var_is_required(monkeypatch, tmp_path):
    monkeypatch.delenv(ENV_VAR, raising=False)
    with pytest.raises(RuntimeError, match=ENV_VAR):
        snapshot_dir_from_env()
    monkeypatch.setenv(ENV_VAR, str(tmp_path))
    with pytest.raises(RuntimeError, match="manifest.json"):
        snapshot_dir_from_env()
    monkeypatch.setenv(ENV_VAR, str(SNAP))
    assert snapshot_dir_from_env() == SNAP


def test_outputs_are_compact():
    """The model's context is ~16k tokens: replies must stay small."""
    for name, tools in EXPECTED_TOOLS.items():
        for tool in tools:
            args = {"ticker": "SPY"} if tool in ("get_prices", "get_features") else (
                {"series_id": "FRED:DGS10"} if tool == "get_series" else {})

            async def go():
                async with Client(BUILDERS[name](SNAP)) as c:
                    return (await c.call_tool(tool, args)).content[0].text

            text = anyio.run(go)
            assert "\n" not in text and len(text) < 12_000, (name, tool, len(text))
