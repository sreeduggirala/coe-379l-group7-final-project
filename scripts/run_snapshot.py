#!/usr/bin/env python3
"""Daily snapshot job: pull every configured Tier-1 free source and write
it to the Supabase (Postgres) store. See build spec §8 "run loop", step 1.

Usage:
    uv run scripts/run_snapshot.py [--only fred,cftc] [--skip eia]
"""

from __future__ import annotations

import argparse
import sys
import time
import traceback
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from fable_macro.storage.db import get_connection, log_run, upsert_dataframe  # noqa: E402
from fable_macro.ingest import (  # noqa: E402
    bls,
    calendar,
    cftc,
    congress,
    crypto,
    databento_futures,
    dealer_positioning,
    eia,
    federal_register,
    fed_scrapes,
    fred,
    gpr,
    kalshi,
    market_movers,
    market_prices,
    ofac_sanctions,
    rss_wires,
    treasury_fiscal,
)

# (module name, fetch callable, target table)
_MODULES = [
    ("fred", fred.fetch_all_configured, "series_observations"),
    ("treasury_fiscal", treasury_fiscal.fetch_all_configured, "series_observations"),
    ("bls", bls.fetch_all_configured, "series_observations"),
    ("eia", eia.fetch_all_configured, "series_observations"),
    ("fed_scrapes", fed_scrapes.fetch_all_configured, "series_observations"),
    ("dealer_positioning", dealer_positioning.fetch_all_configured, "series_observations"),
    ("gpr", gpr.fetch_all_configured, "series_observations"),
    ("cftc", cftc.fetch_all_configured, "cot_positioning"),
    ("market_prices", market_prices.fetch_all_configured, "market_prices"),
    ("databento_futures", databento_futures.fetch_all_configured, "market_prices"),
    ("kalshi", kalshi.fetch_all_configured, "market_prices"),
    ("market_movers", market_movers.fetch_all_configured, "market_movers"),
    ("crypto", crypto.fetch_all_configured, "crypto_flows"),
    ("rss_wires", rss_wires.fetch_all_configured, "news_headlines"),
    ("federal_register", federal_register.fetch_all_configured, "news_headlines"),
    ("congress", congress.fetch_all_configured, "news_headlines"),
    ("calendar", calendar.fetch_all_configured, "calendar_events"),
    ("ofac_sanctions", ofac_sanctions.fetch_all_configured, "sanctions_actions"),
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", help="Comma-separated module names to run")
    parser.add_argument("--skip", help="Comma-separated module names to skip")
    args = parser.parse_args()

    only = set(args.only.split(",")) if args.only else None
    skip = set(args.skip.split(",")) if args.skip else set()

    conn = get_connection()
    run_id = str(uuid.uuid4())[:8]

    print(f"=== fable-macro snapshot run {run_id} ===")
    results = []
    for name, fetch_fn, table in _MODULES:
        if only is not None and name not in only:
            continue
        if name in skip:
            continue

        t0 = time.time()
        try:
            df = fetch_fn()
            rows = upsert_dataframe(conn, table, df)
            elapsed = time.time() - t0
            log_run(conn, name, "ok", rows_written=rows, run_id=run_id)
            print(f"  [{name:16s}] ok      {rows:6d} rows -> {table} ({elapsed:.1f}s)")
            results.append((name, "ok", rows))
        except Exception as e:
            elapsed = time.time() - t0
            log_run(conn, name, "error", error=str(e), run_id=run_id)
            print(f"  [{name:16s}] FAILED  {e} ({elapsed:.1f}s)")
            traceback.print_exc()
            results.append((name, "error", 0))

    failed = [r for r in results if r[1] == "error"]
    print(f"=== done: {len(results) - len(failed)}/{len(results)} modules ok ===")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
