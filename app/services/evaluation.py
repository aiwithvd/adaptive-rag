"""RAG/answer evaluation with DeepEval, wired to Langfuse scores.

Two paths share the same judge, metrics and scoring loop:

* **Live** (``evaluate_and_score``) runs *after* the response has streamed
  (fire-and-forget), so it never adds request latency. It uses referenceless
  metrics only, since a live request has no ground-truth answer:
  ``geval_retrieval``, ``geval_answer`` and (optional) ``contextual_relevancy``.
* **Offline** (``app.eval.offline``) runs against a curated golden dataset that
  *does* carry an ``expected_output``, so it can additionally score
  ``contextual_recall`` and ``contextual_precision`` (both require a reference).

Everything is lazily imported and guarded: a missing/broken DeepEval install or a
judge failure can never affect the chat response.
"""

from __future__ import annotations

import asyncio
import logging
import time

from app.config import get_settings
from app.services.ollama_llm import build_eval_llm

logger = logging.getLogger(__name__)

# Contextual metrics fan out many parallel judge calls, so transient provider
# errors (e.g. OpenRouter "Provider returned error" 504s, which arrive as a
# 200-with-error-body that langchain's max_retries won't catch) are likely. A
# small in-judge retry absorbs them so one blip doesn't fail a whole metric.
_JUDGE_RETRIES = 2
_JUDGE_BACKOFF = 1.5


def build_judge():
    """Wrap the eval LangChain model as a DeepEval model."""
    from deepeval.models.base_model import DeepEvalBaseLLM

    class _LangchainJudge(DeepEvalBaseLLM):
        def __init__(self, llm) -> None:
            self._llm = llm

        def load_model(self):
            return self._llm

        # NB: these deliberately take no ``schema`` kwarg. DeepEval first tries
        # ``generate(prompt, schema=...)`` for native structured output; raising
        # TypeError makes it fall back to plain-string generation + its own JSON
        # parsing, which works across providers (incl. OpenRouter free models
        # that lack reliable function-calling/structured-output support).
        def generate(self, prompt: str) -> str:
            for attempt in range(_JUDGE_RETRIES + 1):
                try:
                    return self._llm.invoke(prompt).content
                except Exception:  # noqa: BLE001 - retry transient provider errors
                    if attempt == _JUDGE_RETRIES:
                        raise
                    time.sleep(_JUDGE_BACKOFF * (attempt + 1))

        async def a_generate(self, prompt: str) -> str:
            for attempt in range(_JUDGE_RETRIES + 1):
                try:
                    resp = await self._llm.ainvoke(prompt)
                    return resp.content
                except Exception:  # noqa: BLE001 - retry transient provider errors
                    if attempt == _JUDGE_RETRIES:
                        raise
                    await asyncio.sleep(_JUDGE_BACKOFF * (attempt + 1))

        def get_model_name(self) -> str:
            return "adaptive-rag-eval-judge"

    return _LangchainJudge(build_eval_llm())


def _geval_metrics(judge):
    """The two referenceless GEval metrics used on every run."""
    from deepeval.metrics import GEval
    from deepeval.test_case import LLMTestCaseParams

    retrieval = GEval(
        name="geval_retrieval",
        criteria=(
            "Given the input question and the retrieval context, judge whether "
            "the retrieved context is relevant to the question and sufficient to "
            "answer it. Penalise irrelevant or missing information."
        ),
        evaluation_params=[
            LLMTestCaseParams.INPUT,
            LLMTestCaseParams.RETRIEVAL_CONTEXT,
        ],
        model=judge,
    )
    answer = GEval(
        name="geval_answer",
        criteria=(
            "Judge whether the actual output correctly and completely answers the "
            "input question and is faithful to the retrieval context, making no "
            "claims unsupported by that context."
        ),
        evaluation_params=[
            LLMTestCaseParams.INPUT,
            LLMTestCaseParams.ACTUAL_OUTPUT,
            LLMTestCaseParams.RETRIEVAL_CONTEXT,
        ],
        model=judge,
    )
    return [retrieval, answer]


def live_metrics(judge):
    """Referenceless metrics for the per-request path.

    ``contextual_relevancy`` adds judge LLM calls, so it's gated by a flag to
    stay within rate limits on metered providers.
    """
    metrics = _geval_metrics(judge)
    if get_settings().eval_contextual_relevancy:
        from deepeval.metrics import ContextualRelevancyMetric

        relevancy = ContextualRelevancyMetric(
            threshold=0.5, model=judge, include_reason=True, async_mode=True
        )
        metrics.append(relevancy)
    return metrics


def offline_metrics(judge):
    """All retrieval metrics for the offline golden-dataset path.

    Adds the two reference-based contextual metrics (recall, precision) on top of
    relevancy and the GEval pair. Recall and precision require ``expected_output``
    on the test case.
    """
    from deepeval.metrics import (
        ContextualPrecisionMetric,
        ContextualRecallMetric,
        ContextualRelevancyMetric,
    )

    recall = ContextualRecallMetric(
        threshold=0.5, model=judge, include_reason=True, async_mode=True
    )
    precision = ContextualPrecisionMetric(
        threshold=0.5, model=judge, include_reason=True, async_mode=True
    )
    relevancy = ContextualRelevancyMetric(
        threshold=0.5, model=judge, include_reason=True, async_mode=True
    )
    return _geval_metrics(judge) + [recall, precision, relevancy]


def _metric_name(metric) -> str:
    """Stable snake_case score name (Langfuse score key).

    GEval carries an explicit ``name`` ("geval_retrieval"); the contextual
    metrics expose a read-only ``__name__`` property ("Contextual Relevancy")
    which we slugify to "contextual_relevancy".
    """
    explicit = getattr(metric, "name", None)
    if explicit:
        return explicit
    display = getattr(metric, "__name__", "metric")
    return display.strip().lower().replace(" ", "_")


async def score_test_case(
    test_case, metrics, *, trace_id: str | None = None, client=None
) -> dict[str, tuple[float | None, str | None]]:
    """Measure each metric on a test case, log it, and push to Langfuse.

    Returns ``{metric_name: (score, reason)}``. A single metric failing never
    aborts the rest. Scores are sent to Langfuse only when both ``client`` and
    ``trace_id`` are provided.
    """
    results: dict[str, tuple[float | None, str | None]] = {}
    for metric in metrics:
        name = _metric_name(metric)
        try:
            await metric.a_measure(test_case)
        except Exception:  # noqa: BLE001 - one metric failing shouldn't kill the rest
            logger.exception("metric %s failed", name)
            continue
        score = metric.score
        reason = getattr(metric, "reason", None)
        logger.info("eval %s score=%s reason=%s", name, score, reason)
        results[name] = (score, reason)
        if client and trace_id and score is not None:
            client.score(trace_id=trace_id, name=name, value=score, comment=reason)
    return results


async def evaluate_and_score(
    trace_id: str | None,
    question: str,
    answer: str,
    retrieval_context: list[str],
) -> None:
    """Live path: run referenceless metrics and push results (best effort)."""
    try:
        from deepeval.test_case import LLMTestCase

        from app.services.tracing import langfuse_client

        judge = build_judge()
        test_case = LLMTestCase(
            input=question,
            actual_output=answer or " ",
            retrieval_context=retrieval_context or [" "],
        )
        client = langfuse_client()
        await score_test_case(
            test_case, live_metrics(judge), trace_id=trace_id, client=client
        )
        if client:
            client.flush()
    except Exception:  # noqa: BLE001 - evaluation must never crash the worker
        logger.exception("evaluation failed")
