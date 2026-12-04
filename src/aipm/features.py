"""Numerical features computed in Python, so the model never does arithmetic.

Each feature is itself a citable snapshot input:

    id   FEAT:<subject>:<name>@<date>     e.g. FEAT:SPY:ret_20d@2026-11-20
    key  FEAT:<subject>:<name>
    cls  the freshness class of the newest observation it was computed from
    observed_at  that newest observation's observed_at

and lists the input_ids it was computed from (`inputs`), so a claim such as
"SPY is up 4.1% over 20 days" can cite one id that traces back to the two
closes it compares.

The arithmetic helpers (`change`, `pct_change`, `zscore`) are ports of the
pure evaluators in the original trigger engine
(`git show d1dfae0:src/fable_macro/triggers.py`): same lookback semantics,
returning the value instead of comparing it to a threshold.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

# --------------------------------------------------------------------------
# Ported evaluators (value-returning). `s` is ordered oldest -> newest.
# --------------------------------------------------------------------------


def change(s: pd.Series, lookback: int) -> float | None:
    """Latest minus the value `lookback` observations earlier."""
    if len(s) <= lookback:
        return None
    return float(s.iloc[-1] - s.iloc[-1 - lookback])


def pct_change(s: pd.Series, lookback: int) -> float | None:
    """Percent change over `lookback` observations (None if base is 0)."""
    if len(s) <= lookback:
        return None
    base = s.iloc[-1 - lookback]
    if base == 0:
        return None
    return float((s.iloc[-1] - base) / abs(base) * 100)


def zscore(s: pd.Series, lookback: int) -> float | None:
    """Latest value's z-score against the `lookback` values before it."""
    if len(s) <= lookback:
        return None
    baseline = s.iloc[-1 - lookback : -1]
    std = baseline.std()
    if not std or pd.isna(std):
        return None
    return float((s.iloc[-1] - baseline.mean()) / std)


def realized_vol(s: pd.Series, window: int = 20) -> float | None:
    """Annualized volatility (%) of daily log returns over the last `window` days."""
    if len(s) <= window or (s.iloc[-1 - window :] <= 0).any():
        return None
    r = np.log(s.iloc[-1 - window :]).diff().dropna()
    return float(r.std() * math.sqrt(252) * 100)


def drawdown(s: pd.Series, window: int = 252) -> tuple[float, int] | None:
    """Percent below the max of the last `window` values, and the peak's position."""
    if s.empty:
        return None
    tail = s.iloc[-window:]
    peak_pos = len(s) - len(tail) + int(np.argmax(tail.values))
    peak = s.iloc[peak_pos]
    if peak <= 0:
        return None
    return float((s.iloc[-1] / peak - 1) * 100), peak_pos


# --------------------------------------------------------------------------
# Feature assembly
# --------------------------------------------------------------------------


def _feature(subject: str, name: str, value: float | None, rows: pd.DataFrame, positions: list[int],
             description: str) -> dict | None:
    if value is None or not math.isfinite(value):
        return None
    latest = rows.iloc[-1]
    used = rows.iloc[sorted(set(positions))]
    date = str(latest["date"])
    return {
        "input_id": f"FEAT:{subject}:{name}@{date}",
        "key": f"FEAT:{subject}:{name}",
        "subject": subject,
        "name": name,
        "value": round(value, 4),
        "date": date,
        "cls": latest["cls"],
        "observed_at": latest["observed_at"],
        "source_url": latest.get("source_url", ""),
        "inputs": list(used["input_id"]),
        "description": description,
    }


def price_features(prices: pd.DataFrame) -> list[dict]:
    """Per-ticker features from a prices frame with columns
    [input_id, key, ticker, date, close, cls, observed_at, source_url]."""
    out: list[dict] = []
    for ticker, g in prices.sort_values("date").groupby("ticker", sort=True):
        g = g.dropna(subset=["close"]).reset_index(drop=True)
        if g.empty:
            continue
        c = g["close"].astype(float)
        n = len(g) - 1
        for lb in (1, 5, 20):
            out.append(_feature(ticker, f"ret_{lb}d", pct_change(c, lb), g, [n, n - lb],
                                f"{ticker} % change over {lb} trading day(s)"))
        out.append(_feature(ticker, "vol_20d", realized_vol(c, 20), g, list(range(max(0, n - 20), n + 1)),
                            f"{ticker} annualized 20-day realized volatility, %"))
        dd = drawdown(c, 252)
        if dd is not None:
            out.append(_feature(ticker, "drawdown_252d", dd[0], g, [n, dd[1]],
                                f"{ticker} % below its 252-day high"))
        out.append(_feature(ticker, "zscore_60d", zscore(c, 60), g, list(range(max(0, n - 60), n + 1)),
                            f"{ticker} latest close z-score vs the prior 60 closes"))
    return [f for f in out if f is not None]


# Lookbacks per freshness class: (short, long) in observations.
_MACRO_LOOKBACKS = {"daily": (5, 20), "weekly": (1, 4), "monthly": (1, 12), "quarterly": (1, 4)}


def macro_features(macro: pd.DataFrame) -> list[dict]:
    """Per-series changes from a macro frame with columns
    [input_id, key, series_id, date, value, cls, observed_at, source_url].

    Absolute change for every series (right for rates/spreads), percent
    change as well (right for levels/indices); the model picks per series.
    Irregular series (Treasury auction results) are skipped.
    """
    out: list[dict] = []
    for sid, g in macro.sort_values("date").groupby("series_id", sort=True):
        if sid.startswith("TREASURY:AUCTION"):
            continue
        g = g.dropna(subset=["value"]).reset_index(drop=True)
        if g.empty:
            continue
        cls = g["cls"].iloc[-1]
        lbs = _MACRO_LOOKBACKS.get(cls)
        if lbs is None:
            continue
        v = g["value"].astype(float)
        n = len(g) - 1
        for lb in lbs:
            out.append(_feature(sid, f"chg_{lb}", change(v, lb), g, [n, n - lb],
                                f"{sid} change over {lb} observation(s)"))
            out.append(_feature(sid, f"pct_{lb}", pct_change(v, lb), g, [n, n - lb],
                                f"{sid} % change over {lb} observation(s)"))
        if cls == "daily":
            out.append(_feature(sid, "zscore_60", zscore(v, 60), g, list(range(max(0, n - 60), n + 1)),
                                f"{sid} latest value z-score vs the prior 60 observations"))
    return [f for f in out if f is not None]


# (feature name, long leg, short leg)
CURVE_SPREADS = [
    ("10s2s", "FRED:DGS10", "FRED:DGS2"),
    ("30s10s", "FRED:DGS30", "FRED:DGS10"),
    ("10y_minus_ffr", "FRED:DGS10", "FRED:DFF"),
]


def curve_features(macro: pd.DataFrame) -> list[dict]:
    """Yield-curve slopes in percentage points, on the latest date both legs share."""
    out: list[dict] = []
    for name, long_id, short_id in CURVE_SPREADS:
        a = macro[macro["series_id"] == long_id].set_index("date")
        b = macro[macro["series_id"] == short_id].set_index("date")
        common = sorted(set(a.index) & set(b.index))
        if not common:
            continue
        d = common[-1]
        ra, rb = a.loc[d], b.loc[d]
        newest = ra if ra["observed_at"] >= rb["observed_at"] else rb
        out.append({
            "input_id": f"FEAT:CURVE:{name}@{d}",
            "key": f"FEAT:CURVE:{name}",
            "subject": "CURVE",
            "name": name,
            "value": round(float(ra["value"]) - float(rb["value"]), 4),
            "date": str(d),
            "cls": newest["cls"],
            "observed_at": newest["observed_at"],
            "source_url": newest.get("source_url", ""),
            "inputs": [ra["input_id"], rb["input_id"]],
            "description": f"{long_id} minus {short_id}, percentage points",
        })
    return out


def compute_features(prices: pd.DataFrame, macro: pd.DataFrame) -> list[dict]:
    feats: list[dict] = []
    if not prices.empty:
        feats += price_features(prices)
    if not macro.empty:
        feats += macro_features(macro)
        feats += curve_features(macro)
    return feats
