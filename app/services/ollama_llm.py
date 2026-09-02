"""Chat LLM (Ollama or OpenRouter) and embeddings.

Embeddings always run on Ollama (host Mac, Metal GPU) over ``OLLAMA_BASE_URL``
so they stay local and match what was used at ingestion. The chat model is
pluggable via ``LLM_PROVIDER``:

* ``ollama``     - local ``ChatOllama`` (default).
* ``openrouter`` - hosted, OpenAI-compatible ``ChatOpenAI`` pointed at
  OpenRouter. Note the free tier caps (50/day, 20/min); each query makes
  several LLM calls.
"""

from __future__ import annotations

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_ollama import ChatOllama, OllamaEmbeddings

from app.config import get_settings


def build_chat_llm(*, temperature: float = 0.0, streaming: bool = False) -> BaseChatModel:
    """Return a chat model for the configured provider.

    Grading nodes use ``temperature=0`` for deterministic binary verdicts; the
    generation node enables ``streaming`` so tokens can be surfaced over SSE.
    """
    settings = get_settings()

    if settings.llm_provider == "openrouter":
        # Imported lazily so the dependency is only needed when selected.
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=settings.openrouter_model,
            base_url=settings.openrouter_base_url,
            api_key=settings.openrouter_api_key,
            temperature=temperature,
            streaming=streaming,
        )

    return ChatOllama(
        model=settings.llm_model,
        base_url=settings.ollama_base_url,
        temperature=temperature,
        streaming=streaming,
    )


def build_eval_llm(*, temperature: float = 0.0) -> BaseChatModel:
    """Return the LLM used as the DeepEval judge.

    Decoupled from the graph model: ``EVAL_PROVIDER`` / ``EVAL_MODEL`` fall back
    to the graph provider/model when blank, so the judge can run on a different
    (e.g. stronger, or local to dodge rate limits) model than the app.
    """
    settings = get_settings()
    provider = settings.eval_provider or settings.llm_provider

    if provider == "openrouter":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=settings.eval_model or settings.openrouter_model,
            base_url=settings.openrouter_base_url,
            api_key=settings.openrouter_api_key,
            temperature=temperature,
        )

    return ChatOllama(
        model=settings.eval_model or settings.llm_model,
        base_url=settings.ollama_base_url,
        temperature=temperature,
    )


def build_embeddings() -> OllamaEmbeddings:
    """Return the embedding client (must match the model used at ingestion)."""
    settings = get_settings()
    return OllamaEmbeddings(
        model=settings.embed_model,
        base_url=settings.ollama_base_url,
    )
