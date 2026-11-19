"""Publish step -- build spec §8 "run loop" step 6.

Writes the finished issue to issues/YYYY-MM-DD.md. A draft that fails
verification is written to issues/drafts/ instead, for human review --
this pipeline does not auto-publish an issue with unresolved findings.

`distribute_issue` sends the same formatted issue to Slack and Telegram,
each rendered to that channel's supported formatting (see formatting.py).
Both are soft dependencies: missing credentials log a warning and are
skipped rather than failing the run.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from fable_macro import notify_slack, notify_telegram
from fable_macro.config import REPO_ROOT

ISSUES_DIR = REPO_ROOT / "issues"
DRAFTS_DIR = ISSUES_DIR / "drafts"


def publish_issue(draft: str, issue_date: str | None = None) -> Path:
    issue_date = issue_date or date.today().isoformat()
    ISSUES_DIR.mkdir(parents=True, exist_ok=True)
    path = ISSUES_DIR / f"{issue_date}.md"
    path.write_text(draft)
    return path


def distribute_issue(draft: str) -> None:
    notify_slack.send_markdown(draft)
    notify_telegram.send_markdown(draft)


def stage_draft_for_review(draft: str, findings: dict, issue_date: str | None = None) -> Path:
    issue_date = issue_date or date.today().isoformat()
    DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    path = DRAFTS_DIR / f"{issue_date}.md"

    unresolved = [f for f in findings.get("findings", []) if f["status"] != "verified"]
    banner = ["<!-- VERIFICATION FAILED -- not published. Unresolved findings: -->"]
    for f in unresolved:
        banner.append(f"<!-- [{f['status']}] {f['claim']} -- {f['note']} -->")
    banner.append("")

    path.write_text("\n".join(banner) + "\n" + draft)
    return path
