"""FastAPI application: lifespan wiring + routers.

Heavy, long-lived dependencies (the reranker model, Milvus connection, Redis
client, SQLite checkpointer and the compiled graph) are created once during
startup and stored on ``app.state.runtime``.
"""

from __future__ import annotations

import logging
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from app.api import admin, chat, conversations, skills
from app.config import get_settings
from app.graph.build import build_graph
from app.services.cache import CacheService
from app.services.milvus_store import MilvusStore
from app.services.reranker import Reranker
from app.services.websearch import WebSearchService
from app.skills.registry import SkillRegistry

logger = logging.getLogger(__name__)


@dataclass
class Runtime:
    store: MilvusStore
    reranker: Reranker
    web: WebSearchService
    cache: CacheService
    graph: object
    skills: SkillRegistry


@asynccontextmanager
async def build_runtime():
    """Construct the heavy, long-lived runtime (reranker, Milvus, cache, graph).

    Shared by the FastAPI lifespan and the offline eval harness
    (``app.eval.offline``) so both wire the graph identically. Cleans up the
    cache and checkpointer on exit.
    """
    settings = get_settings()

    async with AsyncExitStack() as stack:
        logger.info("loading reranker model: %s", settings.rerank_model)
        reranker = Reranker.load()

        logger.info("connecting to milvus: %s", settings.milvus_uri)
        store = MilvusStore.connect()

        cache = CacheService.from_url(settings.redis_url)
        stack.push_async_callback(cache.close)

        web = WebSearchService(cache=cache)

        registry = SkillRegistry.load()
        logger.info("loaded %d skill(s): %s", len(registry.names()), registry.names())

        checkpoint_path = settings.sqlite_checkpoint_path
        Path(checkpoint_path).parent.mkdir(parents=True, exist_ok=True)
        checkpointer = await stack.enter_async_context(
            AsyncSqliteSaver.from_conn_string(checkpoint_path)
        )

        graph = build_graph(store, reranker, web, checkpointer, registry)

        yield Runtime(
            store=store,
            reranker=reranker,
            web=web,
            cache=cache,
            graph=graph,
            skills=registry,
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)

    async with build_runtime() as runtime:
        app.state.runtime = runtime
        logger.info("startup complete")
        yield


def create_app() -> FastAPI:
    app = FastAPI(title="Adaptive RAG", version="0.1.0", lifespan=lifespan)
    app.include_router(chat.router, prefix="/api/v1")
    app.include_router(skills.router, prefix="/api/v1")
    app.include_router(admin.router, prefix="/api/v1")
    app.include_router(conversations.router, prefix="/api/v1")

    # Serve the inline-citations demo page at "/". Mounted after the API routers
    # so "/api/v1/*" keeps priority. html=True serves index.html for "/".
    static_dir = Path(__file__).parent / "static"
    if static_dir.is_dir():
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="static")
    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=False)
