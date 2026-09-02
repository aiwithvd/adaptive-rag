"""Graph state for the toggle-driven hybrid RAG pipeline."""

from __future__ import annotations

from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class Document(TypedDict):
    text: str
    source_url: str
    title: str
    source_type: str  # "vector" | "web"


class GraphState(TypedDict, total=False):
    # Conversation history, persisted per thread_id by the checkpointer.
    messages: Annotated[list[AnyMessage], add_messages]

    # The user's request for this turn.
    original_question: str
    question: str  # working question (history-condensed, possibly rewritten)
    web_search: bool

    # Active skill (None = generic path) and its derived web behaviour.
    skill: str | None
    web_mode: str  # "alongside" (base) | "fallback" (skills): web only if vector fails
    web_searched: bool  # guard so the fallback branch runs at most once

    # Retrieval pools.
    vector_docs: list[Document]
    web_docs: list[Document]
    context: str
    # Citation map built by build_context. Each entry:
    #   {id, source_type, title, url, highlight_url, quote}
    # where ``id`` matches the [[n]] markers the LLM emits in ``generation`` and
    # ``highlight_url`` is a Text Fragment URL that highlights the chunk on the page.
    sources: list[dict]

    # Generation + verdicts.
    generation: str
    relevant: bool
    grounded: bool
    answered: bool

    # Loop counters (hard caps enforced in the routing functions).
    rewrite_count: int
    regen_count: int
