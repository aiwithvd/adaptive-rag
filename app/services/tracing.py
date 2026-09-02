"""Langfuse tracing helpers (graceful, opt-in).

Tracing is active only when all three Langfuse settings are present, so the app
runs unchanged when Langfuse isn't configured. The Langfuse SDK (v2) imports are
done lazily inside the helpers so the dependency is only touched when enabled.
"""

from __future__ import annotations

import logging

from app.config import get_settings

logger = logging.getLogger(__name__)


def tracing_enabled() -> bool:
    s = get_settings()
    return bool(s.langfuse_public_key and s.langfuse_secret_key and s.langfuse_host)


def make_chat_handler(thread_id: str, skill: str | None, web_search: bool):
    """Per-request LangChain callback handler, or None when tracing is off.

    Attaching this to the graph run config makes LangGraph propagate it to every
    node and nested LLM call, producing the full nested trace.
    """
    if not tracing_enabled():
        return None
    try:
        from langfuse.callback import CallbackHandler

        s = get_settings()
        return CallbackHandler(
            public_key=s.langfuse_public_key,
            secret_key=s.langfuse_secret_key,
            host=s.langfuse_host,
            session_id=thread_id,
            trace_name=f"chat:{skill or 'generic'}",
            tags=[skill or "generic", f"web:{'on' if web_search else 'off'}"],
        )
    except Exception:  # noqa: BLE001 - tracing must never break the request
        logger.exception("failed to build langfuse handler")
        return None


def attach_citations(
    handler,
    *,
    answer: str,
    sources: list[dict],
    cited_ids: list[int],
    web_search_used: bool,
) -> None:
    """Record the final answer + citation map on this request's trace.

    The ``done`` payload is assembled in the API endpoint, outside the graph run,
    so the callback handler never captures it. This pushes that data onto the same
    trace (by id) as output + metadata, mirroring how GEval scores are attached.
    No-op when tracing is off or the trace id can't be resolved; never raises.
    """
    if handler is None:
        return
    try:
        trace_id = handler.get_trace_id()
        client = langfuse_client()
        if not trace_id or client is None:
            return
        client.trace(
            id=trace_id,
            output=answer,
            metadata={
                "sources": sources,
                "cited_ids": cited_ids,
                "web_search_used": web_search_used,
            },
        )
    except Exception:  # noqa: BLE001 - tracing must never break the request
        logger.exception("failed to attach citations to trace")


def langfuse_client():
    """Shared Langfuse client (for scores / ingest traces), or None when off."""
    if not tracing_enabled():
        return None
    try:
        from langfuse import Langfuse

        s = get_settings()
        return Langfuse(
            public_key=s.langfuse_public_key,
            secret_key=s.langfuse_secret_key,
            host=s.langfuse_host,
        )
    except Exception:  # noqa: BLE001
        logger.exception("failed to build langfuse client")
        return None
