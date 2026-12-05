"""Snapshot builder tests: synthetic frames shaped like each ingest module's
output (values are made up, not market data), plus mocked FRED/Federal
Register HTTP. Offline."""

import json
from datetime import date, timedelta
from urllib.parse import parse_qs, urlsplit

import pandas as pd
import pytest
import responses

from aipm import snapshot as S
from aipm.ingest import fred, federal_register
from aipm.models import CheckerSnapshot, SnapshotManifest, load_portfolio_config

AS_OF = date(2026, 11, 20)  # a Friday


def _bdays(end: date, n: int) -> list[str]:
    return [d.date().isoformat() for d in pd.bdate_range(end=pd.Timestamp(end), periods=n)]


def synthetic_frames() -> dict[str, pd.DataFrame]:
    days = _bdays(AS_OF + timedelta(days=3), 80)  # includes 2 days AFTER as_of
    prices = pd.DataFrame(
        [{"ticker": t, "source": "yfinance", "price_date": d, "open": 1.0, "high": 1.0, "low": 1.0,
          "close": base + i, "adj_close": base + i, "volume": 1000}
         for t, base in (("SPY", 500.0), ("TLT", 90.0)) for i, d in enumerate(days)]
    )
    fred_rows = []
    for i, d in enumerate(_bdays(AS_OF + timedelta(days=3), 30)):
        rel = (date.fromisoformat(d) + timedelta(days=1)).isoformat()
        for sid, v in (("DGS10", 4.0 + i / 100), ("DGS2", 3.5), ("DFF", 3.6)):
            fred_rows.append({"series_id": f"FRED:{sid}", "source": "fred", "obs_date": d, "value": v,
                              "vintage_date": rel, "metadata": None})
    for m, cpi_rel, ur_rel in ((8, "2026-09-11", "2026-09-04"), (9, "2026-10-15", "2026-10-02"),
                               (10, "2026-11-13", "2026-11-06"), (11, "2026-12-10", "2026-12-04")):
        fred_rows.append({"series_id": "FRED:CPIAUCSL", "source": "fred", "obs_date": f"2026-{m:02d}-01",
                          "value": 300.0 + m, "vintage_date": cpi_rel, "metadata": None})
        fred_rows.append({"series_id": "FRED:UNRATE", "source": "fred", "obs_date": f"2026-{m:02d}-01",
                          "value": 4.0, "vintage_date": ur_rel, "metadata": None})
    # A monthly series ALFRED could not vintage: must be excluded.
    for m in (8, 9, 10):
        fred_rows.append({"series_id": "FRED:NOVINTAGE", "source": "fred", "obs_date": f"2026-{m:02d}-01",
                          "value": 1.0, "vintage_date": "1970-01-01", "metadata": None})
    rss = pd.DataFrame([
        {"id": "a1", "source": "fed_press_all", "title": "<b>FOMC</b> statement", "link": "https://www.federalreserve.gov/x",
         "published_at": "2026-11-19T19:00:00+00:00", "summary": "<p>Synthetic</p>"},
        {"id": "a2", "source": "wsj_markets", "title": "Synthetic wire", "link": "https://example.com/w",
         "published_at": "2026-11-18T12:00:00+00:00", "summary": None},
        {"id": "a3", "source": "fed_speeches", "title": "Future speech", "link": "https://www.federalreserve.gov/y",
         "published_at": "2026-11-25T15:00:00+00:00", "summary": ""},
        {"id": "a4", "source": "cnbc_top", "title": "No timestamp", "link": "https://example.com/n",
         "published_at": None, "summary": ""},
    ])
    cftc = pd.DataFrame([
        {"report_type": "legacy_futures_only", "market_name": "GOLD - COMMODITY EXCHANGE INC.", "cftc_code": "088691",
         "report_date": d, "field_name": f, "value": v}
        for d in ("2026-11-10", "2026-11-17") for f, v in (("noncomm_positions_long_all", 10.0),
                                                           ("open_interest_all", 50.0), ("pct_of_oi_x", 1.0))
    ])
    bls = pd.DataFrame([{"series_id": "BLS:CUUR0000SA0", "source": "bls", "obs_date": "2026-10-01", "value": 1.0,
                         "vintage_date": "1970-01-01", "metadata": None},
                        {"series_id": "BLS:CUUR0000SA0", "source": "bls", "obs_date": "2026-09-01", "value": 1.0,
                         "vintage_date": "1970-01-01", "metadata": None}])
    cal = pd.DataFrame([
        {"event_id": "e1", "category": "fomc", "event_date": "2026-12-09", "title": "FOMC meeting", "detail": "d",
         "source": "manual"},
        {"event_id": "e0", "category": "fomc", "event_date": "2026-10-28", "title": "FOMC meeting", "detail": "past",
         "source": "manual"},
    ])
    return {"market_prices": prices, "fred": pd.DataFrame(fred_rows), "rss_wires": rss, "cftc": cftc,
            "bls": bls, "calendar": cal, "congress": pd.DataFrame()}


@pytest.fixture(scope="module")
def built():
    return S.build_snapshot(synthetic_frames(), AS_OF, live=False, notes=["synthetic"])


def _ids(manifest):
    return {i.id: i for i in manifest.inputs}


def test_manifest_validates_and_round_trips(built):
    manifest, files, feats = built
    again = SnapshotManifest.model_validate_json(manifest.model_dump_json())
    assert again == manifest
    assert manifest.mode == "as_of" and manifest.snapshot_id == "2026-11-20-asof"
    assert len({i.id for i in manifest.inputs}) == len(manifest.inputs)


def test_as_of_filter_excludes_later_rows(built):
    manifest, files, _ = built
    cutoff = S.as_of_cutoff(AS_OF)
    assert all(i.observed_at <= cutoff for i in manifest.inputs)
    for name, df in files.items():
        assert (df["observed_at"] <= cutoff).all(), name
    assert files["prices.csv"]["date"].max() == "2026-11-20"
    ids = _ids(manifest)
    assert "FRED:CPIAUCSL@2026-11" not in ids  # released 2026-12-10, after as_of
    assert not any("Future speech" in t for t in files["news.jsonl"]["title"])


def test_price_ids_and_close_time(built):
    ids = _ids(built[0])
    spy = ids["PRICE:SPY@2026-11-20"]
    assert spy.key == "PRICE:SPY" and spy.cls == "daily"
    assert spy.observed_at.isoformat() == "2026-11-20T21:00:00+00:00"  # 16:00 EST
    assert "PRICE:SPY@2026-11-10" not in ids  # history: not citable (stale, not latest)


def test_fred_release_dates_and_periods(built):
    ids = _ids(built[0])
    cpi = ids["FRED:CPIAUCSL@2026-10"]
    assert cpi.cls == "monthly" and cpi.period == "2026-10"
    assert cpi.observed_at.isoformat() == "2026-11-13T00:00:00+00:00"  # ALFRED initial release date
    assert ids["FRED:DGS10@2026-11-19"].observed_at.isoformat() == "2026-11-20T00:00:00+00:00"
    assert not any(i.startswith("FRED:NOVINTAGE") for i in ids)
    assert any("NOVINTAGE" in n and "excluded" in n for n in built[0].coverage_notes)
    macro = built[1]["macro.csv"]
    assert set(macro.loc[macro["source"] == "fred", "release_basis"]) == {"alfred_initial_release"}


def test_lag_rule_for_undated_sources(built):
    ids = _ids(built[0])
    cpi_bls = ids["BLS:CUUR0000SA0@2026-10"]
    # month end (Oct 31) + 15 days, 18:00 ET (EST) -> 23:00 UTC
    assert cpi_bls.observed_at.isoformat() == "2026-11-15T23:00:00+00:00"


def test_news_keys_classes_and_cleaning(built):
    manifest, files, _ = built
    news = files["news.jsonl"]
    fed = news[news["feed"] == "fed_press_all"].iloc[0]
    assert fed["key"] == "NEWS:FED" and fed["input_id"].startswith("NEWS:FED:")
    assert fed["title"] == "FOMC statement" and fed["summary"] == "Synthetic"
    assert set(news["key"]) == {"NEWS:FED", "NEWS:wsj_markets"}
    assert all(i.cls == "news" for i in manifest.inputs if i.key.startswith("NEWS:"))
    assert any("without a publication time" in n for n in manifest.coverage_notes)
    assert any(n.startswith("as-of mode:") for n in manifest.coverage_notes)


def test_cftc_wide_and_reference_items(built):
    manifest, files, _ = built
    pos = files["positioning.csv"]
    assert len(pos) == 2  # one row per report/market/date
    assert "pct_of_oi_x" not in pos.columns and "open_interest_all" in pos.columns
    ids = _ids(manifest)
    c = ids["CFTC:legacy_futures_only:088691@2026-11-17"]
    assert c.cls == "weekly"
    assert c.observed_at.isoformat() == "2026-11-20T23:00:00+00:00"  # Friday after Tuesday report
    cal = [i for i in manifest.inputs if i.key == "CAL:fomc"]
    assert len(cal) == 1 and cal[0].cls == "reference"  # past meeting dropped
    assert cal[0].observed_at == S.as_of_cutoff(AS_OF)


def test_required_keys_present_and_checker_selection(built):
    manifest = built[0]
    keys = {i.key for i in manifest.inputs}
    for k in ("PRICE:SPY", "FRED:DGS10", "FRED:DFF", "FRED:CPIAUCSL", "FRED:UNRATE", "NEWS:FED"):
        assert k in keys
    snap = CheckerSnapshot.from_manifest(manifest, load_portfolio_config().required_keys)
    assert {i.id for i in snap.inputs} >= {"PRICE:SPY@2026-11-20", "FRED:CPIAUCSL@2026-10"}


def test_features_are_citable_inputs(built):
    manifest, _, feats = built
    ids = _ids(manifest)
    assert "FEAT:SPY:ret_20d@2026-11-20" in ids
    assert "FEAT:CURVE:10s2s@2026-11-20" in ids
    f = next(x for x in feats if x["input_id"] == "FEAT:SPY:ret_1d@2026-11-20")
    assert f["inputs"] == ["PRICE:SPY@2026-11-19", "PRICE:SPY@2026-11-20"]
    assert ids[f["input_id"]].observed_at == ids["PRICE:SPY@2026-11-20"].observed_at


def test_no_api_keys_in_urls(built):
    for i in built[0].inputs:
        assert "api_key" not in i.source_url and "registrationkey" not in i.source_url
    assert S.scrub_url("https://x.org/a?series_id=DGS10&api_key=SECRET&b=1") == "https://x.org/a?series_id=DGS10&b=1"


def test_write_snapshot_layout(tmp_path, built):
    manifest, files, feats = built
    d = S.write_snapshot(tmp_path, manifest, files, feats)
    assert {p.name for p in d.iterdir()} >= {"manifest.json", "prices.csv", "macro.csv", "news.jsonl",
                                              "positioning.csv", "calendar.jsonl", "features.json"}
    SnapshotManifest.model_validate_json((d / "manifest.json").read_text())
    prices = pd.read_csv(d / "prices.csv")
    assert list(prices.columns) == ["input_id", "source", "ticker", "date", "close", "adj_close", "volume"]
    feats_disk = json.loads((d / "features.json").read_text())
    assert len(feats_disk) == len(feats)
    pos = pd.read_csv(d / "positioning.csv", dtype={"cftc_code": str})
    assert pos["cftc_code"].iloc[0] == "088691"
    first_news = json.loads((d / "news.jsonl").read_text().splitlines()[0])
    assert {"input_id", "key", "feed", "title", "observed_at"} <= set(first_news)


def test_period_collisions_fall_back_to_dates():
    rows = [{"series_id": "TREASURY:AUCTION:4-Week:high_yield", "source": "treasury_fiscal", "obs_date": d,
             "value": 4.0, "vintage_date": "1970-01-01", "metadata": "CUSIP"}
            for d in ("2026-10-06", "2026-10-13", "2026-10-20", "2026-11-03", "2026-11-17")]
    ctx = S.Ctx(as_of=AS_OF, live=False, cutoff=S.as_of_cutoff(AS_OF))
    out = S.norm_macro(pd.DataFrame(rows), ctx, "treasury_fiscal")
    assert out["input_id"].is_unique
    assert "TREASURY:AUCTION:4-Week:high_yield@2026-10-13" in set(out["input_id"])


def test_cli_rejects_future_and_unknown_modules():
    with pytest.raises(SystemExit):
        S.main(["--as-of", (date.today() + timedelta(days=2)).isoformat()])
    with pytest.raises(SystemExit):
        S.main(["--as-of", "2026-11-20", "--only", "not_a_module"])


# --- ingest extensions -------------------------------------------------------


@responses.activate
def test_fred_vintaged_fetch_uses_alfred_initial_release(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "TESTKEY")
    monkeypatch.setattr(fred, "load_sources", lambda: {"fred": {"series": {"CPIAUCSL": "x", "SP500": "y"}}})
    responses.get(
        "https://api.stlouisfed.org/fred/series/observations",
        match=[responses.matchers.query_param_matcher({"series_id": "CPIAUCSL", "output_type": "4"}, strict_match=False)],
        json={"observations": [{"date": "2026-10-01", "value": "301.5", "realtime_start": "2026-11-13",
                                "realtime_end": "2026-11-13"}]},
    )
    responses.get(
        "https://api.stlouisfed.org/fred/series/observations",
        match=[responses.matchers.query_param_matcher({"series_id": "SP500", "output_type": "4"}, strict_match=False)],
        status=400, json={"error_message": "no vintages"},
    )
    responses.get(
        "https://api.stlouisfed.org/fred/series/observations",
        match=[responses.matchers.query_param_matcher({"series_id": "SP500"}, strict_match=False)],
        json={"observations": [{"date": "2026-11-19", "value": "6800.0"}]},
    )
    df = fred.fetch_all_configured(observation_start="2021-11-20", as_of="2026-11-20", vintaged=True)
    cpi = df[df["series_id"] == "FRED:CPIAUCSL"].iloc[0]
    assert cpi["vintage_date"] == "2026-11-13"
    sp = df[df["series_id"] == "FRED:SP500"].iloc[0]
    assert sp["vintage_date"] == "1970-01-01"
    q = parse_qs(urlsplit(responses.calls[0].request.url).query)
    assert q["realtime_end"] == ["2026-11-20"] and q["observation_end"] == ["2026-11-20"]


@responses.activate
def test_federal_register_uses_pipe_or_and_date_cap():
    responses.get("https://www.federalregister.gov/api/v1/documents.json", json={"results": []})
    federal_register.fetch_documents(["treasury-department"], ["sanctions", "export control"],
                                     published_lte="2026-11-20")
    q = parse_qs(urlsplit(responses.calls[0].request.url).query)
    assert q["conditions[term]"] == ['sanctions | "export control"']
    assert q["conditions[publication_date][lte]"] == ["2026-11-20"]


def test_norm_prices_drops_partial_rows_without_a_close():
    """A live snapshot taken before the close gets today's row with volume but no
    close; it must not become the asset's latest (future-dated) price."""
    today = date(2026, 12, 3)
    raw = pd.DataFrame({
        "ticker": ["SPY", "SPY"], "price_date": ["2026-12-02", "2026-12-03"],
        "close": [738.86, float("nan")], "adj_close": [738.86, float("nan")], "volume": [34491100, 35735299],
    })
    out = S.norm_prices(raw, S.Ctx(as_of=today, live=True, cutoff=S.as_of_cutoff(today)), "market_prices")
    assert out["input_id"].tolist() == ["PRICE:SPY@2026-12-02"]
