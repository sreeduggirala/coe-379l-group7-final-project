"""Ingestion modules. Each exposes `fetch_all_configured() -> pd.DataFrame`.

`REGISTRY` groups them by the MCP server that will serve their data
(see docs/PLAN.md, PR 7 and PR 8). Modules are imported lazily so a
missing optional dependency in one module can't break the others.
"""

from __future__ import annotations

import importlib
from typing import Callable

import pandas as pd

# module name -> MCP server ("prices" | "news" | "macro")
REGISTRY: dict[str, str] = {
    # prices
    "market_prices": "prices",
    "market_movers": "prices",
    "crypto": "prices",
    "kalshi": "prices",
    "databento_futures": "prices",
    # news
    "rss_wires": "news",
    "federal_register": "news",
    "congress": "news",
    "ofac_sanctions": "news",
    "calendar": "news",
    # macro
    "fred": "macro",
    "bls": "macro",
    "eia": "macro",
    "treasury_fiscal": "macro",
    "cftc": "macro",
    "fed_scrapes": "macro",
    "dealer_positioning": "macro",
    "gpr": "macro",
}


def fetcher(module: str) -> Callable[[], pd.DataFrame]:
    """Return `aipm.ingest.<module>.fetch_all_configured`."""
    if module not in REGISTRY:
        raise KeyError(f"unknown ingest module: {module}")
    return importlib.import_module(f"aipm.ingest.{module}").fetch_all_configured
