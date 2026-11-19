"""Trigger sweep -- build spec §8 "run loop" step 2.

Each trigger in config/triggers.yaml names one series and one condition.
A trigger's *status* is computed by re-evaluating its condition as of
today, and as of each of the prior two observations (using only the data
that would have been available at that point -- no look-ahead), so a
condition that fired yesterday but not today shows up as "cooling"
rather than silently disappearing.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import yaml

from fable_macro.storage.db import get_connection, select_all, upsert_dataframe

TRIGGERS_YAML = Path(__file__).parents[2] / "config" / "triggers.yaml"

_ALLOWED_PRICE_FIELDS = {"open", "high", "low", "close", "adj_close", "volume"}


def load_triggers() -> list[dict]:
    return yaml.safe_load(TRIGGERS_YAML.read_text())["triggers"]


def _load_series(trig: dict, conn) -> pd.Series:
    source = trig["source"]
    key = trig["key"]

    if source == "series_observations":
        df = select_all(
            conn, "series_observations", "obs_date,value",
            build=lambda q: q.eq("series_id", key["series_id"]),
        )
        date_col, value_col = "obs_date", "value"
    elif source == "market_prices":
        field = key["field"]
        if field not in _ALLOWED_PRICE_FIELDS:
            raise ValueError(f"Unknown price field {field!r}")
        df = select_all(
            conn, "market_prices", f"price_date,{field}",
            build=lambda q: q.eq("ticker", key["ticker"]),
        )
        date_col, value_col = "price_date", field
    elif source == "crypto_flows":
        df = select_all(
            conn, "crypto_flows", "obs_date,value",
            build=lambda q: q.eq("metric", key["metric"]).eq("entity", key["entity"]),
        )
        date_col, value_col = "obs_date", "value"
    elif source == "cot_positioning":
        df = select_all(
            conn, "cot_positioning", "report_date,value",
            build=lambda q: (
                q.eq("report_type", key["report_type"])
                .eq("market_name", key["market_name"])
                .eq("field_name", key["field_name"])
            ),
        )
        date_col, value_col = "report_date", "value"
    else:
        raise ValueError(f"Unknown trigger source {source!r}")

    if df.empty:
        return pd.Series(dtype=float)
    series = pd.Series(df[value_col].values, index=pd.to_datetime(df[date_col]))
    return series.sort_index()  # select_all doesn't guarantee page-to-page order


def _level_above(sub: pd.Series, trig: dict):
    return bool(sub.iloc[-1] > trig["threshold"])


def _level_below(sub: pd.Series, trig: dict):
    return bool(sub.iloc[-1] < trig["threshold"])


def _change_above(sub: pd.Series, trig: dict):
    lb = trig["lookback"]
    if len(sub) <= lb:
        return None
    return bool((sub.iloc[-1] - sub.iloc[-1 - lb]) > trig["threshold"])


def _change_below(sub: pd.Series, trig: dict):
    lb = trig["lookback"]
    if len(sub) <= lb:
        return None
    return bool((sub.iloc[-1] - sub.iloc[-1 - lb]) < trig["threshold"])


def _pct_change_above(sub: pd.Series, trig: dict):
    lb = trig["lookback"]
    if len(sub) <= lb:
        return None
    base = sub.iloc[-1 - lb]
    if base == 0:
        return None
    pct = (sub.iloc[-1] - base) / abs(base) * 100
    return bool(pct > trig["threshold_pct"])


def _pct_change_below(sub: pd.Series, trig: dict):
    lb = trig["lookback"]
    if len(sub) <= lb:
        return None
    base = sub.iloc[-1 - lb]
    if base == 0:
        return None
    pct = (sub.iloc[-1] - base) / abs(base) * 100
    return bool(pct < trig["threshold_pct"])


def _zscore_above(sub: pd.Series, trig: dict):
    lb = trig["lookback"]
    if len(sub) <= lb:
        return None
    baseline = sub.iloc[-1 - lb : -1]
    std = baseline.std()
    if not std or pd.isna(std):
        return None
    z = (sub.iloc[-1] - baseline.mean()) / std
    return bool(z > trig["threshold"])


def _zscore_below(sub: pd.Series, trig: dict):
    lb = trig["lookback"]
    if len(sub) <= lb:
        return None
    baseline = sub.iloc[-1 - lb : -1]
    std = baseline.std()
    if not std or pd.isna(std):
        return None
    z = (sub.iloc[-1] - baseline.mean()) / std
    return bool(z < trig["threshold"])


_CONDITIONS = {
    "level_above": _level_above,
    "level_below": _level_below,
    "change_above": _change_above,
    "change_below": _change_below,
    "pct_change_above": _pct_change_above,
    "pct_change_below": _pct_change_below,
    "zscore_above": _zscore_above,
    "zscore_below": _zscore_below,
}


def evaluate_trigger(trig: dict, conn) -> dict:
    fn = _CONDITIONS[trig["condition"]]
    series = _load_series(trig, conn)

    result = {
        "id": trig["id"],
        "description": trig["description"],
        "category": trig.get("category"),
        "status": "no_data",
        "latest_value": None,
        "latest_date": None,
    }
    if series.empty:
        return result

    result["latest_value"] = float(series.iloc[-1])
    result["latest_date"] = series.index[-1].strftime("%Y-%m-%d")

    # Re-evaluate as of today, and as of each of the prior two
    # observations, using only data available at that point.
    outcomes = []
    for offset in range(3):
        n = len(series) - offset
        if n < 1:
            outcomes.append(None)
            continue
        outcomes.append(fn(series.iloc[:n], trig))

    latest, prev1, prev2 = outcomes
    if latest is None:
        result["status"] = "insufficient_data"
    elif latest:
        result["status"] = "fired"
    elif prev1 or prev2:
        result["status"] = "cooling"
    else:
        result["status"] = "quiet"
    return result


def evaluate_all(conn=None) -> list[dict]:
    conn = conn or get_connection()
    return [evaluate_trigger(trig, conn) for trig in load_triggers()]


def load_trigger_state(conn) -> dict[str, str]:
    """Map of trigger_id -> last-seen status, for detecting transitions
    (e.g. quiet -> fired) between sweep runs.
    """
    df = select_all(conn, "trigger_state", "trigger_id,last_status")
    if df.empty:
        return {}
    return dict(zip(df["trigger_id"], df["last_status"]))


def save_trigger_state(conn, results: list[dict]) -> None:
    rows = [
        {
            "trigger_id": r["id"],
            "last_status": r["status"],
            "last_value": r["latest_value"],
            "last_date": r["latest_date"],
        }
        for r in results
    ]
    upsert_dataframe(conn, "trigger_state", pd.DataFrame(rows))


if __name__ == "__main__":
    results = evaluate_all()
    for r in sorted(results, key=lambda r: r["status"] != "fired"):
        marker = {"fired": "\033[1m[FIRED]\033[0m", "cooling": "[cooling]", "quiet": "[quiet]"}.get(
            r["status"], f"[{r['status']}]"
        )
        print(f"{marker:20s} {r['id']:36s} {r['latest_value']} @ {r['latest_date']}")
