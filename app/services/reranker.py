"""Cross-encoder reranker (BAAI/bge-reranker-v2-m3).

The reranker is the relevance filter for both retrieval pools. It is applied
*separately* to the vector pool and to the web pool, and each pool keeps its own
top-N. The model is loaded once at startup and reused for every request.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.config import get_settings


@dataclass
class RerankCandidate:
    """A document considered for ranking, carrying its source metadata through."""

    text: str
    metadata: dict


class Reranker:
    """Wraps a FlagEmbedding cross-encoder and exposes a simple rerank API."""

    def __init__(self, model_name: str) -> None:
        # Imported lazily so the (heavy) torch import only happens at startup.
        import torch
        from FlagEmbedding import FlagReranker

        # fp16 is a GPU optimisation; on CPU (Docker on Apple Silicon) it is
        # unsupported and slower, so only enable it when CUDA is present.
        self._model = FlagReranker(model_name, use_fp16=torch.cuda.is_available())

    @classmethod
    def load(cls) -> "Reranker":
        return cls(get_settings().rerank_model)

    def rerank(
        self, query: str, candidates: list[RerankCandidate], top_n: int
    ) -> list[RerankCandidate]:
        """Return the ``top_n`` candidates ordered by relevance to ``query``."""
        if not candidates:
            return []
        pairs = [[query, c.text] for c in candidates]
        scores = self._model.compute_score(pairs, normalize=True)
        # compute_score returns a float for a single pair, a list otherwise.
        if not isinstance(scores, list):
            scores = [scores]
        ranked = sorted(zip(scores, candidates), key=lambda x: x[0], reverse=True)
        return [candidate for _, candidate in ranked[:top_n]]
