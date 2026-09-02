"""Export the compiled LangGraph graph (Mermaid, and optionally PNG).

Run inside the API container (needs the langgraph/langchain deps):

    docker-compose exec api python -m scripts.export_graph            # writes docs/langgraph.mmd
    docker-compose exec api python -m scripts.export_graph --png docs/langgraph.png

The graph topology is independent of the live services, so the heavy
dependencies (Milvus store, reranker, web client, checkpointer) are passed as
``None`` — they are only used when the graph *runs*, not when it is compiled or
drawn. PNG rendering uses ``draw_mermaid_png`` which calls the mermaid.ink API
(needs outbound network) unless a local renderer is configured.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.graph.build import build_graph  # noqa: E402
from app.skills.registry import SkillRegistry  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="export the compiled LangGraph graph")
    parser.add_argument("--mmd", default="docs/langgraph.mmd", help="Mermaid output path")
    parser.add_argument("--png", help="optional PNG output path (uses mermaid.ink)")
    args = parser.parse_args()

    registry = SkillRegistry.load()
    compiled = build_graph(
        store=None, reranker=None, web=None, checkpointer=None, registry=registry
    )
    drawable = compiled.get_graph()

    mermaid = drawable.draw_mermaid()
    Path(args.mmd).write_text(mermaid, encoding="utf-8")
    print(mermaid)
    print(f"\n[wrote {args.mmd}]")

    if args.png:
        drawable.draw_mermaid_png(output_file_path=args.png)
        print(f"[wrote {args.png}]")


if __name__ == "__main__":
    main()
