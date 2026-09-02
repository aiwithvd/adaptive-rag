"""Conversation history endpoints.

Conversations are persisted by the LangGraph SQLite checkpointer (one thread per
``thread_id``; skill runs use a ``baseid::skill`` thread). LangGraph exposes
``aget_tuple`` for a single thread but no "list all threads", so the list endpoint
reads distinct ``thread_id``s straight from the checkpoint table, then pulls each
thread's latest checkpoint for its title, timestamp and turn count.
"""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request
from langchain_core.messages import AIMessage, HumanMessage

from app.api.models import (
    ConversationBucket,
    ConversationDetail,
    ConversationListResponse,
    ConversationMessage,
    ConversationSummary,
)
from app.config import get_settings

router = APIRouter()

_TITLE_MAX = 120

# Time buckets, newest first. Each entry: (label, max_age_days or None for "older").
_BUCKETS: list[tuple[str, int | None]] = [
    ("Today", 0),
    ("Yesterday", 1),
    ("Previous 7 Days", 7),
    ("Previous 30 Days", 30),
    ("Older", None),
]


def _split_thread(thread_id: str) -> tuple[str, str | None]:
    """Return ``(base_thread_id, skill)`` from a stored thread key."""
    base, sep, skill = thread_id.partition("::")
    return base, (skill or None) if sep else None


def _first_user_question(messages: list) -> str:
    for m in messages:
        if isinstance(m, HumanMessage):
            text = (m.content or "").strip()
            return text[:_TITLE_MAX] if text else "(empty)"
    return "(no question)"


def _distinct_thread_ids(db_path: str) -> list[str]:
    """Distinct thread_ids from the checkpoint table (read-only, sync)."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT DISTINCT thread_id FROM checkpoints").fetchall()
    finally:
        conn.close()
    return [r[0] for r in rows]


def _bucket_for(last_activity: datetime, now: datetime) -> str:
    age_days = (now.date() - last_activity.date()).days
    for label, max_age in _BUCKETS:
        if max_age is None:
            return label
        if age_days <= max_age:
            return label
    return "Older"


async def _summary(checkpointer, thread_id: str) -> ConversationSummary | None:
    """Build a summary for one thread from its latest checkpoint."""
    cfg = {"configurable": {"thread_id": thread_id}}
    tup = await checkpointer.aget_tuple(cfg)
    if tup is None:
        return None
    ck = tup.checkpoint
    messages = ck.get("channel_values", {}).get("messages", []) or []
    base, skill = _split_thread(thread_id)
    skill = ck.get("channel_values", {}).get("skill") or skill
    user_turns = sum(1 for m in messages if isinstance(m, HumanMessage))
    return ConversationSummary(
        thread_id=thread_id,
        base_thread_id=base,
        skill=skill,
        title=_first_user_question(messages),
        turn_count=user_turns,
        last_activity=ck.get("ts", ""),
    )


@router.get("/conversations", response_model=ConversationListResponse)
async def list_conversations(request: Request) -> ConversationListResponse:
    runtime = request.app.state.runtime
    checkpointer = runtime.graph.checkpointer
    db_path = get_settings().sqlite_checkpoint_path

    thread_ids = await asyncio.to_thread(_distinct_thread_ids, db_path)
    summaries = await asyncio.gather(
        *(_summary(checkpointer, tid) for tid in thread_ids)
    )
    summaries = [s for s in summaries if s is not None]
    # Newest first within each bucket.
    summaries.sort(key=lambda s: s.last_activity, reverse=True)

    now = datetime.now(timezone.utc)
    grouped: dict[str, list[ConversationSummary]] = {label: [] for label, _ in _BUCKETS}
    for s in summaries:
        try:
            ts = datetime.fromisoformat(s.last_activity)
        except ValueError:
            grouped["Older"].append(s)
            continue
        grouped[_bucket_for(ts, now)].append(s)

    buckets = [
        ConversationBucket(bucket=label, conversations=grouped[label])
        for label, _ in _BUCKETS
        if grouped[label]
    ]
    return ConversationListResponse(buckets=buckets)


@router.get("/conversations/{thread_id:path}", response_model=ConversationDetail)
async def get_conversation(request: Request, thread_id: str) -> ConversationDetail:
    runtime = request.app.state.runtime
    checkpointer = runtime.graph.checkpointer

    cfg = {"configurable": {"thread_id": thread_id}}
    tup = await checkpointer.aget_tuple(cfg)
    if tup is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    ck = tup.checkpoint
    cv = ck.get("channel_values", {})
    raw_messages = cv.get("messages", []) or []
    base, skill = _split_thread(thread_id)
    skill = cv.get("skill") or skill

    messages = [
        ConversationMessage(
            role="assistant" if isinstance(m, AIMessage) else "user",
            content=m.content or "",
        )
        for m in raw_messages
        if isinstance(m, (HumanMessage, AIMessage))
    ]

    return ConversationDetail(
        thread_id=thread_id,
        base_thread_id=base,
        skill=skill,
        title=_first_user_question(raw_messages),
        last_activity=ck.get("ts", ""),
        messages=messages,
        latest_sources=cv.get("sources", []) or [],
    )
