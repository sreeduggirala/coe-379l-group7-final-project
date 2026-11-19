import pandas as pd
import pytest

from fable_macro.storage.db import upsert_dataframe
from fable_macro.triggers import (
    _change_above,
    _change_below,
    _level_above,
    _level_below,
    _pct_change_above,
    _pct_change_below,
    _zscore_above,
    _zscore_below,
    evaluate_trigger,
)


def _series(values: list[float]) -> pd.Series:
    dates = pd.date_range("2026-01-01", periods=len(values), freq="D")
    return pd.Series(values, index=dates)


def test_level_above_below():
    s = _series([1.0, 2.0, 3.0])
    assert _level_above(s, {"threshold": 2.5}) is True
    assert _level_above(s, {"threshold": 3.5}) is False
    assert _level_below(s, {"threshold": 3.5}) is True
    assert _level_below(s, {"threshold": 2.5}) is False


def test_change_above_below_respects_lookback():
    s = _series([1.0, 1.0, 5.0])
    trig = {"lookback": 2, "threshold": 3.0}
    assert _change_above(s, trig) is True  # 5.0 - 1.0 = 4.0 > 3.0
    assert _change_below(s, {"lookback": 2, "threshold": -3.0}) is False

    # insufficient history -> None
    short = _series([1.0, 2.0])
    assert _change_above(short, {"lookback": 5, "threshold": 1.0}) is None


def test_pct_change_above_below():
    s = _series([100.0, 100.0, 115.0])
    trig = {"lookback": 2, "threshold_pct": 10}
    assert _pct_change_above(s, trig) is True  # +15%
    assert _pct_change_below(s, {"lookback": 2, "threshold_pct": -10}) is False


def test_pct_change_guards_against_zero_base():
    s = _series([0.0, 0.0, 5.0])
    assert _pct_change_above(s, {"lookback": 2, "threshold_pct": 10}) is None


def test_zscore_above_below():
    # baseline oscillates mildly (nonzero std) with a clear outlier at the end
    baseline = [10, 11, 9, 10, 11, 9, 10, 11, 9, 10, 11, 9, 10, 11, 9, 10, 11, 9, 10, 11]
    s = _series([float(v) for v in baseline] + [50.0])
    trig = {"lookback": 20, "threshold": 2.0}
    assert _zscore_above(s, trig) is True

    flat = _series([10.0] * 21)
    assert _zscore_above(flat, trig) is None  # zero std -> undefined, not a false positive


@pytest.mark.parametrize(
    "values,expected_status",
    [
        ([1.0, 1.0, 1.0, -0.5], "fired"),  # latest below 0
        ([1.0, 1.0, -0.5, 1.0], "cooling"),  # fired two days ago, not today
        ([1.0, 1.0, 1.0, 1.0], "quiet"),  # never below 0
    ],
)
def test_evaluate_trigger_status_transitions(db_conn, values, expected_status):
    dates = pd.date_range("2026-01-01", periods=len(values), freq="D")
    df = pd.DataFrame(
        [
            {
                "series_id": "TEST:T10Y2Y",
                "source": "fred",
                "obs_date": d.strftime("%Y-%m-%d"),
                "value": v,
                "vintage_date": "1970-01-01",
                "metadata": None,
            }
            for d, v in zip(dates, values)
        ]
    )
    upsert_dataframe(db_conn, "series_observations", df)

    trig = {
        "id": "test_trigger",
        "description": "test",
        "category": "rates",
        "source": "series_observations",
        "key": {"series_id": "TEST:T10Y2Y"},
        "condition": "level_below",
        "threshold": 0,
    }
    result = evaluate_trigger(trig, db_conn)
    assert result["status"] == expected_status


def test_evaluate_trigger_no_data_returns_no_data_status(db_conn):
    trig = {
        "id": "missing_series",
        "description": "test",
        "category": "rates",
        "source": "series_observations",
        "key": {"series_id": "FRED:DOES_NOT_EXIST"},
        "condition": "level_below",
        "threshold": 0,
    }
    result = evaluate_trigger(trig, db_conn)
    assert result["status"] == "no_data"
