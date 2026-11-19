#!/bin/bash
# Daily full pipeline: snapshot ingestion -> draft -> verify -> publish -> distribute.
# Invoked by launchd (see docs/scheduling.md) -- not meant to be run from an
# interactive shell with a different cwd/PATH, hence the absolute uv path
# and explicit cd.
set -e
cd "$(dirname "$0")/.."
/opt/homebrew/bin/uv run scripts/run_snapshot.py
/opt/homebrew/bin/uv run scripts/run_issue.py
