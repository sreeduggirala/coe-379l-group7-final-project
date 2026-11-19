"""Markdown formatting for distribution channels.

The draft pass writes plain markdown; each channel needs it rendered
differently:
- Email: full HTML -- headers, lists, tables all render natively.
- Telegram: only a narrow inline-tag subset is supported (b, i, u, s, a,
  code, pre, blockquote -- no h1-h6, ul/ol/li, p, div, table). Telegram's
  HTML parser *rejects the whole message* on an unsupported tag (400
  "can't parse entities"), so headers become bold lines, list items
  become "-prefixed" lines, tables become "|"-joined rows, and a final
  sanitize pass unwraps anything still left over as a safety net.
- Slack: mrkdwn, not HTML or CommonMark -- *bold* (single asterisk),
  _italic_, ~strike~, `code`, ```code block```, `> ` blockquote lines,
  `<url|text>` links, no native heading/list syntax (headers become bold
  lines, list items become bullet lines). Slack also requires literal
  `&`/`<`/`>` in message text to be HTML-entity-escaped even though the
  format isn't HTML.
"""

from __future__ import annotations

import markdown as _markdown
from bs4 import BeautifulSoup, NavigableString, Tag

TELEGRAM_MAX_LENGTH = 4096
# Slack's hard cap is 40,000 chars (truncates beyond that); 4,000 is
# Slack's own recommended practical limit for readability.
SLACK_MAX_LENGTH = 4000

_ALLOWED_TELEGRAM_TAGS = {
    "b", "strong", "i", "em", "u", "ins", "s", "strike", "del",
    "a", "code", "pre", "blockquote", "tg-spoiler", "span",
}


def _parse(md_text: str) -> BeautifulSoup:
    html = _markdown.markdown(md_text, extensions=["extra", "sane_lists"])
    return BeautifulSoup(html, "html.parser")


def _flatten(soup: BeautifulSoup, render_block) -> list[str]:
    lines: list[str] = []
    for node in soup.contents:
        if isinstance(node, NavigableString):
            text = str(node).strip()
            if text:
                lines.append(text)
            continue
        lines.extend(render_block(node))
    return lines


def _chunk_by_paragraph(text: str, limit: int) -> list[str]:
    """Split into <=`limit`-char chunks on paragraph ("\n\n") boundaries,
    to avoid breaking mid-tag/mid-syntax. A single paragraph longer than
    `limit` is hard-split as a last resort (rare for a newsletter, but
    possible -- could in principle split inside a tag/link if it happens).
    """
    if len(text) <= limit:
        return [text]

    paragraphs = text.split("\n\n")
    chunks: list[str] = []
    current = ""
    for para in paragraphs:
        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) > limit:
            if current:
                chunks.append(current)
                current = ""
            if len(para) > limit:
                for i in range(0, len(para), limit):
                    chunks.append(para[i : i + limit])
            else:
                current = para
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


# ---------------------------------------------------------------- Email --

def markdown_to_html(md_text: str) -> str:
    """Full HTML fragment, for email."""
    return _markdown.markdown(md_text, extensions=["extra", "sane_lists"])


# ------------------------------------------------------------- Telegram --

def _inner_html(tag: Tag) -> str:
    return "".join(str(c) for c in tag.contents)


def _render_block_telegram(tag: Tag) -> list[str]:
    name = tag.name
    if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
        return [f"<b>{_inner_html(tag)}</b>"]
    if name == "p":
        return [_inner_html(tag)]
    if name in ("ul", "ol"):
        items = []
        for i, li in enumerate(tag.find_all("li", recursive=False), start=1):
            prefix = f"{i}. " if name == "ol" else "• "
            items.append(prefix + _inner_html(li))
        return ["\n".join(items)]
    if name == "blockquote":
        return [f"<blockquote>{_inner_html(tag)}</blockquote>"]
    if name == "pre":
        return [str(tag)]
    if name == "hr":
        return ["―" * 20]
    if name == "table":
        rows = []
        for tr in tag.find_all("tr"):
            cells = [c.get_text().strip() for c in tr.find_all(["td", "th"])]
            rows.append(" | ".join(cells))
        return ["\n".join(rows)]
    text = tag.get_text().strip()
    return [text] if text else []


def _sanitize_for_telegram(fragment: str) -> str:
    """Safety net: unwrap any tag python-markdown emitted that we didn't
    explicitly handle above (nested <p> in a "loose" list item, footnote
    markup, etc.) -- Telegram rejects the whole message otherwise.
    """
    soup = BeautifulSoup(fragment, "html.parser")
    for tag in soup.find_all(True):
        if tag.name not in _ALLOWED_TELEGRAM_TAGS:
            tag.unwrap()
    return str(soup)


def markdown_to_telegram_html(md_text: str) -> str:
    soup = _parse(md_text)
    lines = _flatten(soup, _render_block_telegram)
    flattened = "\n\n".join(line for line in lines if line.strip())
    return _sanitize_for_telegram(flattened)


def chunk_telegram_message(text: str, limit: int = TELEGRAM_MAX_LENGTH) -> list[str]:
    return _chunk_by_paragraph(text, limit)


# ---------------------------------------------------------------- Slack --

def _escape_slack_text(text: str) -> str:
    # Order matters: escape & first, or the entities inserted for < and >
    # would themselves get escaped.
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _inline_to_slack(node) -> str:
    if isinstance(node, NavigableString):
        return _escape_slack_text(str(node))
    inner = "".join(_inline_to_slack(c) for c in node.contents)
    name = node.name
    if name in ("strong", "b"):
        return f"*{inner}*"
    if name in ("em", "i"):
        return f"_{inner}_"
    if name in ("del", "s", "strike"):
        return f"~{inner}~"
    if name == "code":
        return f"`{inner}`"
    if name == "a":
        href = node.get("href", "")
        return f"<{href}|{inner}>"
    if name == "br":
        return "\n"
    return inner  # unknown inline tag: drop the wrapper, keep its content


def _render_block_slack(tag: Tag) -> list[str]:
    name = tag.name
    if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
        return [f"*{_inline_to_slack(tag)}*"]
    if name == "p":
        return [_inline_to_slack(tag)]
    if name in ("ul", "ol"):
        items = []
        for i, li in enumerate(tag.find_all("li", recursive=False), start=1):
            prefix = f"{i}. " if name == "ol" else "• "
            items.append(prefix + _inline_to_slack(li))
        return ["\n".join(items)]
    if name == "blockquote":
        inner = _inline_to_slack(tag)
        return ["\n".join(f"> {line}" for line in inner.splitlines() if line.strip())]
    if name == "pre":
        return [f"```{tag.get_text()}```"]
    if name == "hr":
        return ["―" * 20]
    if name == "table":
        rows = []
        for tr in tag.find_all("tr"):
            cells = [_escape_slack_text(c.get_text().strip()) for c in tr.find_all(["td", "th"])]
            rows.append(" | ".join(cells))
        return ["\n".join(rows)]
    text = tag.get_text().strip()
    return [_escape_slack_text(text)] if text else []


def markdown_to_slack_mrkdwn(md_text: str) -> str:
    soup = _parse(md_text)
    lines = _flatten(soup, _render_block_slack)
    return "\n\n".join(line for line in lines if line.strip())


def chunk_slack_message(text: str, limit: int = SLACK_MAX_LENGTH) -> list[str]:
    return _chunk_by_paragraph(text, limit)
