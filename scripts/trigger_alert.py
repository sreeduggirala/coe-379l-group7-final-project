#!/usr/bin/env python3
"""Intraday trigger alert -- build spec §8: a between-issues alert when a
trigger fires (originally scoped as a Slack channel; Telegram now fills
that role -- see notify_telegram.py).

Meant to run more often than the daily issue (e.g. every couple hours
during market hours). Only alerts on a *transition into* fired -- a
trigger that's been fired for three days doesn't re-alert every run.

Usage:
    uv run scripts/trigger_alert.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from fable_macro.notify_telegram import send_message  # noqa: E402
from fable_macro.storage.db import get_connection  # noqa: E402
from fable_macro.triggers import evaluate_all, load_trigger_state, save_trigger_state  # noqa: E402


def main() -> int:
    conn = get_connection()
    previous = load_trigger_state(conn)
    results = evaluate_all(conn)

    newly_fired = [
        r for r in results if r["status"] == "fired" and previous.get(r["id"]) != "fired"
    ]

    for r in newly_fired:
        send_message(
            f"\U0001f6a8 Trigger fired: {r['id']}\n"
            f"{r['description']}\n"
            f"latest: {r['latest_value']} @ {r['latest_date']}"
        )
        print(f"[trigger_alert] fired: {r['id']}")

    save_trigger_state(conn, results)
    print(f"[trigger_alert] {len(newly_fired)} new fire(s) out of {len(results)} triggers checked")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
