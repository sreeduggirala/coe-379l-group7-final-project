import pandas as pd

from fable_macro.context import _nearest_before, _series_delta


def test_series_delta_computes_wow_and_mom():
    dates = pd.date_range("2026-01-01", periods=40, freq="D")
    s = pd.Series(range(40), index=dates)

    result = _series_delta(s)
    assert result["latest_value"] == 39
    assert result["wow_change"] == 7  # value 7 days back is 32; 39-32=7
    assert result["mom_change"] == 30  # value 30 days back is 9; 39-9=30


def test_series_delta_empty_series_returns_none():
    assert _series_delta(pd.Series(dtype=float)) is None


def test_nearest_before_returns_none_when_nothing_eligible():
    dates = pd.date_range("2026-02-01", periods=3, freq="D")
    s = pd.Series([1, 2, 3], index=dates)
    assert _nearest_before(s, pd.Timestamp("2026-01-01")) is None
