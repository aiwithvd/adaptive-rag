"""Milvus vector store: schema, index, search and change-aware upsert.

The collection is the durable record for the ingested corpus. Each row is one
chunk of a source page and carries provenance metadata (URL, topic, content
hash, timestamps) so the ingestion path can detect changes and replace stale
chunks deterministically.
"""

from __future__ import annotations

import hashlib
import time

from pymilvus import DataType, MilvusClient

from app.config import get_settings


def chunk_id(source_url: str, chunk_index: int) -> str:
    """Deterministic primary key so re-ingesting the same chunk overwrites it."""
    digest = hashlib.sha256(f"{source_url}::{chunk_index}".encode()).hexdigest()
    return digest[:32]


def content_hash(text: str) -> str:
    """Hash of the normalised page text, used for change detection."""
    normalised = " ".join(text.split())
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()


# Scalar fields beyond the original set; their presence is used to detect an
# out-of-date collection that must be rebuilt.
_REQUIRED_FIELDS = {
    "id",
    "vector",
    "text",
    "source_url",
    "title",
    "topic",
    "act_section",
    "content_hash",
    "source_type",
    "skill",
    "domain",
    "first_seen",
    "last_updated",
    "last_checked",
}


def _quote_list(values: list[str]) -> str:
    inner = ", ".join('"' + v.replace('"', '') + '"' for v in values)
    return f"[{inner}]"


def source_filter(skill: str, vector_sources: list[str]) -> str:
    """Build a Milvus filter restricting a skill run to its allowed sources.

    A skill sees its own reference docs plus crawled gov pages whose host
    ``domain`` is in the skill's ``vector_sources``.
    """
    clauses = [f'(source_type == "reference" and skill == "{skill}")']
    if vector_sources:
        clauses.append(
            f'(source_type == "vector" and domain in {_quote_list(vector_sources)})'
        )
    return " or ".join(clauses)


class MilvusStore:
    """Thin wrapper over MilvusClient for this app's single collection."""

    def __init__(self, client: MilvusClient, collection: str, dim: int) -> None:
        self._client = client
        self._collection = collection
        self._dim = dim

    @classmethod
    def connect(cls) -> "MilvusStore":
        settings = get_settings()
        client = MilvusClient(uri=settings.milvus_uri)
        store = cls(client, settings.milvus_collection, settings.embed_dim)
        store.ensure_collection()
        return store

    # ---- Schema / index ----
    def ensure_collection(self) -> None:
        if self._client.has_collection(self._collection):
            if self._has_expected_fields():
                self._client.load_collection(self._collection)
                return
            # Schema predates the skill/domain fields — rebuild (corpus is
            # regenerable from the ingestion seeds).
            self._client.drop_collection(self._collection)

        schema = self._client.create_schema(auto_id=False, enable_dynamic_field=False)
        schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=64)
        schema.add_field("vector", DataType.FLOAT_VECTOR, dim=self._dim)
        schema.add_field("text", DataType.VARCHAR, max_length=65535)
        schema.add_field("source_url", DataType.VARCHAR, max_length=2048)
        schema.add_field("title", DataType.VARCHAR, max_length=2048)
        schema.add_field("topic", DataType.VARCHAR, max_length=512)
        schema.add_field("act_section", DataType.VARCHAR, max_length=512)
        schema.add_field("content_hash", DataType.VARCHAR, max_length=64)
        schema.add_field("source_type", DataType.VARCHAR, max_length=16)
        schema.add_field("skill", DataType.VARCHAR, max_length=128)
        schema.add_field("domain", DataType.VARCHAR, max_length=255)
        schema.add_field("first_seen", DataType.INT64)
        schema.add_field("last_updated", DataType.INT64)
        schema.add_field("last_checked", DataType.INT64)

        index_params = self._client.prepare_index_params()
        index_params.add_index(
            field_name="vector",
            index_type="HNSW",
            metric_type="COSINE",
            params={"M": 16, "efConstruction": 200},
        )

        self._client.create_collection(
            collection_name=self._collection,
            schema=schema,
            index_params=index_params,
        )
        self._client.load_collection(self._collection)

    def _has_expected_fields(self) -> bool:
        try:
            desc = self._client.describe_collection(self._collection)
        except Exception:  # noqa: BLE001 - treat as needing rebuild
            return False
        present = {f["name"] for f in desc.get("fields", [])}
        return _REQUIRED_FIELDS.issubset(present)

    # ---- Read ----
    def search(
        self, query_vector: list[float], limit: int, filter_expr: str = ""
    ) -> list[dict]:
        results = self._client.search(
            collection_name=self._collection,
            data=[query_vector],
            limit=limit,
            filter=filter_expr,
            search_params={"metric_type": "COSINE", "params": {"ef": 64}},
            output_fields=[
                "text",
                "source_url",
                "title",
                "topic",
                "act_section",
                "domain",
                "source_type",
            ],
        )
        hits = results[0] if results else []
        return [
            {
                "score": hit["distance"],
                "text": hit["entity"]["text"],
                "source_url": hit["entity"]["source_url"],
                "title": hit["entity"]["title"],
                "topic": hit["entity"].get("topic", ""),
                "act_section": hit["entity"].get("act_section", ""),
                "domain": hit["entity"].get("domain", ""),
                "source_type": hit["entity"].get("source_type", "vector"),
            }
            for hit in hits
        ]

    def stored_hash(self, source_url: str) -> str | None:
        rows = self._client.query(
            collection_name=self._collection,
            filter=f'source_url == "{source_url}"',
            output_fields=["content_hash"],
            limit=1,
        )
        return rows[0]["content_hash"] if rows else None

    def count(self) -> int:
        stats = self._client.get_collection_stats(self._collection)
        return int(stats.get("row_count", 0))

    # ---- Write ----
    def replace_document(
        self,
        *,
        source_url: str,
        title: str,
        topic: str,
        act_section: str,
        chunks: list[str],
        vectors: list[list[float]],
        doc_hash: str,
        skill: str = "general",
        domain: str = "",
        source_type: str = "vector",
    ) -> int:
        """Delete any existing chunks for the URL, then insert the new ones."""
        now = int(time.time())
        first_seen = now
        existing = self._client.query(
            collection_name=self._collection,
            filter=f'source_url == "{source_url}"',
            output_fields=["first_seen"],
            limit=1,
        )
        if existing:
            first_seen = existing[0].get("first_seen", now)
            self._client.delete(
                collection_name=self._collection,
                filter=f'source_url == "{source_url}"',
            )

        rows = [
            {
                "id": chunk_id(source_url, i),
                "vector": vectors[i],
                "text": chunks[i],
                "source_url": source_url,
                "title": title,
                "topic": topic,
                "act_section": act_section,
                "content_hash": doc_hash,
                "source_type": source_type,
                "skill": skill,
                "domain": domain,
                "first_seen": first_seen,
                "last_updated": now,
                "last_checked": now,
            }
            for i in range(len(chunks))
        ]
        self._client.insert(collection_name=self._collection, data=rows)
        return len(rows)

    def touch_last_checked(self, source_url: str) -> None:
        """Mark an unchanged document as checked without rewriting its chunks."""
        rows = self._client.query(
            collection_name=self._collection,
            filter=f'source_url == "{source_url}"',
            output_fields=[
                "id",
                "vector",
                "text",
                "source_url",
                "title",
                "topic",
                "act_section",
                "content_hash",
                "source_type",
                "skill",
                "domain",
                "first_seen",
                "last_updated",
            ],
        )
        if not rows:
            return
        now = int(time.time())
        for row in rows:
            row["last_checked"] = now
        self._client.upsert(collection_name=self._collection, data=rows)
