"""Build browser Text Fragment URLs so a citation can highlight its source text.

When the frontend opens ``url#:~:text=start,end`` in a supporting browser
(Chrome/Edge/Safari), the page scrolls to and highlights the matched span. The
match only succeeds when the text actually appears on the page: this is reliable
for scraped ``vector``/``web`` chunks (whose text IS the page text) and
best-effort for curated ``reference`` chunks.

Spec: https://developer.mozilla.org/en-US/docs/Web/URI/Fragment/Text_fragments
"""

from __future__ import annotations

from urllib.parse import quote


def _encode(part: str) -> str:
    # Percent-encode everything that is not unreserved so commas, dashes,
    # ampersands and spaces in the snippet cannot break the text directive.
    return quote(part, safe="")


def build_text_fragment(
    url: str, text: str, *, words: int = 8
) -> tuple[str, str]:
    """Return ``(highlight_url, quote)`` for a chunk of source ``text``.

    ``quote`` is the human-readable snippet the fragment targets (handy for a
    tooltip). For short text a single ``text=`` term is used; for longer text a
    ``text=start,end`` range highlights the whole chunk span.
    """
    normalised = " ".join(text.split())
    if not normalised:
        return url, ""

    tokens = normalised.split(" ")
    if len(tokens) <= words * 2:
        quote_text = normalised
        fragment = _encode(quote_text)
    else:
        start = " ".join(tokens[:words])
        end = " ".join(tokens[-words:])
        quote_text = f"{start} … {end}"
        fragment = f"{_encode(start)},{_encode(end)}"

    return f"{url}#:~:text={fragment}", quote_text


def citation_link(
    url: str, text: str, source_type: str, *, words: int = 8
) -> tuple[str, str]:
    """Return ``(highlight_url, quote)`` for a citation, gated by source type.

    A Text Fragment only highlights text that appears verbatim on the page. That
    holds for scraped ``vector``/``web`` chunks (whose text IS the page text) but
    not for curated ``reference`` docs, whose body is hand-written and never
    matches the live gov page. For those we link to the plain page and keep a
    short snippet as a tooltip only.
    """
    if source_type in ("vector", "web"):
        return build_text_fragment(url, text, words=words)
    quote = " ".join(text.split())[:200]
    return url, quote
