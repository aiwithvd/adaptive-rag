"""Allowlisted DuckDuckGo search + page fetch/extraction.

This module is shared by two callers:

* the graph's web-search node (live retrieval when the toggle is on), and
* the ingestion crawler (topic-driven corpus building).

Domain restriction is enforced three times for safety: the DDG query carries
``site:`` filters, every returned URL is re-checked against the allowlist
before it is fetched, and the *final* URL after redirects is checked again so
an allowlisted host cannot bounce us to an off-list page. Results and fetched
page text are cached in Redis to keep the system polite to the government sites.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx
import trafilatura

from app.config import get_settings
from app.services.cache import CacheService

logger = logging.getLogger(__name__)


@dataclass
class WebDocument:
    url: str
    title: str
    text: str


class WebSearchService:
    def __init__(self, cache: CacheService | None = None) -> None:
        self._settings = get_settings()
        self._cache = cache

    def _domains(self, allowed_domains: list[str] | None) -> list[str]:
        return allowed_domains or self._settings.allowed_domains

    def _host_allowed(self, url: str, domains: list[str]) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return any(host == d or host.endswith(f".{d}") for d in domains)

    async def _ddg_search(
        self, query: str, max_results: int, domains: list[str]
    ) -> list[dict]:
        cache_key = f"{query}|{max_results}|{','.join(domains)}"
        if self._cache:
            cached = await self._cache.get_json("ddg", cache_key)
            if cached is not None:
                return cached

        results: list[dict] = []
        for d in domains:
            full_query = f"{query} site:{d}"

            def _run() -> list[dict]:
                from ddgs import DDGS

                with DDGS() as ddgs:
                    return list(ddgs.text(full_query, max_results=max_results))

            try:
                domain_results = await asyncio.to_thread(_run)
                if domain_results:
                    results.extend(domain_results)
            except Exception as e:
                logger.warning("Search failed for domain %s: %s", d, e)

        # Deduplicate by href
        seen = set()
        deduped = []
        for r in results:
            if r.get("href") and r["href"] not in seen:
                seen.add(r["href"])
                deduped.append(r)

        if self._cache:
            await self._cache.set_json(
                "ddg", cache_key, deduped, self._settings.web_cache_ttl
            )
        return deduped

    async def _fetch_and_extract(
        self, url: str, domains: list[str]
    ) -> tuple[str, str] | None:
        """Fetch ``url`` and return ``(final_url, text)``.

        Redirects are followed, so the host of the *final* response URL is
        checked against ``domains`` before any content is trusted. This closes
        the gap where an allowlisted page redirects to an arbitrary host.
        """
        if self._cache:
            cached = await self._cache.get_json("page", url)
            if cached is not None:
                if not cached:
                    return None
                if isinstance(cached, dict):
                    return cached["final_url"], cached["text"]
                # Entry written before final_url was cached: treat as unredirected.
                return url, cached

        result: tuple[str, str] | None = None
        try:
            async with httpx.AsyncClient(
                timeout=20.0, follow_redirects=True, headers={"User-Agent": "adaptive-rag/0.1"}
            ) as client:
                resp = await client.get(url)
                resp.raise_for_status()
                final_url = str(resp.url)
                if not self._host_allowed(final_url, domains):
                    logger.warning(
                        "Dropping %s: redirected to off-allowlist host %s", url, final_url
                    )
                else:
                    extracted = trafilatura.extract(
                        resp.text, include_comments=False, include_tables=True
                    )
                    if extracted:
                        result = (final_url, extracted[: self._settings.max_content_chars])
        except (httpx.HTTPError, ValueError):
            result = None

        if self._cache:
            # Cache the miss too (as ""), so we don't refetch a dead or rejected
            # URL on every request.
            payload = {"final_url": result[0], "text": result[1]} if result else ""
            await self._cache.set_json("page", url, payload, self._settings.web_cache_ttl)
        return result

    async def search(
        self,
        query: str,
        max_results: int,
        top_fetch: int,
        allowed_domains: list[str] | None = None,
    ) -> list[WebDocument]:
        """Search, allowlist-filter, then fetch+extract up to ``top_fetch`` pages.

        ``allowed_domains`` overrides the global allowlist (skill runs pass their
        own credible-source set); it defaults to ``settings.allowed_domains``.
        """
        domains = self._domains(allowed_domains)
        raw = await self._ddg_search(query, max_results, domains)
        allowed = [
            r for r in raw if r.get("href") and self._host_allowed(r["href"], domains)
        ][:top_fetch]

        async def _build(result: dict) -> WebDocument | None:
            await asyncio.sleep(self._settings.request_delay_seconds)
            fetched = await self._fetch_and_extract(result["href"], domains)
            if not fetched:
                return None
            final_url, text = fetched
            # Cite the URL the content actually came from, not the pre-redirect one.
            return WebDocument(
                url=final_url,
                title=result.get("title", final_url),
                text=text,
            )

        docs = await asyncio.gather(*(_build(r) for r in allowed))
        return [d for d in docs if d is not None]
