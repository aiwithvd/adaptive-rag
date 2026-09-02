"""Topic-driven ingestion with content-hash change detection.

For every configured act-section/topic the crawler runs an allowlisted search,
fetches the resulting pages, and compares each page's content hash against what
is already stored. New or changed pages are chunked, embedded and upserted;
unchanged pages only have their ``last_checked`` timestamp refreshed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import yaml

from app.services.cache import CacheService
from app.services.milvus_store import MilvusStore, content_hash
from app.services.ollama_llm import build_embeddings
from app.services.websearch import WebSearchService
from app.skills.registry import Skill, parse_frontmatter

logger = logging.getLogger(__name__)


def _host(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


@dataclass
class IngestReport:
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0
    chunks_written: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "added": self.added,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "skipped": self.skipped,
            "chunks_written": self.chunks_written,
            "errors": self.errors,
        }


def chunk_text(text: str, chunk_size: int = 1000, overlap: int = 150) -> list[str]:
    """Split text into overlapping word-bounded chunks."""
    words = text.split()
    if not words:
        return []
    chunks: list[str] = []
    step = max(chunk_size - overlap, 1)
    for start in range(0, len(words), step):
        chunk = " ".join(words[start : start + chunk_size])
        if chunk:
            chunks.append(chunk)
        if start + chunk_size >= len(words):
            break
    return chunks


def load_topics(path: str | Path) -> list[dict]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return data.get("topics", [])


class Ingestor:
    def __init__(
        self,
        store: MilvusStore,
        web: WebSearchService,
        cache: CacheService | None = None,
    ) -> None:
        self._store = store
        self._web = web
        self._cache = cache
        self._embeddings = build_embeddings()

    async def _upsert_doc(
        self,
        *,
        source_url: str,
        title: str,
        text: str,
        topic: str,
        act_section: str,
        skill: str,
        domain: str,
        source_type: str,
        report: IngestReport,
    ) -> None:
        new_hash = content_hash(text)
        existing = self._store.stored_hash(source_url)
        if existing == new_hash:
            self._store.touch_last_checked(source_url)
            report.unchanged += 1
            return

        chunks = chunk_text(text)
        if not chunks:
            report.skipped += 1
            return
        vectors = self._embeddings.embed_documents(chunks)
        written = self._store.replace_document(
            source_url=source_url,
            title=title,
            topic=topic,
            act_section=act_section,
            chunks=chunks,
            vectors=vectors,
            doc_hash=new_hash,
            skill=skill,
            domain=domain,
            source_type=source_type,
        )
        report.chunks_written += written
        report.added += 1 if existing is None else 0
        report.updated += 0 if existing is None else 1
        if self._cache:
            await self._cache.set_seen_hash(source_url, new_hash)

    async def ingest_topic(
        self,
        entry: dict,
        report: IngestReport,
        *,
        skill: str = "general",
        allowed_domains: list[str] | None = None,
    ) -> None:
        query = entry["query"]
        topic = entry.get("topic", "")
        act_section = entry.get("act_section", "")

        docs = await self._web.search(
            query, max_results=8, top_fetch=4, allowed_domains=allowed_domains
        )
        if not docs:
            report.skipped += 1
            logger.warning("no allowlisted results for query: %s", query)
            return

        for doc in docs:
            await self._upsert_doc(
                source_url=doc.url,
                title=doc.title,
                text=doc.text,
                topic=topic,
                act_section=act_section,
                skill=skill,
                domain=entry.get("domain") or _host(doc.url),
                source_type="vector",
                report=report,
            )

    async def ingest_references(self, skill: Skill, report: IngestReport) -> None:
        if not (skill.ingest_references and skill.references_dir):
            return
        for path in sorted(skill.references_dir.glob("*.md")):
            if path.name.lower() == "readme.md":
                continue  # bundle meta doc, not tax content
            frontmatter, body = parse_frontmatter(path.read_text(encoding="utf-8"))

            # Prefer the real authoritative website URL declared in the doc's
            # frontmatter so citations link to the source page rather than the
            # local skills md file. Fall back to the synthetic skill:// path when
            # a reference has no source_url yet.
            real_url = (frontmatter.get("source_url") or "").strip()
            if real_url:
                source_url = real_url
                domain = _host(real_url)
            else:
                source_url = f"skill://{skill.name}/references/{path.name}"
                domain = "reference"

            title = (frontmatter.get("title") or "").strip() or (
                f"{skill.display_name} — {path.stem}"
            )

            await self._upsert_doc(
                source_url=source_url,
                title=title,
                text=body,
                topic=path.stem,
                act_section="",
                skill=skill.name,
                domain=domain,
                source_type="reference",
                report=report,
            )

    async def ingest_skill(self, skill: Skill) -> IngestReport:
        report = IngestReport()
        try:
            await self.ingest_references(skill, report)
        except Exception as exc:  # noqa: BLE001
            logger.exception("reference ingest failed for skill %s", skill.name)
            report.errors.append(f"{skill.name} references: {exc}")
        for entry in skill.ingest_topics:
            try:
                await self.ingest_topic(
                    entry,
                    report,
                    skill=skill.name,
                    allowed_domains=skill.vector_sources,
                )
            except Exception as exc:  # noqa: BLE001 - report, don't abort the batch
                logger.exception("ingest failed for %s", entry.get("query"))
                report.errors.append(f"{entry.get('query')}: {exc}")
        return report

    async def run(self, topics: list[dict]) -> IngestReport:
        report = IngestReport()
        for entry in topics:
            try:
                await self.ingest_topic(entry, report)
            except Exception as exc:  # noqa: BLE001 - report, don't abort the batch
                logger.exception("ingest failed for %s", entry.get("query"))
                report.errors.append(f"{entry.get('query')}: {exc}")
        return report
