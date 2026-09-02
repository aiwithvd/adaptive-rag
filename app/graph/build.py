"""Assemble and compile the LangGraph state graph."""

from __future__ import annotations

import functools
import logging
import time

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from app.graph.nodes import RagNodes, route_after_grade, route_reflect
from app.graph.state import GraphState
from app.services.milvus_store import MilvusStore
from app.services.reranker import Reranker
from app.services.websearch import WebSearchService
from app.skills.registry import SkillRegistry

logger = logging.getLogger(__name__)


def _timed(name, fn):
    """Wrap a node coroutine to log and stream its wall-clock duration.

    Makes the per-node cost visible (reranker vs each LLM call vs embedding) so
    latency can be diagnosed without changing the pipeline.
    """

    @functools.wraps(fn)
    async def wrapper(state):
        start = time.perf_counter()
        try:
            return await fn(state)
        finally:
            elapsed_ms = round((time.perf_counter() - start) * 1000)
            logger.info("node=%s elapsed_ms=%d", name, elapsed_ms)
            try:
                get_stream_writer()(
                    {"type": "timing", "node": name, "elapsed_ms": elapsed_ms}
                )
            except Exception:  # noqa: BLE001 - timing events are non-essential
                pass

    return wrapper


def build_graph(
    store: MilvusStore,
    reranker: Reranker,
    web: WebSearchService,
    checkpointer,
    registry: SkillRegistry,
):
    """Build the toggle-driven hybrid RAG graph and compile it."""
    nodes = RagNodes(store, reranker, web, registry)
    graph = StateGraph(GraphState)

    graph.add_node("contextualize", _timed("contextualize", nodes.contextualize))
    graph.add_node("retrieve_vector", _timed("retrieve_vector", nodes.retrieve_vector))
    graph.add_node("rerank_vector", _timed("rerank_vector", nodes.rerank_vector))
    graph.add_node("grade_documents", _timed("grade_documents", nodes.grade_documents))
    graph.add_node("web_search_node", _timed("web_search_node", nodes.web_search))
    graph.add_node("build_context", _timed("build_context", nodes.build_context))
    graph.add_node("generate", _timed("generate", nodes.generate))
    graph.add_node("reflect", _timed("reflect", nodes.reflect))
    graph.add_node("prepare_regen", _timed("prepare_regen", nodes.prepare_regen))
    graph.add_node("rewrite_query", _timed("rewrite_query", nodes.rewrite_query))
    graph.add_node("give_up", _timed("give_up", nodes.give_up))
    graph.add_node("finalize", _timed("finalize", nodes.finalize))

    graph.add_edge(START, "contextualize")
    graph.add_edge("contextualize", "retrieve_vector")
    graph.add_edge("retrieve_vector", "rerank_vector")
    graph.add_edge("rerank_vector", "grade_documents")

    graph.add_conditional_edges(
        "grade_documents",
        route_after_grade,
        {
            "web_search": "web_search_node",
            "build_context": "build_context",
            "rewrite_query": "rewrite_query",
            "give_up": "give_up",
        },
    )

    graph.add_edge("web_search_node", "build_context")
    graph.add_edge("build_context", "generate")
    graph.add_edge("generate", "reflect")

    graph.add_conditional_edges(
        "reflect",
        route_reflect,
        {
            "prepare_regen": "prepare_regen",
            "rewrite_query": "rewrite_query",
            "finalize": "finalize",
        },
    )

    graph.add_edge("prepare_regen", "generate")
    graph.add_edge("rewrite_query", "retrieve_vector")
    graph.add_edge("give_up", "finalize")
    graph.add_edge("finalize", END)

    return graph.compile(checkpointer=checkpointer)
