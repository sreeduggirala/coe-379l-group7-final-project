from types import SimpleNamespace

from fable_macro.ingest import rss_wires


def _fake_parsed(entries):
    return SimpleNamespace(bozo=False, bozo_exception=None, entries=entries)


def test_fetch_all_configured_drops_duplicate_entries_within_one_fetch(monkeypatch):
    # Seen live: a wire (WSJ Markets) republishing the same story with an
    # identical guid/link within one fetch -- would violate news_headlines'
    # PK within a single upsert batch if not deduped.
    duplicate_entry = {
        "id": "guid-123",
        "title": "Same story twice",
        "link": "https://example.com/story",
        "published_parsed": None,
        "summary": "...",
    }
    monkeypatch.setattr(
        rss_wires.feedparser, "parse", lambda url: _fake_parsed([duplicate_entry, dict(duplicate_entry)])
    )
    monkeypatch.setattr(
        rss_wires, "load_sources", lambda: {"rss_wires": {"feeds": {"wsj_markets": "https://example.com/feed"}}}
    )

    df = rss_wires.fetch_all_configured()

    assert len(df) == 1
    assert df["id"].is_unique
