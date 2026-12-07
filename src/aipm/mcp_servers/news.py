"""News MCP server: wire headlines, Federal Reserve communications,
regulatory actions (Federal Register, Congress, OFAC), and the catalyst
calendar. Reads only the snapshot in $AIPM_SNAPSHOT.

    AIPM_SNAPSHOT=snapshots/2026-11-20 uv run python -m aipm.mcp_servers.news

Headlines are leads, not facts: they carry titles and short teasers only.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from aipm.mcp_servers._store import Store, dumps, server_log_level, snapshot_dir_from_env

MAX_ITEMS = 30
SUMMARY_CHARS = 200


def _since(since: str | None) -> str | None:
    if since is None:
        return None
    try:
        return date.fromisoformat(since).isoformat()
    except ValueError as e:
        raise ToolError(f"since must be YYYY-MM-DD, got {since!r}") from e


def _news_item(store: Store, r: dict) -> dict:
    summary = r.get("summary") or ""
    if len(summary) > SUMMARY_CHARS:
        summary = summary[: SUMMARY_CHARS - 1] + "…"
    return {"feed": r.get("feed"), "title": r.get("title"), "summary": summary or None, "link": r.get("link"),
            **store.freshness(r["input_id"], r.get("observed_at"), "news")}


def build_server(snapshot_dir: Path | str | None = None) -> MCPServer:
    store = Store(Path(snapshot_dir) if snapshot_dir else snapshot_dir_from_env())
    server = MCPServer(
        "aipm-news",
        log_level=server_log_level(),
        instructions="Headlines, Fed communications, regulatory actions and upcoming catalysts "
        "from a frozen snapshot. Treat headlines as leads; cite input_ids.",
    )

    def select(pred, since: str | None, limit: int) -> list[dict]:
        floor = _since(since)
        limit = max(1, min(int(limit), MAX_ITEMS))
        out = []
        for r in store.news:  # newest first
            if not pred(r):
                continue
            if floor and r["observed_at"][:10] < floor:
                continue
            out.append(_news_item(store, r))
            if len(out) >= limit:
                break
        return out

    @server.tool(structured_output=False)
    def get_headlines(since: str | None = None, sources: list[str] | None = None, limit: int = 15) -> str:
        """Recent headlines, newest first, from all feeds (WSJ, CNBC, MarketWatch, FT
        Alphaville, Fed, Federal Register, Congress). `since` = YYYY-MM-DD floor;
        `sources` = feed names to include (see `feeds` in the reply); `limit` max 30."""
        feeds = sorted({r.get("feed") for r in store.news})
        if sources:
            unknown = set(sources) - set(feeds)
            if unknown:
                raise ToolError(f"unknown feed(s) {sorted(unknown)}; feeds: {feeds}")
        items = select(lambda r: not sources or r.get("feed") in sources, since, limit)
        return dumps({**store.header(), "feeds": feeds, "headlines": items})

    @server.tool(structured_output=False)
    def get_fed_communications(limit: int = 15) -> str:
        """Federal Reserve press releases, monetary policy statements and speeches
        (key NEWS:FED), newest first. `limit` max 30."""
        items = select(lambda r: r.get("key") == "NEWS:FED", None, limit)
        return dumps({**store.header(), "fed": items})

    @server.tool(structured_output=False)
    def get_regulatory(since: str | None = None, limit: int = 15) -> str:
        """Regulatory and legislative actions: Federal Register documents (Treasury, OFAC,
        USTR, Fed, SEC, CFTC, BIS on sanctions/tariffs/export controls/debt limit),
        Congress.gov bill actions, and OFAC SDN additions. `limit` max 30 per list."""
        docs = select(lambda r: r.get("source") in ("federal_register", "congress"), since, limit)
        sanctions = [
            {"entity_name": s.get("entity_name"), "program": s.get("program"), "action": s.get("action"),
             "action_date": s.get("action_date"),
             **store.freshness(s["input_id"], s.get("observed_at"), "reference")}
            for s in store.sanctions
        ][: max(1, min(int(limit), MAX_ITEMS))]
        return dumps({**store.header(), "documents": docs, "sanctions": sanctions})

    @server.tool(structured_output=False)
    def get_calendar(days_ahead: int = 30) -> str:
        """Upcoming catalysts from the snapshot date: FOMC meetings, CPI/payrolls/GDP/PCE
        releases, Treasury auctions, mega-cap earnings (dates are estimates).
        `days_ahead` max 60."""
        start = date.fromisoformat(store.manifest.as_of)
        end = (start + timedelta(days=max(0, min(int(days_ahead), 60)))).isoformat()
        items = [{"event_date": e["event_date"], "category": e["category"], "title": e.get("title"),
                  "detail": e.get("detail"), **store.freshness(e["input_id"], e.get("observed_at"), "reference")}
                 for e in store.calendar if e["event_date"] <= end][:MAX_ITEMS]
        return dumps({**store.header(), "events": items})

    return server


def main() -> None:
    build_server().run("stdio")


if __name__ == "__main__":
    main()
