"""Prompts and a robust yes/no parser for the self-reflection graders.

The local model is small, so every grader prompt forces a single-word answer and
the parser falls back to a *safe* default when the output is ambiguous. The
defaults favour making progress over spinning the loops (which are capped):
keep documents, treat generations as grounded, treat answers as sufficient.
"""

from __future__ import annotations

NOT_IN_KB_MESSAGE = (
    "I don't have enough information in the knowledge base to answer this "
    "question reliably. Try rephrasing it, or enable web search to consult the "
    "configured official sources."
)


def parse_yes_no(text: str, *, default: bool) -> bool:
    """Parse a binary grader response; return ``default`` if unclear."""
    cleaned = (text or "").strip().lower()
    if cleaned.startswith("yes") or cleaned == "y":
        return True
    if cleaned.startswith("no") or cleaned == "n":
        return False
    if "yes" in cleaned and "no" not in cleaned:
        return True
    if "no" in cleaned and "yes" not in cleaned:
        return False
    return default


CONTEXTUALIZE_SYSTEM = (
    "Given a chat history and the latest user question, rewrite the question so "
    "it is fully self-contained and understandable without the history. Resolve "
    "pronouns and references. Do NOT answer it. If it is already standalone, "
    "return it unchanged. Return only the rewritten question."
)

RELEVANCE_SYSTEM = (
    "You grade whether a retrieved document is relevant to a user question about "
    "a regulated finance or legal topic. A document is relevant if it contains keywords or "
    "concepts that could help answer the question. Answer with exactly one word: "
    "'yes' or 'no'."
)


def relevance_user(question: str, document: str) -> str:
    return f"Question:\n{question}\n\nDocument:\n{document}\n\nRelevant? (yes/no)"


GENERATION_SYSTEM = (
    "You are a research assistant for a regulated finance and legal practice. Answer the "
    "question using ONLY the provided context. The context is labelled by source "
    "([REFERENCE] = curated practitioner summaries, [VECTOR] = ingested official-source "
    "pages, [WEB] = live official sites). Be precise and cite the relevant act "
    "sections where present. If the context does not contain the answer, say so "
    "plainly. Do not invent legislation."
)


def generation_user(question: str, context: str) -> str:
    return (
        f"Context:\n{context}\n\nQuestion: {question}\n\n"
        "Write the answer. IMPORTANT: every context block above is tagged with a "
        "bracketed id like [[1]]. After each sentence that uses information from a "
        "block, append that block's marker (e.g. [[1]] or [[1]][[2]]). Use only "
        "ids shown above. Do not write any URLs.\n\nAnswer:"
    )


# Appended to the active system prompt (generic OR skill) so every answer carries
# inline citations the frontend can map back to source URLs.
CITATION_INSTRUCTIONS = (
    "Citations: each context block starts with a numeric id in double brackets, "
    "e.g. [[1]], [[2]]. After every sentence or claim, append the id(s) of the "
    "block(s) it came from, like this: 'A complying loan needs a written "
    "agreement.[[1]]'. Cite multiple sources by stacking them: [[1]][[3]]. Use "
    "ONLY ids that appear in the context, and never invent an id. Do not list the "
    "URLs yourself — only the [[id]] markers."
)


GROUNDEDNESS_SYSTEM = (
    "You check whether an answer is grounded in the given context — i.e. every "
    "claim is supported by the context and nothing is fabricated. Answer with "
    "exactly one word: 'yes' (grounded) or 'no' (not grounded)."
)


def groundedness_user(context: str, answer: str) -> str:
    return f"Context:\n{context}\n\nAnswer:\n{answer}\n\nIs the answer grounded? (yes/no)"


ANSWER_QUALITY_SYSTEM = (
    "You check whether an answer actually addresses the user's question. Answer "
    "with exactly one word: 'yes' (it addresses the question) or 'no'."
)


def answer_quality_user(question: str, answer: str) -> str:
    return f"Question:\n{question}\n\nAnswer:\n{answer}\n\nDoes it address the question? (yes/no)"


REWRITE_SYSTEM = (
    "Rewrite the user's question to improve document retrieval from a vector "
    "store of finance and legal material. Produce a clearer, keyword-rich "
    "standalone question. Return only the rewritten question."
)


def rewrite_user(question: str) -> str:
    return f"Original question:\n{question}\n\nImproved question:"
