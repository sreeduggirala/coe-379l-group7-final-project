"""Telegram distribution (the role notify_slack.py used to fill; Slack
was dropped since it can already relay channel messages to email, making
a separate integration redundant).

Setup (~2 min):
1. Message @BotFather in Telegram -> /newbot -> follow the prompts to get
   a bot token.
2. Message your new bot once (or add it to a group and send any message).
3. Fetch the chat_id: https://api.telegram.org/bot<TOKEN>/getUpdates ->
   look for "chat":{"id": ...} in the response.
4. Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env.

Two entry points:
- `send_message`: a single plain (or pre-formatted) message, capped at
  Telegram's 4096-char limit -- used for short alerts (trigger_alert.py).
- `send_markdown`: the full formatted newsletter -- converts to
  Telegram-safe HTML (see formatting.py) and splits across as many
  messages as needed.
"""

from __future__ import annotations

import os

import requests

import fable_macro.config  # noqa: F401 -- side effect: loads .env into os.environ
from fable_macro.formatting import chunk_telegram_message, markdown_to_telegram_html
from fable_macro.resilience import with_retries

TELEGRAM_API_BASE = "https://api.telegram.org"


def _configured() -> tuple[str, str] | None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("[notify_telegram] TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID not set -- skipping")
        return None
    return token, chat_id


def send_message(text: str, parse_mode: str | None = None) -> bool:
    """Send a single message (<=4096 chars) to the configured Telegram
    chat. Returns True on success, False if unconfigured or the send
    failed -- soft dependency, not a required one.
    """
    configured = _configured()
    if not configured:
        return False
    token, chat_id = configured

    payload = {"chat_id": chat_id, "text": text}
    if parse_mode:
        payload["parse_mode"] = parse_mode

    try:
        resp = with_retries(
            lambda: requests.post(
                f"{TELEGRAM_API_BASE}/bot{token}/sendMessage",
                json=payload,
                timeout=15,
            ),
            label="notify_telegram",
        )
        resp.raise_for_status()
        return True
    except requests.RequestException as e:
        print(f"[notify_telegram] WARNING: failed to send: {e}")
        return False


def send_markdown(md_text: str) -> bool:
    """Render `md_text` to Telegram-safe HTML and send it as one or more
    messages, respecting Telegram's 4096-char cap. Returns True only if
    every chunk sent successfully.
    """
    if not _configured():
        return False

    html = markdown_to_telegram_html(md_text)
    chunks = chunk_telegram_message(html)
    return all(send_message(chunk, parse_mode="HTML") for chunk in chunks)
