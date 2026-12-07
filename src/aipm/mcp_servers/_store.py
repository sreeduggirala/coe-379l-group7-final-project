"""Read-only access to one frozen snapshot directory, shared by the three
MCP servers. Servers never fetch anything: the model sees exactly what the
snapshot (and so the Lean checker) sees.

Every item a tool returns carries:
  input_id     what the model cites as evidence
  observed_at  the source timestamp (UTC ISO)
  age_d        age in days at the snapshot's reference time
  stale        true if older than its freshness class allows (citing it
               would be rejected by the checker)
  citable      false for history rows that are not in the manifest (citing
               them would be rejected as UnknownEvidence)
"""

from __future__ import annotations

import json
import math
import os
from functools import cached_property
from pathlib import Path

import pandas as pd

from aipm.models import ManifestInput, SnapshotManifest, load_portfolio_config
from aipm.snapshot import _et, as_of_cutoff

ENV_VAR = "AIPM_SNAPSHOT"
LOG_LEVEL_VAR = "AIPM_MCP_LOG_LEVEL"  # the controller sets ERROR in --live mode to keep the screen clean


def server_log_level() -> str:
    level = os.environ.get(LOG_LEVEL_VAR, "INFO").upper()
    return level if level in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL") else "INFO"


def snapshot_dir_from_env() -> Path:
    raw = os.environ.get(ENV_VAR)
    if not raw:
        raise RuntimeError(f"{ENV_VAR} is not set: point it at a snapshot directory, e.g. snapshots/2026-11-20")
    d = Path(raw)
    if not (d / "manifest.json").exists():
        raise RuntimeError(f"{ENV_VAR}={raw} has no manifest.json")
    return d


def num(x, nd: int = 4):
    """Round for compact output; NaN -> None; big integers stay integers."""
    if x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return x
    if math.isnan(f):
        return None
    if abs(f) >= 1e5 and f == int(f):
        return int(f)
    return round(f, nd)


def dumps(obj) -> str:
    """Compact JSON: the model's context window is small."""
    return json.dumps(obj, separators=(",", ":"), default=str, ensure_ascii=False)


class Store:
    def __init__(self, snapshot_dir: Path):
        self.dir = Path(snapshot_dir)
        self.manifest = SnapshotManifest.model_validate_json((self.dir / "manifest.json").read_text())
        self.by_id: dict[str, ManifestInput] = {i.id: i for i in self.manifest.inputs}
        cfg = load_portfolio_config()
        self.limits_s = {c: d * 86400 for c, d in cfg.freshness_days.items()}
        self.portfolio = cfg
        if self.manifest.mode == "as_of":
            self.ref_time = as_of_cutoff(pd.Timestamp(self.manifest.as_of).date())
        else:
            self.ref_time = pd.Timestamp(self.manifest.created_at)

    # ---- files ---------------------------------------------------------

    def _csv(self, name: str, **kw) -> pd.DataFrame:
        p = self.dir / name
        return pd.read_csv(p, **kw) if p.exists() else pd.DataFrame()

    def _jsonl(self, name: str) -> list[dict]:
        p = self.dir / name
        if not p.exists():
            return []
        return [json.loads(line) for line in p.read_text().splitlines() if line.strip()]

    @cached_property
    def prices(self) -> pd.DataFrame:
        df = self._csv("prices.csv", dtype={"ticker": str, "date": str})
        return df.sort_values(["ticker", "date"]) if not df.empty else df

    @cached_property
    def macro(self) -> pd.DataFrame:
        df = self._csv("macro.csv", dtype={"series_id": str, "obs_date": str})
        return df.sort_values(["series_id", "obs_date"]) if not df.empty else df

    @cached_property
    def positioning(self) -> pd.DataFrame:
        return self._csv("positioning.csv", dtype={"cftc_code": str, "report_date": str})

    @cached_property
    def crypto(self) -> pd.DataFrame:
        return self._csv("crypto.csv", dtype={"date": str})

    @cached_property
    def movers(self) -> pd.DataFrame:
        return self._csv("movers.csv")

    @cached_property
    def news(self) -> list[dict]:
        return sorted(self._jsonl("news.jsonl"), key=lambda r: r["observed_at"], reverse=True)

    @cached_property
    def calendar(self) -> list[dict]:
        return sorted(self._jsonl("calendar.jsonl"), key=lambda r: r["event_date"])

    @cached_property
    def sanctions(self) -> list[dict]:
        return self._jsonl("sanctions.jsonl")

    @cached_property
    def features(self) -> list[dict]:
        p = self.dir / "features.json"
        return json.loads(p.read_text()) if p.exists() else []

    @cached_property
    def features_by_subject(self) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for f in self.features:
            out.setdefault(f["subject"], []).append(f)
        return out

    # ---- freshness -----------------------------------------------------

    def freshness(self, input_id: str, observed_at=None, cls: str | None = None) -> dict:
        m = self.by_id.get(input_id)
        if m is not None:
            observed_at, cls = m.observed_at, m.cls
        if observed_at is None:
            return {"input_id": input_id, "citable": False}
        ts = pd.Timestamp(observed_at)
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        age_s = (self.ref_time - ts).total_seconds()
        limit = self.limits_s.get(cls or "", None)
        return {
            "input_id": input_id,
            "observed_at": ts.tz_convert("UTC").isoformat(),
            "age_d": round(age_s / 86400, 1),
            "stale": None if limit is None else bool(age_s > limit or age_s < 0),
            "citable": m is not None,
        }

    def price_observed_at(self, row) -> pd.Timestamp:
        return _et(row["date"], 17 if row.get("source") == "databento_futures" else 16)

    def header(self) -> dict:
        return {"snapshot_id": self.manifest.snapshot_id, "as_of": self.manifest.as_of,
                "reference_time": self.ref_time.isoformat()}
