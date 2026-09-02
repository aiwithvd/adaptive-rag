"""CLI entrypoint for corpus ingestion / scheduled refresh.

Usage:
    python -m app.ingestion.run_ingest                 # global topics + all skills
    python -m app.ingestion.run_ingest --skill <slug>  # one skill only
    python -m app.ingestion.run_ingest --topics <path>  # a specific topics.yaml only

Cron-able: run on a schedule to refresh the corpus. Unchanged pages are cheap
(hash match -> timestamp touch only); changed pages are re-embedded and replaced.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from pathlib import Path

from app.config import get_settings
from app.ingestion.crawler import IngestReport, Ingestor, load_topics
from app.services.cache import CacheService
from app.services.milvus_store import MilvusStore
from app.services.websearch import WebSearchService
from app.skills.registry import SkillRegistry

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger(__name__)


def _merge(into: IngestReport, other: IngestReport) -> None:
    into.added += other.added
    into.updated += other.updated
    into.unchanged += other.unchanged
    into.skipped += other.skipped
    into.chunks_written += other.chunks_written
    into.errors.extend(other.errors)


async def main(skill: str | None, topics_path: str | None) -> None:
    settings = get_settings()
    cache = CacheService.from_url(settings.redis_url)
    store = MilvusStore.connect()
    web = WebSearchService(cache=cache)
    registry = SkillRegistry.load()
    ingestor = Ingestor(store, web, cache)

    total = IngestReport()

    from app.services.tracing import langfuse_client

    client = langfuse_client()
    trace = (
        client.trace(name="ingest", metadata={"skill": skill or "all"})
        if client
        else None
    )

    if topics_path:
        _merge(total, await ingestor.run(load_topics(topics_path)))
    elif skill:
        target = registry.get(skill)
        if target is None:
            raise SystemExit(f"unknown skill: {skill} (have: {registry.names()})")
        _merge(total, await ingestor.ingest_skill(target))
    else:
        # Global generic topics, then every skill.
        global_topics = Path(__file__).with_name("topics.yaml")
        if global_topics.is_file():
            _merge(total, await ingestor.run(load_topics(global_topics)))
        for target in registry.all():
            logger.info("ingesting skill: %s", target.name)
            _merge(total, await ingestor.ingest_skill(target))

    if trace is not None:
        trace.update(output=total.as_dict())
        client.flush()

    await cache.close()
    print(json.dumps(total.as_dict(), indent=2))
    print(f"collection row count: {store.count()}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="adaptive-rag corpus ingestion")
    parser.add_argument("--skill", help="ingest only this skill slug")
    parser.add_argument("--topics", help="ingest only this topics.yaml path")
    args = parser.parse_args()
    asyncio.run(main(args.skill, args.topics))
