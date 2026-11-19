#!/usr/bin/env python3
"""Draft-to-publish run: build spec §8 "run loop" steps 3-6.

Assumes scripts/run_snapshot.py has already been run today (step 1-2).
This script does context assembly -> draft -> verify -> publish.

Usage:
    uv run scripts/run_issue.py [--date 2026-08-05]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from fable_macro.context import assemble_context, render_context_markdown  # noqa: E402
from fable_macro.draft import draft_issue  # noqa: E402
from fable_macro.publish import distribute_issue, publish_issue, stage_draft_for_review  # noqa: E402
from fable_macro.verify import verify_draft  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", help="Issue date (YYYY-MM-DD), default today")
    args = parser.parse_args()

    print("Assembling context...")
    ctx = assemble_context()
    ctx_md = render_context_markdown(ctx)
    print(f"  context bundle: {len(ctx_md)} chars")

    print("Drafting issue...")
    draft = draft_issue(ctx_md)
    print(f"  draft: {len(draft)} chars")

    print("Verifying draft...")
    result = verify_draft(draft, ctx_md)
    findings = result.get("findings", [])
    unresolved = [f for f in findings if f["status"] != "verified"]
    print(f"  {len(findings)} claims checked, {len(unresolved)} unresolved")

    if result.get("overall_pass") and not unresolved:
        path = publish_issue(draft, args.date)
        distribute_issue(draft)
        print(f"=== published: {path} ===")
        return 0

    for f in unresolved:
        print(f"  [{f['status']}] {f['claim']} -- {f['note']}")
    path = stage_draft_for_review(draft, result, args.date)
    print(f"=== NOT published (verification failed) -- staged at {path} ===")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
