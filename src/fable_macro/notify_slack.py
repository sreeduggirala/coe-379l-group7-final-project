"""Slack distribution -- replaces Gmail as this pipeline's primary
channel. Posts the full formatted newsletter to a specific channel via
`chat.postMessage`, rendered to Slack's mrkdwn format (see formatting.py).

Uses `requests` directly against Slack's Web API rather than the
`slack_sdk` package -- `chat.postMessage` is a single POST, and this
mirrors notify_telegram.py's style rather than adding a dependency for
one endpoint.

Setup (~2 min):
1. https://api.slack.com/apps -> Create New App -> From scratch
2. OAuth & Permissions -> Bot Token Scopes -> add `chat:write`
3. Install to Workspace -> copy the "Bot User OAuth Token" (xoxb-...)
4. Invite the bot to the target channel: /invite @your-bot-name (the bot
   must be a channel member to post, even to public channels)
5. Set SLACK_BOT_TOKEN and SLACK_CHANNEL_ID in .env
   (SLACK_CHANNEL_ID is the "C..." segment in a channel URL, e.g.
   https://<workspace>.slack.com/archives/C0BH2BBDU2X -> C0BH2BBDU2X)
"""

from __future__ import annotations

import os

import requests

import fable_macro.config  # noqa: F401 -- side effect: loads .env into os.environ
from fable_macro.formatting import chunk_slack_message, markdown_to_slack_mrkdwn
from fable_macro.resilience import with_retries

SLACK_API_BASE = "https://slack.com/api"


def _configured() -> tuple[str, str] | None:
    token = os.environ.get("SLACK_BOT_TOKEN")
    channel = os.environ.get("SLACK_CHANNEL_ID")
    if not token or not channel:
        print("[notify_slack] SLACK_BOT_TOKEN/SLACK_CHANNEL_ID not set -- skipping")
        return None
    return token, channel


def send_message(text: str) -> bool:
    """Send a single message (<=~4000 chars) to the configured Slack
    channel. Returns True on success, False if unconfigured or the send
    failed -- soft dependency, not a required one.

    Slack's API returns HTTP 200 even on an API-level error (the failure
    shows up as `{"ok": false, "error": ...}` in the body), so success
    isn't just an HTTP status check.
    """
    configured = _configured()
    if not configured:
        return False
    token, channel = configured

    try:
        resp = with_retries(
            lambda: requests.post(
                f"{SLACK_API_BASE}/chat.postMessage",
                headers={"Authorization": f"Bearer {token}"},
                json={"channel": channel, "text": text, "mrkdwn": True},
                timeout=15,
            ),
            label="notify_slack",
        )
        resp.raise_for_status()
        body = resp.json()
        if not body.get("ok"):
            print(f"[notify_slack] WARNING: API error: {body.get('error')}")
            return False
        return True
    except requests.RequestException as e:
        print(f"[notify_slack] WARNING: failed to send: {e}")
        return False


def send_markdown(md_text: str) -> bool:
    """Render `md_text` to Slack mrkdwn and send it as one or more
    messages, chunked at Slack's practical length limit. Returns True
    only if every chunk sent successfully.
    """
    if not _configured():
        return False

    mrkdwn = markdown_to_slack_mrkdwn(md_text)
    chunks = chunk_slack_message(mrkdwn)
    return all(send_message(chunk) for chunk in chunks)
