"""Unit tests for the Text Fragment citation helper."""

from __future__ import annotations

from urllib.parse import unquote

from app.services.citations import build_text_fragment, citation_link

URL = "https://www.regulator.example/path/to/page"


def test_short_text_uses_single_term():
    url, quote = build_text_fragment(URL, "Complying loan agreement required", words=8)
    assert url.startswith(f"{URL}#:~:text=")
    fragment = url.split("#:~:text=", 1)[1]
    assert "," not in fragment  # single term, not a range
    assert unquote(fragment) == "Complying loan agreement required"
    assert quote == "Complying loan agreement required"


def test_long_text_uses_start_end_range():
    text = " ".join(f"word{i}" for i in range(40))
    url, quote = build_text_fragment(URL, text, words=5)
    fragment = url.split("#:~:text=", 1)[1]
    start, end = fragment.split(",")
    assert unquote(start) == "word0 word1 word2 word3 word4"
    assert unquote(end) == "word35 word36 word37 word38 word39"
    assert quote.startswith("word0 word1") and quote.endswith("word39")


def test_special_characters_are_percent_encoded():
    url, _ = build_text_fragment(URL, "loans, payments & forgiven debts", words=8)
    fragment = url.split("#:~:text=", 1)[1]
    # Raw comma/ampersand/space must not survive unencoded in the directive.
    assert "," not in fragment  # the only comma is the start,end separator (absent here)
    assert " " not in fragment
    assert "&" not in fragment
    assert unquote(fragment) == "loans, payments & forgiven debts"


def test_whitespace_is_normalised():
    url, quote = build_text_fragment(URL, "  spaced\n\nout   text  ", words=8)
    assert unquote(url.split("#:~:text=", 1)[1]) == "spaced out text"
    assert quote == "spaced out text"


def test_empty_text_returns_plain_url():
    url, quote = build_text_fragment(URL, "   ", words=8)
    assert url == URL
    assert quote == ""


def test_citation_link_highlights_scraped_sources():
    text = "Complying loan agreement required before lodgment day"
    for source_type in ("vector", "web"):
        url, quote = citation_link(URL, text, source_type)
        assert url.startswith(f"{URL}#:~:text=")  # fragment built
        assert quote


def test_citation_link_reference_uses_plain_url():
    # Curated reference text never matches the live page, so no fragment.
    url, quote = citation_link(URL, "# Related-party loans from a private company", "reference")
    assert url == URL
    assert "#:~:text=" not in url
    assert quote == "# Related-party loans from a private company"  # tooltip snippet only


def test_citation_link_reference_quote_is_truncated():
    long_text = "word " * 100
    _, quote = citation_link(URL, long_text, "reference")
    assert len(quote) <= 200
