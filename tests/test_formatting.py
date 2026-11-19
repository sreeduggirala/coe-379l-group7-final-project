from fable_macro.formatting import (
    SLACK_MAX_LENGTH,
    TELEGRAM_MAX_LENGTH,
    chunk_slack_message,
    chunk_telegram_message,
    markdown_to_html,
    markdown_to_slack_mrkdwn,
    markdown_to_telegram_html,
)

_ALLOWED_TAGS = {
    "b", "strong", "i", "em", "u", "ins", "s", "strike", "del",
    "a", "code", "pre", "blockquote", "tg-spoiler", "span",
}


def _tags_used(html: str) -> set[str]:
    import re

    return set(re.findall(r"</?([a-zA-Z0-9-]+)", html))


def test_markdown_to_html_renders_standard_tags():
    html = markdown_to_html("# Title\n\n**bold** and [a link](https://example.com)")
    assert "<h1>Title</h1>" in html
    assert "<strong>bold</strong>" in html
    assert '<a href="https://example.com">a link</a>' in html


def test_telegram_html_only_uses_allowed_tags():
    md = """# Header

**bold** text with [a link](https://example.com)

- item one
- item two

1. first
2. second

> a quote

| A | B |
|---|---|
| 1 | 2 |
"""
    html = markdown_to_telegram_html(md)
    assert _tags_used(html) <= _ALLOWED_TAGS


def test_telegram_html_converts_headers_to_bold():
    html = markdown_to_telegram_html("# Big Header")
    assert "<b>Big Header</b>" in html
    assert "<h1>" not in html


def test_telegram_html_converts_bullets_to_bullet_chars():
    html = markdown_to_telegram_html("- first\n- second")
    assert "• first" in html
    assert "• second" in html
    assert "<li>" not in html


def test_telegram_html_preserves_links():
    html = markdown_to_telegram_html("See [source](https://example.com/a)")
    assert '<a href="https://example.com/a">source</a>' in html


def test_telegram_html_flattens_table_to_pipe_rows():
    html = markdown_to_telegram_html("| A | B |\n|---|---|\n| 1 | 2 |\n")
    assert "<table>" not in html
    assert "A | B" in html
    assert "1 | 2" in html


def test_chunk_under_limit_returns_single_chunk():
    text = "short message"
    assert chunk_telegram_message(text) == [text]


def test_chunk_splits_on_paragraph_boundaries_and_respects_limit():
    paragraphs = [f"paragraph {i} " + ("x" * 50) for i in range(20)]
    text = "\n\n".join(paragraphs)
    chunks = chunk_telegram_message(text, limit=200)

    assert len(chunks) > 1
    assert all(len(c) <= 200 for c in chunks)
    # No content lost: every paragraph shows up somewhere in the chunks.
    rejoined = "\n\n".join(chunks)
    for p in paragraphs:
        assert p in rejoined


def test_chunk_hard_splits_a_single_oversized_paragraph():
    huge = "x" * (TELEGRAM_MAX_LENGTH + 500)
    chunks = chunk_telegram_message(huge)
    assert all(len(c) <= TELEGRAM_MAX_LENGTH for c in chunks)
    assert "".join(chunks) == huge


def test_slack_mrkdwn_converts_headers_to_bold():
    mrkdwn = markdown_to_slack_mrkdwn("# Big Header")
    assert "*Big Header*" in mrkdwn
    assert "#" not in mrkdwn


def test_slack_mrkdwn_bold_uses_single_asterisk():
    mrkdwn = markdown_to_slack_mrkdwn("**bold text**")
    assert "*bold text*" in mrkdwn
    assert "**" not in mrkdwn


def test_slack_mrkdwn_italic_uses_underscore():
    mrkdwn = markdown_to_slack_mrkdwn("*italic text*")
    assert "_italic text_" in mrkdwn


def test_slack_mrkdwn_links_use_angle_bracket_pipe_syntax():
    mrkdwn = markdown_to_slack_mrkdwn("See [source](https://example.com/a)")
    assert "<https://example.com/a|source>" in mrkdwn


def test_slack_mrkdwn_converts_bullets_to_bullet_chars():
    mrkdwn = markdown_to_slack_mrkdwn("- first\n- second")
    assert "• first" in mrkdwn
    assert "• second" in mrkdwn


def test_slack_mrkdwn_blockquote_uses_gt_prefix():
    mrkdwn = markdown_to_slack_mrkdwn("> a quote")
    assert "> a quote" in mrkdwn


def test_slack_mrkdwn_flattens_table_to_pipe_rows():
    mrkdwn = markdown_to_slack_mrkdwn("| A | B |\n|---|---|\n| 1 | 2 |\n")
    assert "A | B" in mrkdwn
    assert "1 | 2" in mrkdwn


def test_slack_mrkdwn_escapes_special_characters():
    mrkdwn = markdown_to_slack_mrkdwn("A & B < C > D")
    assert "&amp;" in mrkdwn
    assert "&lt;" in mrkdwn
    assert "&gt;" in mrkdwn


def test_slack_chunk_under_limit_returns_single_chunk():
    text = "short message"
    assert chunk_slack_message(text) == [text]


def test_slack_chunk_respects_limit():
    huge = "x" * (SLACK_MAX_LENGTH + 500)
    chunks = chunk_slack_message(huge)
    assert all(len(c) <= SLACK_MAX_LENGTH for c in chunks)
    assert "".join(chunks) == huge
