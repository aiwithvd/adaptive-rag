# Context — Glossary

Canonical terms for this project. This file is a glossary, not a spec — it
defines language, not implementation.

- **Toggle-driven hybrid retrieval** — the system's control flow. Vector search
  always runs. Web search is *additive* and is switched on by a human toggle
  (`web_search` in the request body), never by an LLM router. This is distinct
  from classic "adaptive RAG", where an LLM chooses one route.

- **Allowlist** — the web hosts a run may read from. It is **per run**: the base
  `/chat` path uses the three official hosts configured in `ALLOWED_DOMAINS` (the
  regulator, the legislation register and the case-law database); a **skill** run uses
  that skill's `web_allowlist` (its official subset **plus** its named professional bodies). Always enforced three times: a `site:` filter on the search query, a host
  check on every URL before it is fetched, and a host check on the final URL after redirects.

- **Skill** — a named package under `skills/<name>/`: a `SKILL.md` (YAML frontmatter + a
  markdown body that becomes the run's generation system prompt), a `skill.yaml` (sources,
  allowlist, web mode, ingestion seeds), and an optional `references/` bundle. Invoked as
  `/<slug>` in the question, or via the request's `skill` field.

- **Skill run (sub-agent)** — one execution of the shared graph parametrized by a skill (its
  system prompt, source filter, allowlist, web mode), run on an isolated sub-thread
  (`thread_id::skill`) so its context never mixes with the plain chat thread.

- **Source access** — a skill's declared `vector_sources` (which official domains it may
  retrieve from in the vector store) and `web_allowlist` (its credible web-fallback hosts). A
  skill may use only a subset, e.g. the regulator only.

- **Web-credible fallback** — for skill runs (`web_mode == "fallback"`), web search runs only
  when the vector documents can't answer (graded irrelevant) **and** `web_search` is on. The
  base path keeps `web_mode == "alongside"`, where web runs next to vector whenever the toggle
  is on.

- **Self-reflection** — the four LLM quality gates in the graph: per-document
  relevance grading, groundedness (hallucination) check, answer-quality check
  ("does it address the question?"), and the query-rewrite retry.

- **Loop cap** — the hard limit on retries. Query-rewrite and regeneration are
  each capped (default 1) so the graph always terminates.

- **Refresh** — re-running topic-driven ingestion. For each configured term the
  system searches the allowlist, fetches pages, and uses a content hash to decide
  add / replace / skip.

- **Content hash** — a hash of a page's normalised text. Equal hash means the
  page is unchanged (skip); a different hash means replace its chunks.

- **Source-labelled context** — retrieved chunks tagged `[VECTOR]` (knowledge
  base) or `[WEB]` (official sites) in the generation prompt, so the model and the
  user can tell internal knowledge from live web sources.

- **Thread** — a conversation identified by `thread_id`. State is persisted per
  thread; follow-up questions are condensed against the thread's history into a
  standalone question before retrieval.

- **Trace** — the recorded execution of one request (Langfuse): the nested tree of
  graph nodes and LLM calls with prompts, tokens and latency. Produced by a
  per-request callback; only when the **observability profile** and Langfuse keys
  are active.

- **Observability profile** — the opt-in Docker Compose `profiles: [observability]`
  that runs self-hosted Langfuse (v2) + its Postgres. Off by default; the rest of
  the stack is unchanged whether or not it runs.

- **GEval evaluation** — a referenceless LLM-as-judge score (DeepEval GEval) of a
  completed run. Two metrics: `geval_retrieval` (are the retrieved chunks relevant
  and sufficient?) and `geval_answer` (is the answer correct and faithful to the
  context?). Runs asynchronously after the response and is attached to the trace as
  a score. The judge LLM is decoupled from the graph LLM.
