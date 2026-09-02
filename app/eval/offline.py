"""Offline RAG evaluation against a golden dataset.

Runs each golden question through the real compiled graph, then scores the run
with DeepEval's retrieval metrics. Because the golden items carry a reference
``expected_output``, this path can compute the reference-based metrics the live
per-request path cannot: ``contextual_recall`` and ``contextual_precision``
(alongside ``contextual_relevancy`` and the two GEval metrics).

Results are printed as a summary table and, when Langfuse is configured, recorded
as a Langfuse **dataset run** (each item's scores attach to its graph trace).

Run inside the api container (it has the deps + service-network access):

    docker compose exec api python -m app.eval.offline
    docker compose exec api python -m app.eval.offline --skill regulatory-research
    docker compose exec api python -m app.eval.offline --limit 2
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from pathlib import Path

import yaml
from langchain_core.messages import HumanMessage

from app.config import get_settings
from app.main import build_runtime
from app.services.evaluation import (
    _metric_name,
    build_judge,
    offline_metrics,
    score_test_case,
)
from app.services.tracing import langfuse_client, make_chat_handler

logger = logging.getLogger(__name__)

GOLDEN_DIR = Path(__file__).parent / "golden"
DATASET_NAME = "adaptive-rag-golden"
CONTEXT_SEP = "\n\n---\n\n"  # how build_context joins chunks (see graph/nodes.py)


def _load_golden(skill: str | None, limit: int | None) -> list[dict]:
    """Load golden items from one skill file or all files in the golden dir."""
    if skill:
        files = [GOLDEN_DIR / f"{skill}.yaml"]
    else:
        files = sorted(GOLDEN_DIR.glob("*.yaml"))
    items: list[dict] = []
    for path in files:
        if not path.exists():
            logger.warning("golden file not found: %s", path)
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        items.extend(data)
    if limit is not None:
        items = items[:limit]
    return items


async def _run_graph(graph, item: dict) -> tuple[str, list[str], str | None]:
    """Invoke the graph for one item; return (answer, context_chunks, trace_id)."""
    skill = item.get("skill")
    question = item["question"].strip()
    web_search = bool(item.get("web_search", False))

    # Unique thread per item so checkpoints don't bleed across runs.
    thread = f"eval-{item['id']}-{int(time.time())}"
    effective_thread = f"{thread}::{skill}" if skill else thread
    config: dict = {"configurable": {"thread_id": effective_thread}}

    handler = make_chat_handler(thread, skill, web_search)
    if handler is not None:
        config["callbacks"] = [handler]

    inputs = {
        "messages": [HumanMessage(content=question)],
        "original_question": question,
        "web_search": web_search,
        "skill": skill,
    }
    values = await graph.ainvoke(inputs, config=config)
    answer = values.get("generation", "")
    context = values.get("context", "")
    chunks = [c.strip() for c in context.split(CONTEXT_SEP) if c.strip()]
    trace_id = handler.get_trace_id() if handler is not None else None
    return answer, chunks, trace_id


def _ensure_dataset(client, items: list[dict]) -> dict:
    """Create the dataset + items (idempotent by id); return id -> item client."""
    try:
        client.create_dataset(name=DATASET_NAME)
    except Exception:  # noqa: BLE001 - already exists is fine
        pass
    for item in items:
        try:
            client.create_dataset_item(
                dataset_name=DATASET_NAME,
                id=item["id"],
                input={"question": item["question"], "skill": item.get("skill")},
                expected_output=item["expected_output"],
            )
        except Exception:  # noqa: BLE001 - upsert best effort
            logger.exception("failed to upsert dataset item %s", item["id"])
    try:
        dataset = client.get_dataset(DATASET_NAME)
        return {di.id: di for di in dataset.items}
    except Exception:  # noqa: BLE001
        logger.exception("failed to load dataset items for linking")
        return {}


def _print_summary(rows: list[tuple[str, dict]], metric_names: list[str]) -> None:
    """Print a per-item table plus per-metric means."""
    if not rows:
        print("\n(no results)")
        return
    name_w = max(len(r[0]) for r in rows + [("item", {})])
    col_w = 22
    header = "item".ljust(name_w) + "".join(n[:col_w].rjust(col_w) for n in metric_names)
    print("\n" + header)
    print("-" * len(header))
    for item_id, scores in rows:
        line = item_id.ljust(name_w)
        for n in metric_names:
            val = scores.get(n, (None,))[0]
            line += ("-" if val is None else f"{val:.2f}").rjust(col_w)
        print(line)
    print("-" * len(header))
    mean_line = "MEAN".ljust(name_w)
    for n in metric_names:
        vals = [s.get(n, (None,))[0] for _, s in rows]
        vals = [v for v in vals if v is not None]
        mean_line += ("-" if not vals else f"{sum(vals)/len(vals):.2f}").rjust(col_w)
    print(mean_line + "\n")


async def run(skill: str | None, limit: int | None) -> None:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)

    items = _load_golden(skill, limit)
    if not items:
        print("No golden items found. Check app/eval/golden/*.yaml")
        return
    print(f"Loaded {len(items)} golden item(s).")

    from deepeval.test_case import LLMTestCase

    judge = build_judge()
    metrics = offline_metrics(judge)
    metric_names = [_metric_name(m) for m in metrics]

    client = langfuse_client()
    run_name = f"offline-{time.strftime('%Y%m%d-%H%M%S')}"
    item_clients = _ensure_dataset(client, items) if client else {}

    rows: list[tuple[str, dict]] = []
    async with build_runtime() as runtime:
        graph = runtime.graph
        for idx, item in enumerate(items, 1):
            print(f"[{idx}/{len(items)}] {item['id']} ...", flush=True)
            try:
                answer, chunks, trace_id = await _run_graph(graph, item)
            except Exception:  # noqa: BLE001 - skip an item that fails to run
                logger.exception("graph run failed for %s", item["id"])
                continue

            test_case = LLMTestCase(
                input=item["question"],
                actual_output=answer or " ",
                expected_output=item["expected_output"],
                retrieval_context=chunks or [" "],
            )
            scores = await score_test_case(
                test_case, metrics, trace_id=trace_id, client=client
            )
            rows.append((item["id"], scores))

            # Group this run's traces under one dataset run in the Langfuse UI.
            di = item_clients.get(item["id"])
            if di is not None and trace_id:
                try:
                    di.link(None, run_name, trace_id=trace_id)
                except Exception:  # noqa: BLE001 - linking is best effort
                    logger.exception("failed to link dataset item %s", item["id"])

    if client:
        client.flush()
        print(f"\nLangfuse dataset run: {run_name} (dataset: {DATASET_NAME})")

    _print_summary(rows, metric_names)


def main() -> None:
    parser = argparse.ArgumentParser(description="offline RAG eval over golden Q&A")
    parser.add_argument("--skill", help="limit to one skill (golden file stem)")
    parser.add_argument("--limit", type=int, help="only run the first N items")
    args = parser.parse_args()
    asyncio.run(run(args.skill, args.limit))


if __name__ == "__main__":
    main()
