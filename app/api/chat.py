"""Streaming chat endpoint (SSE) and health check.

The endpoint streams these kinds of Server-Sent Events:

* ``thread``  - the conversation thread id (generated when the client omits one).
* ``status``  - pipeline progress (retrieving, grading, web_searching, ...).
* ``sources`` - the citation map ([[n]] -> source url) emitted before tokens.
* ``token``   - answer tokens from the *final* generation node.
* ``done``    - terminal event with the full answer, sources and metadata.

A ``regenerating`` status (stage) tells the client to discard tokens buffered
so far, because the previous draft failed the groundedness check.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid

from fastapi import APIRouter, HTTPException, Request
from langchain_core.messages import HumanMessage
from sse_starlette.sse import EventSourceResponse

from app.api.models import ChatRequest
from app.config import get_settings
from app.services.tracing import attach_citations, make_chat_handler

router = APIRouter()
logger = logging.getLogger(__name__)

# Keep references to fire-and-forget eval tasks so they aren't garbage-collected.
_eval_tasks: set[asyncio.Task] = set()


def _resolve_skill(payload: ChatRequest) -> tuple[str | None, str]:
    """Return (skill_slug, question) from an explicit field or a leading /slug.

    The explicit ``skill`` field wins; otherwise a leading ``/slug`` token is
    parsed off the question and stripped. Returns ``(None, question)`` when no
    skill is requested.
    """
    question = payload.question.strip()
    if payload.skill:
        return payload.skill, question
    if question.startswith("/"):
        head, _, rest = question[1:].partition(" ")
        slug = head.strip()
        if slug:
            return slug, rest.strip() or rest
    return None, question


async def _within_rate_limit(runtime, identifier: str) -> bool:
    """Rate-limit check that fails open if Redis is unreachable.

    Losing the limiter for a moment is better than turning a Redis blip into
    a 500 for every chat request; the outage is logged so it is not silent.
    """
    try:
        return await runtime.cache.check_rate_limit(identifier)
    except Exception:  # noqa: BLE001 - a cache outage must not take down /chat
        logger.warning("rate limiter unavailable, allowing request", exc_info=True)
        return True


@router.get("/health")
async def health(request: Request) -> dict:
    runtime = request.app.state.runtime
    redis_ok = False
    try:
        redis_ok = await runtime.cache.ping()
    except Exception:  # noqa: BLE001
        redis_ok = False
    return {
        "status": "ok",
        "redis": redis_ok,
        "milvus_rows": runtime.store.count(),
    }


@router.post("/chat")
async def chat(request: Request, payload: ChatRequest) -> EventSourceResponse:
    runtime = request.app.state.runtime

    # A thread_id is optional: when the client omits it, start a fresh
    # conversation with a generated id and hand it back so follow-ups can reuse it.
    thread_id = payload.thread_id or uuid.uuid4().hex

    # Key the budget on the client alone. thread_id is client-supplied, so
    # including it would let a caller reset the counter with every request.
    identifier = request.client.host if request.client else "unknown"
    if not await _within_rate_limit(runtime, identifier):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    skill, question = _resolve_skill(payload)
    if skill is not None and runtime.skills.get(skill) is None:
        raise HTTPException(status_code=400, detail=f"Unknown skill: {skill}")
    if not question:
        raise HTTPException(status_code=400, detail="Empty question")

    # Isolate a skill run's context from the plain chat thread.
    effective_thread = f"{thread_id}::{skill}" if skill else thread_id
    config = {"configurable": {"thread_id": effective_thread}}

    # Attach a Langfuse callback (no-op when tracing is disabled). LangGraph
    # propagates it to every node and nested LLM call -> full nested trace.
    handler = make_chat_handler(thread_id, skill, payload.web_search)
    if handler is not None:
        config["callbacks"] = [handler]

    inputs = {
        "messages": [HumanMessage(content=question)],
        "original_question": question,
        "web_search": payload.web_search,
        "skill": skill,
    }

    async def event_stream():
        graph = runtime.graph
        # Announce the thread id first so a client that didn't supply one can
        # capture it before any tokens arrive.
        yield {"event": "thread", "data": json.dumps({"thread_id": thread_id})}
        async for mode, chunk in graph.astream(
            inputs, config=config, stream_mode=["messages", "custom"]
        ):
            if mode == "messages":
                message_chunk, metadata = chunk
                if metadata.get("langgraph_node") == "generate":
                    text = message_chunk.content
                    if text:
                        yield {"event": "token", "data": text}
            elif mode == "custom":
                # The citation map is emitted on the same custom channel; route
                # it to its own event so the frontend can resolve [[n]] markers
                # before tokens arrive.
                event = "sources" if chunk.get("type") == "sources" else "status"
                yield {"event": event, "data": json.dumps(chunk)}

        # Terminal event: read the final persisted state for this thread.
        snapshot = await graph.aget_state(config)
        values = snapshot.values
        answer = values.get("generation", "")
        # ids actually cited in the answer, so the frontend can show only-cited
        # sources under the answer and the rest as "all sources".
        cited_ids = sorted({int(n) for n in re.findall(r"\[\[(\d+)\]\]", answer)})
        sources = values.get("sources", [])
        web_search_used = values.get("web_searched", False)
        yield {
            "event": "done",
            "data": json.dumps(
                {
                    "answer": answer,
                    "sources": sources,
                    "cited_ids": cited_ids,
                    "web_search_used": web_search_used,
                    "skill": skill,
                    "thread_id": thread_id,
                }
            ),
        }

        # Record the citation map on this request's trace (no-op when tracing off).
        attach_citations(
            handler,
            answer=answer,
            sources=sources,
            cited_ids=cited_ids,
            web_search_used=web_search_used,
        )

        # Fire-and-forget scoring after the stream closes (never blocks the
        # user). Scores attach to this request's Langfuse trace when tracing is on.
        if get_settings().eval_enabled:
            _schedule_scoring(handler, question, answer, values.get("context", ""))

    return EventSourceResponse(event_stream())


def _schedule_scoring(handler, question: str, answer: str, context: str) -> None:
    """Spawn the async GEval scoring task (guarded; imports DeepEval lazily)."""
    try:
        from app.services.evaluation import evaluate_and_score

        trace_id = handler.get_trace_id() if handler is not None else None
        # build_context joins source-labelled chunks with this separator.
        chunks = [c.strip() for c in context.split("\n\n---\n\n") if c.strip()]
        task = asyncio.create_task(
            evaluate_and_score(trace_id, question, answer, chunks)
        )
        _eval_tasks.add(task)
        task.add_done_callback(_eval_tasks.discard)
    except Exception:  # noqa: BLE001 - scoring scheduling must never break the response
        logger.exception("failed to schedule scoring")
