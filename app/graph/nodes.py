"""Graph nodes and routing functions for the hybrid RAG pipeline.

Nodes are async so the web-search node can do concurrent I/O and so every node
can emit lightweight status events over the custom stream channel. Routing
functions are pure: they only read state and return the next node name. Loop
counters are incremented in dedicated nodes (``rewrite_query``, ``prepare_regen``)
so the hard caps cannot be bypassed.
"""

from __future__ import annotations

import asyncio

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.config import get_stream_writer

from app.config import get_settings
from app.graph import prompts
from app.services.citations import citation_link
from app.graph.state import Document, GraphState
from app.services.milvus_store import MilvusStore, source_filter
from app.services.ollama_llm import build_chat_llm, build_embeddings
from app.services.reranker import Reranker, RerankCandidate
from app.services.websearch import WebSearchService
from app.skills.registry import SkillRegistry


def _status(stage: str, **extra: object) -> None:
    """Emit a status event on the custom stream channel (best effort)."""
    try:
        get_stream_writer()({"type": "status", "stage": stage, **extra})
    except Exception:  # noqa: BLE001 - status events are non-essential
        pass


class RagNodes:
    def __init__(
        self,
        store: MilvusStore,
        reranker: Reranker,
        web: WebSearchService,
        registry: SkillRegistry,
    ) -> None:
        self._settings = get_settings()
        self._store = store
        self._reranker = reranker
        self._web = web
        self._registry = registry
        self._embeddings = build_embeddings()
        self._llm = build_chat_llm(temperature=0.0, streaming=False)
        self._gen_llm = build_chat_llm(temperature=0.2, streaming=True)

    async def _rerank(
        self, question: str, candidates: list[RerankCandidate], top_k: int
    ) -> list[RerankCandidate]:
        """Run the CPU cross-encoder off the event loop.

        Reranking is synchronous, CPU-bound torch work. Calling it inline would
        stall every other request's token stream for the duration, so it runs
        on a worker thread like the DDG search already does.
        """
        return await asyncio.to_thread(self._reranker.rerank, question, candidates, top_k)

    # ---- Nodes ----
    async def contextualize(self, state: GraphState) -> dict:
        original = state["original_question"]
        skill = self._registry.get(state.get("skill"))
        web_mode = skill.web_mode if skill else self._settings.default_web_mode
        base = {
            "original_question": original,
            "rewrite_count": 0,
            "regen_count": 0,
            "vector_docs": [],
            "web_docs": [],
            "web_mode": web_mode,
            "web_searched": False,
        }
        history = [m for m in state.get("messages", []) if isinstance(m, (HumanMessage, AIMessage))]
        # The latest human message is this turn's question; condense using priors.
        prior = history[:-1]
        if not prior:
            return {**base, "question": original}
        _status("contextualizing")
        convo = "\n".join(
            f"{'User' if isinstance(m, HumanMessage) else 'Assistant'}: {m.content}"
            for m in prior
        )
        resp = await self._llm.ainvoke(
            [
                SystemMessage(content=prompts.CONTEXTUALIZE_SYSTEM),
                HumanMessage(content=f"Chat history:\n{convo}\n\nLatest question:\n{original}"),
            ]
        )
        standalone = (resp.content or original).strip()
        return {**base, "question": standalone or original}

    async def retrieve_vector(self, state: GraphState) -> dict:
        _status("retrieving")
        vector = self._embeddings.embed_query(state["question"])
        skill = self._registry.get(state.get("skill"))
        filter_expr = (
            source_filter(skill.name, skill.vector_sources) if skill else ""
        )
        hits = self._store.search(
            vector, limit=self._settings.vector_candidates, filter_expr=filter_expr
        )
        docs: list[Document] = [
            {
                "text": h["text"],
                "source_url": h["source_url"],
                "title": h["title"],
                "source_type": h.get("source_type", "vector"),
            }
            for h in hits
        ]
        return {"vector_docs": docs}

    async def rerank_vector(self, state: GraphState) -> dict:
        _status("reranking")
        docs = state.get("vector_docs", [])
        if not docs:
            return {"vector_docs": []}
        candidates = [RerankCandidate(text=d["text"], metadata=d) for d in docs]
        ranked = await self._rerank(state["question"], candidates, self._settings.vector_top_n)
        return {"vector_docs": [c.metadata for c in ranked]}

    async def grade_documents(self, state: GraphState) -> dict:
        _status("grading")
        kept: list[Document] = []
        for doc in state.get("vector_docs", []):
            resp = await self._llm.ainvoke(
                [
                    SystemMessage(content=prompts.RELEVANCE_SYSTEM),
                    HumanMessage(
                        content=prompts.relevance_user(state["question"], doc["text"])
                    ),
                ]
            )
            if prompts.parse_yes_no(resp.content, default=True):
                kept.append(doc)
        return {"vector_docs": kept, "relevant": bool(kept)}

    async def web_search(self, state: GraphState) -> dict:
        _status("web_searching")
        skill = self._registry.get(state.get("skill"))
        allowed = skill.web_allowlist if skill else None
        results = await self._web.search(
            state["question"],
            max_results=self._settings.web_results,
            top_fetch=self._settings.web_results,
            allowed_domains=allowed,
        )
        if not results:
            return {"web_docs": [], "web_searched": True}
        candidates = [
            RerankCandidate(
                text=r.text,
                metadata={
                    "text": r.text,
                    "source_url": r.url,
                    "title": r.title,
                    "source_type": "web",
                },
            )
            for r in results
        ]
        ranked = await self._rerank(state["question"], candidates, self._settings.web_top_m)
        return {"web_docs": [c.metadata for c in ranked], "web_searched": True}

    async def build_context(self, state: GraphState) -> dict:
        vector_docs = state.get("vector_docs", [])
        web_docs = state.get("web_docs", [])
        blocks: list[str] = []
        sources: list[dict] = []

        def _add(doc: dict, source_type: str) -> None:
            cite_id = len(sources) + 1  # stable 1-based id, shared with the LLM
            label = source_type.upper()
            blocks.append(f"[[{cite_id}]] {label} — {doc['title']}\n{doc['text']}")
            url = doc["source_url"]
            highlight_url, quote = citation_link(url, doc["text"], source_type)
            sources.append(
                {
                    "id": cite_id,
                    "source_type": source_type,
                    "title": doc["title"],
                    "url": url,
                    "highlight_url": highlight_url,
                    "quote": quote,
                }
            )

        for d in vector_docs:
            _add(d, "reference" if d.get("source_type") == "reference" else "vector")
        for d in web_docs:
            _add(d, "web")

        # Emit the citation map up-front so the frontend can resolve [[n]] markers
        # to URLs as tokens stream in (best effort; ignored when not streaming).
        try:
            get_stream_writer()({"type": "sources", "sources": sources})
        except Exception:  # noqa: BLE001 - streaming side-channel is non-essential
            pass

        return {"context": "\n\n---\n\n".join(blocks), "sources": sources}

    async def generate(self, state: GraphState) -> dict:
        attempt = state.get("regen_count", 0) + 1
        _status("generating", attempt=attempt)
        skill = self._registry.get(state.get("skill"))
        base_system = skill.system_prompt if skill else prompts.GENERATION_SYSTEM
        # Append citation rules to the active prompt so both generic and skill
        # runs emit [[n]] markers without editing each SKILL.md.
        system = f"{base_system}\n\n{prompts.CITATION_INSTRUCTIONS}"
        resp = await self._gen_llm.ainvoke(
            [
                SystemMessage(content=system),
                HumanMessage(
                    content=prompts.generation_user(state["question"], state["context"])
                ),
            ]
        )
        return {"generation": (resp.content or "").strip()}

    async def reflect(self, state: GraphState) -> dict:
        _status("checking")
        grounded_resp = await self._llm.ainvoke(
            [
                SystemMessage(content=prompts.GROUNDEDNESS_SYSTEM),
                HumanMessage(
                    content=prompts.groundedness_user(
                        state["context"], state["generation"]
                    )
                ),
            ]
        )
        grounded = prompts.parse_yes_no(grounded_resp.content, default=True)
        answer_resp = await self._llm.ainvoke(
            [
                SystemMessage(content=prompts.ANSWER_QUALITY_SYSTEM),
                HumanMessage(
                    content=prompts.answer_quality_user(
                        state["question"], state["generation"]
                    )
                ),
            ]
        )
        answered = prompts.parse_yes_no(answer_resp.content, default=True)
        return {"grounded": grounded, "answered": answered}

    async def prepare_regen(self, state: GraphState) -> dict:
        _status("regenerating")
        return {"regen_count": state.get("regen_count", 0) + 1}

    async def rewrite_query(self, state: GraphState) -> dict:
        _status("rewriting")
        resp = await self._llm.ainvoke(
            [
                SystemMessage(content=prompts.REWRITE_SYSTEM),
                HumanMessage(content=prompts.rewrite_user(state["question"])),
            ]
        )
        improved = (resp.content or state["question"]).strip()
        return {
            "question": improved or state["question"],
            "rewrite_count": state.get("rewrite_count", 0) + 1,
        }

    async def give_up(self, state: GraphState) -> dict:
        return {"generation": prompts.NOT_IN_KB_MESSAGE, "sources": []}

    async def finalize(self, state: GraphState) -> dict:
        # Append exactly one AI message per turn so history stays clean.
        return {"messages": [AIMessage(content=state.get("generation", ""))]}


# ---- Routing functions (pure) ----
def route_after_grade(state: GraphState) -> str:
    settings = get_settings()
    web_mode = state.get("web_mode", "alongside")

    if web_mode == "fallback":
        # Skill runs: vector-first. Web (over the skill's credible allowlist) is
        # consulted only when the vector docs can't answer and the toggle is on.
        if state.get("relevant"):
            return "build_context"
        if state.get("web_search") and not state.get("web_searched"):
            return "web_search"
        if state.get("rewrite_count", 0) < settings.max_rewrites:
            return "rewrite_query"
        return "give_up"

    # Base "alongside": when the toggle is on, web runs next to vector every time.
    if state.get("web_search"):
        return "web_search"
    if state.get("relevant"):
        return "build_context"
    if state.get("rewrite_count", 0) < settings.max_rewrites:
        return "rewrite_query"
    return "give_up"


def route_reflect(state: GraphState) -> str:
    settings = get_settings()
    if not state.get("grounded", True) and state.get("regen_count", 0) < settings.max_regen:
        return "prepare_regen"
    if not state.get("answered", True) and state.get("rewrite_count", 0) < settings.max_rewrites:
        return "rewrite_query"
    return "finalize"
