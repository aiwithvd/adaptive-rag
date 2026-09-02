"""Redis-backed cache, rate limiting and crawl-state helpers.

A single Redis instance serves four roles in this system:

1. Rate limiting for the public endpoints (fixed-window counter).
2. Caching DuckDuckGo results and fetched page text (polite to gov sites).
3. Caching embeddings to avoid recomputing on the local Ollama runtime.
4. Fast crawl dedup/state lookups during ingestion (the durable record of
   content hashes still lives in Milvus metadata).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import redis.asyncio as aioredis

from app.config import get_settings


def _key(*parts: str) -> str:
    return ":".join(parts)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class CacheService:
    """Thin async wrapper around Redis for the app's caching needs."""

    def __init__(self, client: aioredis.Redis) -> None:
        self._redis = client
        self._settings = get_settings()

    @classmethod
    def from_url(cls, url: str) -> "CacheService":
        client = aioredis.from_url(url, encoding="utf-8", decode_responses=True)
        return cls(client)

    async def ping(self) -> bool:
        return bool(await self._redis.ping())

    async def close(self) -> None:
        await self._redis.aclose()

    # ---- Rate limiting (fixed window) ----
    async def check_rate_limit(self, identifier: str) -> bool:
        """Return True if the caller is within the allowed request budget."""
        window = self._settings.rate_limit_window
        limit = self._settings.rate_limit_requests
        key = _key("ratelimit", identifier)
        count = await self._redis.incr(key)
        if count == 1:
            await self._redis.expire(key, window)
        return count <= limit

    # ---- Generic JSON cache ----
    async def get_json(self, namespace: str, raw_key: str) -> Any | None:
        value = await self._redis.get(_key("cache", namespace, _hash(raw_key)))
        return json.loads(value) if value else None

    async def set_json(
        self, namespace: str, raw_key: str, value: Any, ttl: int
    ) -> None:
        await self._redis.set(
            _key("cache", namespace, _hash(raw_key)), json.dumps(value), ex=ttl
        )

    # ---- Embedding cache ----
    async def get_embedding(self, text: str) -> list[float] | None:
        return await self.get_json("embed", text)

    async def set_embedding(self, text: str, vector: list[float]) -> None:
        await self.set_json("embed", text, vector, self._settings.embed_cache_ttl)

    # ---- Crawl state (fast hash lookup; Milvus remains the source of truth) ----
    async def get_seen_hash(self, url: str) -> str | None:
        return await self._redis.get(_key("crawl", "hash", _hash(url)))

    async def set_seen_hash(self, url: str, content_hash: str) -> None:
        await self._redis.set(_key("crawl", "hash", _hash(url)), content_hash)
