# Adaptive RAG — Toggle-Driven Hybrid Retrieval

A self-hosted **LangGraph + FastAPI** RAG service for **regulated finance and legal**
research. It answers from a Milvus vector store and, when a frontend toggle is
on, additionally consults a short allowlist of **official sources** (the regulator,
the legislation register and the case-law database for your jurisdiction) and
nothing else.

It is **not** classic "adaptive RAG" (no LLM router choosing a single route).
The control flow is **toggle-driven hybrid retrieval**: vector search always
runs; web search is *added* only when the request says so.

It also supports slash-invocable **[Skills](#skills)** — domain personas (e.g.
`/regulatory-research`, `/retirement-planning`) that run as isolated sub-agents over the
same graph, backed by the vector DB with a per-skill web-credible fallback.

![Architecture](docs/architecture.svg)

---

## How it works

A single request `{ question, thread_id, web_search }` drives one pass through
the LangGraph pipeline:

1. **contextualize** — condense prior turns (by `thread_id`) into a standalone question.
2. **retrieve_vector** — embed the question and ANN-search Milvus (always).
3. **rerank_vector** — cross-encoder rerank the vector pool → top-N.
4. **grade_documents** — per-document relevance grading (LLM, binary).
5. **route**:
   - `web_search=true` → **web_search** node (DDG allowlisted → fetch → extract →
     rerank web pool → top-M), then build context.
   - relevant docs, toggle off → build context.
   - no relevant docs, toggle off → **rewrite & retry once**, else return an honest
     *"not in the knowledge base"* answer (web is **never** auto-enabled).
6. **build_context** — concatenate top-N `[VECTOR]` + top-M `[WEB]`, source-labelled.
7. **generate** — stream the answer (tokens stream from this node only).
8. **reflect** — groundedness (hallucination) + answer-quality checks.
   - not grounded → regenerate once; off-topic → rewrite & re-retrieve once.
9. **finalize** — persist the turn and emit the `done` event with sources.

Both retry loops are **hard-capped** (default 1 each), so the graph always
terminates. See [`CONTEXT.md`](CONTEXT.md) for the glossary.

### Compiled graph

The actual compiled LangGraph topology (nodes and conditional routes from
[`app/graph/build.py`](app/graph/build.py)):

![Compiled LangGraph graph](docs/langgraph.png)

Regenerate the authentic render from the live graph:

```bash
docker-compose exec api python -m scripts.export_graph             # writes docs/langgraph.mmd
docker-compose exec api python -m scripts.export_graph --png docs/langgraph.png
```

---

## Stack

| Concern | Choice |
|---|---|
| API | FastAPI + SSE (`sse-starlette`) |
| Orchestration | LangGraph (SQLite checkpointer, per-`thread_id`) |
| LLM | Ollama `qwen3.5:0.8b` (local) **or** OpenRouter (hosted) — see below |
| Embeddings | Ollama `nomic-embed-text` (768-dim, always local) |
| Reranker | `BAAI/bge-reranker-v2-m3` (FlagEmbedding, in-process, CPU) |
| Vector DB | Milvus (HNSW, COSINE) — browse with Attu on `:3000` |
| Web search | DuckDuckGo (`ddgs`) + `trafilatura` extraction, allowlisted (final URL re-checked after redirects) |
| Cache / limits | Redis (rate limit, web/embed cache, crawl state) |

> The model is intentionally small. For a legal assistant you will likely get
> more reliable graders and answers from `qwen3.5:4b` or `gemma3:4b` — just
> change `LLM_MODEL` in `.env`, no code changes required.

### LLM provider (Ollama or OpenRouter)

The chat model is pluggable via `LLM_PROVIDER`; **embeddings and the reranker
always stay local**.

- `LLM_PROVIDER=ollama` (default) — local `ChatOllama`.
- `LLM_PROVIDER=openrouter` — hosted, OpenAI-compatible. Set `OPENROUTER_API_KEY`
  and `OPENROUTER_MODEL` (e.g. a `…:free` model).

> **OpenRouter free-tier caveat:** free models are capped at ~**50 requests/day,
> 20/minute** (failed calls count). A single skill query makes several LLM calls,
> so the free tier is for light testing only; add credits for real use. The
> provider swap mainly helps the large generation call — the in-container CPU
> reranker and the number of sequential calls are unchanged, so check the
> per-node `elapsed_ms` logs (below) to see where time actually goes.

---

## Prerequisites

- Docker + Docker Compose
- [Ollama](https://ollama.com) running natively on the host (Metal GPU on macOS)

Pull the models (the embedding model is required and not bundled):

```bash
ollama pull qwen3.5:0.8b        # or qwen3.5:4b / gemma3:4b
ollama pull nomic-embed-text
ollama list                     # confirm both are present
```

---

## Setup & run

```bash
cp .env.example .env            # then edit ADMIN_TOKEN at least

docker-compose up -d            # starts Milvus (etcd+minio+standalone), Redis, API
curl http://localhost:8000/api/v1/health
```

`OLLAMA_BASE_URL` defaults to `http://host.docker.internal:11434` so the
containerised API reaches Ollama on the host.

### Ingest the corpus

Topics live in [`app/ingestion/topics.yaml`](app/ingestion/topics.yaml) — each
entry is an act section / topic that drives one allowlisted search. Add your own.

```bash
# In the API container (or any env with deps + network to Milvus/Redis).
# No args = global topics.yaml + every skill (references bundle + per-skill seeds):
docker-compose exec api python -m app.ingestion.run_ingest

# Just one skill:
docker-compose exec api python -m app.ingestion.run_ingest --skill regulatory-research

# Or trigger a refresh over HTTP (optionally ?skill=<slug>):
curl -X POST http://localhost:8000/api/v1/admin/ingest \
  -H "X-Admin-Token: $ADMIN_TOKEN"
```

Re-running is cheap: unchanged pages (same content hash) are skipped; changed
pages are re-embedded and their chunks replaced. Schedule it with cron for
automatic refresh. See [Skills](#skills) for how per-skill sources and seeds work.

### Verify the corpus (Attu)

`docker-compose up` also starts **Attu**, the Milvus admin GUI, at
<http://localhost:3000> (connect to `milvus-standalone:19530`). After ingesting,
open the `knowledge_base` collection and check the rows carry sensible metadata:

- `source_url` — a real official page (long URLs are normal), host on the allowlist
- `domain` — one of your allowlisted hosts, or `reference`
- `skill` — the owning skill (or `general`), `source_type` — `vector` / `reference`
- `title` and non-empty `text`; no obviously wrong or duplicate pages

Ingestion uses the **same** `WebSearchService.search()` path as the skill's live
web search, so what you see here is what a live web fallback would fetch too.

### Diagnosing latency

Every graph node logs its wall-clock time as `node=<name> elapsed_ms=<n>` (and
emits a `timing` SSE event). Watch the API logs during a query to see whether the
CPU reranker or the LLM calls dominate:

```bash
docker-compose logs -f api | grep elapsed_ms
```

---

## API

### `POST /api/v1/chat` → `text/event-stream`

Request body:

```json
{ "question": "What makes an expense deductible?", "thread_id": "t-123", "web_search": false, "skill": null }
```

`skill` is optional: pass a slug (e.g. `"regulatory-research"`) **or** prefix the
question with a leading `/slug` token (e.g. `"/regulatory-research how do the
related-party loan rules work?"`). See [Skills](#skills) below. With no skill, the generic pipeline runs.

Event stream:

| event | data |
|---|---|
| `status` | `{"type":"status","stage":"retrieving"}` … (`grading`, `web_searching`, `generating`, `regenerating`, `checking`) |
| `token` | answer text chunk (final generation only) |
| `done` | `{"answer", "sources":[{source_type,title,url}], "web_search_used", "skill", "thread_id"}` |

Example:

```bash
curl -N -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"question":"What makes a supply taxable for consumption tax?","thread_id":"t-1","web_search":true}'
```

A follow-up on the **same `thread_id`** (e.g. *"and for the 2023 year?"*) is
resolved against the conversation history before retrieval.

### `POST /api/v1/admin/ingest`

Header `X-Admin-Token: <ADMIN_TOKEN>`. Returns the ingest report
(`added/updated/unchanged/skipped/chunks_written/errors/row_count`).

### `GET /api/v1/skills`

Lists installed skills for a frontend "/" menu:

```json
[ { "name": "regulatory-research", "display_name": "Regulatory Research", "description": "…" } ]
```

### `GET /api/v1/health`

Returns service status, Redis connectivity, and the Milvus row count.

---

## Skills

A **skill** layers a domain persona over the same graph. It is slug-invocable
(like Claude Code's `/command`) and runs as an **isolated sub-agent**: the shared
self-reflection graph, parametrized by the skill's system prompt, data sources,
allowlist and web behaviour, on a derived thread `thread_id::skill` so its context
never mixes with the plain chat thread.

Two skills ship in [`skills/`](skills/):

- **`regulatory-research`** — regulator rulings, legislation and case law for a regulated
  finance and legal practice. Ships a curated `references/` bundle that shows the format.
- **`retirement-planning`** — retirement-account contribution, pension and estate strategy.

### Package layout

```
skills/<name>/
  SKILL.md       # YAML frontmatter (name, description) + body = generation system prompt
  skill.yaml     # retrieval + ingestion config
  references/    # optional curated markdown, ingested as source_type=reference
```

`skill.yaml`:

```yaml
name: regulatory-research
display_name: Regulatory Research
description: "short summary for the / menu"
web_mode: fallback                 # fallback (skills) | alongside (base behaviour)
vector_sources: [regulator.example, legislation.example, caselaw.example]   # vector DB filter
web_allowlist:  [regulator.example, legislation.example, caselaw.example,   # web fallback hosts
                 professional-body-one.example, professional-body-two.example]
ingest:
  references: true                 # ingest references/*.md (tagged skill + source_type)
  topics:                          # act/section/topic seeds -> allowlisted crawl
    - {act_section: "Related-party loan rules", topic: "loans from a private company to its owners",
       query: "private company loan to shareholder deemed distribution complying loan"}
```

### Source access (per skill)

Each skill declares **where its knowledge comes from**:

| Skill | Vector sources (knowledge base) | Web-fallback adds |
|---|---|---|
| `regulatory-research` | regulator, legislation, case-law sites | two professional bodies |
| `retirement-planning` | regulator, legislation, case-law sites | + a specialist industry association |

Retrieval is filtered so a skill only sees its own reference docs plus crawled official
pages whose host is in its `vector_sources` — a skill can be regulator-only. The hostnames
in the shipped `skill.yaml` files are placeholders; point them at your jurisdiction's sources.

### Vector-first, web-credible fallback

For skill runs (`web_mode: fallback`), the **vector DB is primary**. The credible
web sources are consulted **only** when the vector documents can't answer *and*
`web_search=true`. (The base `/chat` path keeps `web_mode: alongside`, where web
runs next to vector whenever the toggle is on.)

```bash
# vector-only skill run
curl -N -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"question":"/regulatory-research how do the related-party loan rules work?","thread_id":"t-1","web_search":false}'

# allow the web fallback (professional bodies) when the KB falls short
curl -N -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"question":"latest regulator view on unpaid trust entitlements","thread_id":"t-1","web_search":true,"skill":"regulatory-research"}'
```

### Add a new skill

1. Create `skills/<slug>/SKILL.md` (frontmatter `name`/`description` + body prompt)
   and `skills/<slug>/skill.yaml` (sources, allowlist, ingest seeds). Optional
   `references/*.md`.
2. Restart the API (the registry loads at startup); confirm via `GET /skills`.
3. Ingest its corpus: `python -m app.ingestion.run_ingest --skill <slug>` (or
   `POST /admin/ingest?skill=<slug>`).

---

## Observability & evaluation

Both are **opt-in** and **off by default** — the normal stack is unaffected.

### Tracing (Langfuse v2)

Self-hosted **Langfuse v2** (server + Postgres, behind a Compose
`profiles: [observability]`) captures the full nested trace of a `/chat` run —
every node, each LLM call (grading / generate / reflect), prompts, tokens and
latency — grouped by `session_id=thread_id` and tagged by skill. Ingestion is
traced too.

```bash
# 1. Uncomment the three LANGFUSE_* lines in .env (keys match docker-compose).
# 2. Start the observability profile (Langfuse UI on :3001, Attu stays on :3000):
docker-compose --profile observability up -d
```

The graph callback works for **both** LLM providers (Ollama and OpenRouter).

### Evaluation (DeepEval GEval)

When `EVAL_ENABLED=true`, after each `/chat` response has streamed, **referenceless**
metrics run **asynchronously** (zero added latency) and push scores to that
request's Langfuse trace:

- **`geval_retrieval`** — are the retrieved chunks relevant + sufficient? (judges `input` + `retrieval_context`)
- **`geval_answer`** — is the answer correct + faithful to the context? (judges `input` + `actual_output` + `retrieval_context`)
- **`contextual_relevancy`** — what share of the retrieved context is actually relevant (chunk-size / top-K noise). Toggle with `EVAL_CONTEXTUAL_RELEVANCY` (default on); turn off to save metered-provider quota.

The judge is **decoupled** (`EVAL_PROVIDER` / `EVAL_MODEL`, falling back to the
graph LLM) so you can score on a stronger or local model without burning the
app's OpenRouter quota. DeepEval is imported lazily and fully guarded — it can
never affect the chat response. A small in-judge retry absorbs transient provider
errors (e.g. OpenRouter 504s) so one blip doesn't fail a whole metric.

![Evaluation flow](docs/evaluation.svg)

> GEval adds judge-LLM calls per query, which is why it's off by default and the
> judge is decoupled. On a tiny local judge the scores are indicative, not
> authoritative — point `EVAL_MODEL` at something stronger for trustworthy numbers.

#### Offline retrieval eval (Recall + Precision)

`contextual_recall` and `contextual_precision` need a ground-truth answer, so
they can't run on live traffic. They run **offline** against a curated golden
dataset (`app/eval/golden/<skill>.yaml`, with `question` + `expected_output`):

```bash
# runs each golden question through the real graph, scores all retrieval metrics,
# prints a summary table, and records a Langfuse dataset run
docker compose exec api python -m app.eval.offline --skill regulatory-research
docker compose exec api python -m app.eval.offline --limit 5     # quick subset
```

- **`contextual_recall`** — did retrieval capture all the info the reference answer needs? (embeddings / chunking / top-K)
- **`contextual_precision`** — are relevant chunks ranked above irrelevant ones? (reranker quality)

To run fully local (no OpenRouter quota), prepend
`-e LLM_PROVIDER=ollama -e EVAL_PROVIDER=ollama` to the `exec` command.

---

## Configuration

All settings come from `.env` (see [`.env.example`](.env.example)). Key knobs:

- `LLM_PROVIDER` (`ollama` | `openrouter`), `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`, `OPENROUTER_BASE_URL`
- `LLM_MODEL`, `EMBED_MODEL`, `RERANK_MODEL`
- `VECTOR_CANDIDATES`, `VECTOR_TOP_N`, `WEB_RESULTS`, `WEB_TOP_M`, `MAX_CONTENT_CHARS`
- `MAX_REWRITES`, `MAX_REGEN` (loop caps)
- `ALLOWED_DOMAINS`, `RATE_LIMIT_REQUESTS`, `RATE_LIMIT_WINDOW`, `ADMIN_TOKEN`
- `SKILLS_DIR` (default `skills`), `DEFAULT_WEB_MODE` (base path; default `alongside`)
- `LANGFUSE_HOST`/`LANGFUSE_PUBLIC_KEY`/`LANGFUSE_SECRET_KEY` (tracing; all three enable it)
- `EVAL_ENABLED`, `EVAL_PROVIDER`, `EVAL_MODEL`, `EVAL_CONTEXTUAL_RELEVANCY` (DeepEval judge)

---

## Verify end-to-end

1. `ollama list` shows `qwen3.5:0.8b` and `nomic-embed-text`.
2. `docker-compose up -d`; `GET /health` is `ok`.
3. Run ingestion; confirm `row_count > 0`. Re-run; confirm pages report `unchanged`.
4. **Vector-only**: `POST /chat` with `web_search=false` on an ingested topic →
   streamed answer + `source_type: vector` citations.
5. **Hybrid**: same with `web_search=true` → answer cites both `vector` and
   `web`; every web source host is in the allowlist.
6. **Dead-end**: an off-corpus question with `web_search=false` → honest
   "not in the knowledge base" message; no web call made.
7. **Memory**: two turns on one `thread_id`; the follow-up resolves via history.
8. **Skills**: `GET /skills` lists both; `python -m app.ingestion.run_ingest --skill
   regulatory-research` writes `reference` + `vector` rows; a `/regulatory-research` run
   returns the skill's email + practitioner-notes format with `done.skill` set, and
   the web fallback only fires (over the skill's allowlist) after the KB falls short.

---

## Project layout

```
app/
  main.py                 FastAPI app + lifespan wiring
  config.py               settings (.env)
  api/                    chat (SSE), skills, admin, models
  graph/                  state, prompts, nodes, build (LangGraph)
  services/               milvus_store, ollama_llm, reranker, websearch, cache
  ingestion/              crawler, run_ingest (CLI), topics.yaml
  skills/                 registry (loads skills/ packages)
skills/<name>/            SKILL.md, skill.yaml, references/  (domain skills)
docs/architecture.svg     architecture diagram
docker-compose.yml        Milvus + Redis + API
```
