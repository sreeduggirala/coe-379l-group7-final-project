#!/bin/bash
# Intraday sweep: refresh the fast-moving series (prices, crypto flows) and
# re-check triggers, alerting Telegram only on a new fire. Invoked by launchd
# (see docs/scheduling.md) during market hours -- not the full daily pipeline.
set -e
cd "$(dirname "$0")/.."
/opt/homebrew/bin/uv run scripts/run_snapshot.py --only market_prices,crypto
/opt/homebrew/bin/uv run scripts/trigger_alert.py
