"""Feature math on synthetic series (not market data)."""

import math

import pandas as pd
import pytest

from aipm import features as F


def test_ported_evaluators_match_trigger_semantics():
    s = pd.Series([100.0, 102.0, 101.0, 105.0])
    assert F.change(s, 1) == 4.0
    assert F.change(s, 3) == 5.0
    assert F.change(s, 4) is None  # needs lookback+1 points
    assert F.pct_change(s, 3) == pytest.approx(5.0)
    assert F.pct_change(pd.Series([0.0, 1.0]), 1) is None  # zero base
    # z-score of the last value against the previous `lookback` values
    z = F.zscore(pd.Series([1.0, 2.0, 3.0, 10.0]), 3)
    assert z == pytest.approx((10 - 2) / 1.0)
    assert F.zscore(pd.Series([5.0, 5.0, 5.0]), 2) is None  # zero std


def test_realized_vol_constant_growth_is_zero_and_alternating_is_positive():
    flat = pd.Series([100 * 1.01**i for i in range(30)])
    assert F.realized_vol(flat, 20) == pytest.approx(0.0, abs=1e-9)
    zig = pd.Series([100.0, 101.0] * 15)
    v = F.realized_vol(zig, 20)
    assert v > 0
    r = math.log(101 / 100)  # 20 returns alternating +r/-r: sample std = r * sqrt(20/19)
    assert v == pytest.approx(r * math.sqrt(20 / 19) * math.sqrt(252) * 100)


def test_drawdown_from_window_peak():
    s = pd.Series([100.0, 120.0, 90.0, 108.0])
    dd, pos = F.drawdown(s, 252)
    assert pos == 1
    assert dd == pytest.approx(-10.0)


def _prices(n=70):
    rows = []
    for i in range(n):
        d = (pd.Timestamp("2026-08-01") + pd.offsets.BDay(i)).date().isoformat()
        rows.append({"input_id": f"PRICE:TEST@{d}", "key": "PRICE:TEST", "ticker": "TEST", "date": d,
                     "close": 100.0 + i, "cls": "daily",
                     "observed_at": pd.Timestamp(d + "T21:00:00Z"), "source_url": "synthetic"})
    return pd.DataFrame(rows)


def test_price_features_reference_their_inputs():
    feats = {f["name"]: f for f in F.price_features(_prices())}
    assert set(feats) == {"ret_1d", "ret_5d", "ret_20d", "vol_20d", "drawdown_252d", "zscore_60d"}
    r5 = feats["ret_5d"]
    last, base = 169.0, 164.0
    assert r5["value"] == pytest.approx(round((last - base) / base * 100, 4))
    assert r5["input_id"].startswith("FEAT:TEST:ret_5d@")
    assert len(r5["inputs"]) == 2 and r5["inputs"][-1] == r5["input_id"].replace("FEAT:TEST:ret_5d", "PRICE:TEST")
    assert feats["drawdown_252d"]["value"] == 0.0  # monotone rising: at the high
    assert feats["ret_1d"]["observed_at"] == _prices()["observed_at"].iloc[-1]


def test_macro_and_curve_features():
    rows = []
    for i, d in enumerate(pd.bdate_range("2026-07-01", periods=30)):
        ds = d.date().isoformat()
        for sid, v in (("FRED:DGS10", 4.0 + i * 0.01), ("FRED:DGS2", 3.5), ("FRED:DFF", 3.75)):
            rows.append({"input_id": f"{sid}@{ds}", "key": sid, "series_id": sid, "date": ds, "value": v,
                         "cls": "daily", "observed_at": pd.Timestamp(ds, tz="UTC"), "source_url": "synthetic"})
    for m in range(1, 14):
        p = f"2025-{m:02d}" if m <= 12 else "2026-01"
        rows.append({"input_id": f"FRED:CPIAUCSL@{p}", "key": "FRED:CPIAUCSL", "series_id": "FRED:CPIAUCSL",
                     "date": p, "value": 300.0 + m, "cls": "monthly",
                     "observed_at": pd.Timestamp(p + "-15", tz="UTC"), "source_url": "synthetic"})
    macro = pd.DataFrame(rows)
    feats = {f["input_id"].split("@")[0]: f for f in F.macro_features(macro) + F.curve_features(macro)}
    assert feats["FEAT:FRED:CPIAUCSL:pct_12"]["value"] == pytest.approx(round(12 / 301 * 100, 4))
    assert feats["FEAT:FRED:CPIAUCSL:chg_1"]["value"] == pytest.approx(1.0)
    assert feats["FEAT:FRED:CPIAUCSL:chg_1"]["cls"] == "monthly"
    s = feats["FEAT:CURVE:10s2s"]
    assert s["value"] == pytest.approx(4.29 - 3.5)
    assert len(s["inputs"]) == 2
    assert "FEAT:FRED:DGS10:zscore_60" not in feats  # only 30 points
