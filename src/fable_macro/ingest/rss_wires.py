"""RSS wire ingestion: headline metadata only (title/link/timestamp/teaser
summary), never full article text -- see build spec §3b. Free, no key.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from time import mktime

import feedparser
import pandas as pd

from fable_macro.config import load_sources


def _entry_id(source: str, entry) -> str:
    raw = entry.get("id") or entry.get("link") or entry.get("title", "")
    return hashlib.sha1(f"{source}:{raw}".encode()).hexdigest()


def _published_at(entry) -> str | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    return datetime.fromtimestamp(mktime(parsed), tz=timezone.utc).isoformat()


def fetch_feed(source: str, url: str) -> pd.DataFrame:
    parsed = feedparser.parse(url)
    if parsed.bozo and not parsed.entries:
        raise ValueError(f"feed unreachable or unparseable: {parsed.bozo_exception}")

    rows = [
        {
            "id": _entry_id(source, entry),
            "source": source,
            "title": entry.get("title"),
            "link": entry.get("link"),
            "published_at": _published_at(entry),
            "summary": entry.get("summary"),
        }
        for entry in parsed.entries
    ]
    return pd.DataFrame(rows)


def fetch_all_configured() -> pd.DataFrame:
    feeds = load_sources()["rss_wires"]["feeds"]

    frames = []
    for source, url in feeds.items():
        try:
            frames.append(fetch_feed(source, url))
        except Exception as e:
            print(f"[rss_wires] WARNING: failed to fetch {source}: {e}")
    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    # A feed can republish the same entry within one fetch (seen live:
    # WSJ Markets duplicating a story with an identical guid/link) -- same
    # id would violate news_headlines' PK within one upsert batch.
    return df.drop_duplicates(subset="id", keep="first").reset_index(drop=True)
