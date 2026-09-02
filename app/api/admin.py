"""Protected admin endpoint to trigger corpus ingestion / refresh on demand."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Header, HTTPException, Request

from app.api.models import IngestResponse
from app.config import get_settings
from app.ingestion.crawler import IngestReport, Ingestor, load_topics

router = APIRouter()


def _merge(into: IngestReport, other: IngestReport) -> None:
    into.added += other.added
    into.updated += other.updated
    into.unchanged += other.unchanged
    into.skipped += other.skipped
    into.chunks_written += other.chunks_written
    into.errors.extend(other.errors)


@router.post("/admin/ingest", response_model=IngestResponse)
async def ingest(
    request: Request,
    skill: str | None = None,
    x_admin_token: str | None = Header(default=None),
) -> IngestResponse:
    settings = get_settings()
    if x_admin_token != settings.admin_token:
        raise HTTPException(status_code=401, detail="Invalid admin token")

    runtime = request.app.state.runtime
    ingestor = Ingestor(runtime.store, runtime.web, runtime.cache)
    total = IngestReport()

    # Optional Langfuse trace around the ingest run (no-op when tracing is off).
    from app.services.tracing import langfuse_client

    client = langfuse_client()
    trace = (
        client.trace(name="ingest", metadata={"skill": skill or "all"})
        if client
        else None
    )

    if skill:
        target = runtime.skills.get(skill)
        if target is None:
            raise HTTPException(status_code=400, detail=f"Unknown skill: {skill}")
        _merge(total, await ingestor.ingest_skill(target))
    else:
        topics_path = Path(__file__).resolve().parents[1] / "ingestion" / "topics.yaml"
        if topics_path.is_file():
            _merge(total, await ingestor.run(load_topics(topics_path)))
        for target in runtime.skills.all():
            _merge(total, await ingestor.ingest_skill(target))

    if trace is not None:
        trace.update(output=total.as_dict())
        client.flush()

    return IngestResponse(row_count=runtime.store.count(), **total.as_dict())
