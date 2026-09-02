"""Request/response schemas for the API."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=1, description="The user's question.")
    thread_id: str | None = Field(
        default=None,
        description=(
            "Conversation thread id. When omitted, the server creates a new "
            "thread and returns its id on the 'thread' and 'done' events."
        ),
    )
    web_search: bool = Field(
        default=False,
        description="When true, add allowlisted web search alongside vector search.",
    )
    skill: str | None = Field(
        default=None,
        description=(
            "Optional skill slug to run. May also be given as a leading '/slug' "
            "token in the question."
        ),
    )


class SkillInfo(BaseModel):
    name: str
    display_name: str
    description: str


class ConversationSummary(BaseModel):
    thread_id: str  # storage key, e.g. "abc123" or "abc123::regulatory-research"
    base_thread_id: str  # thread_id without the "::skill" suffix
    skill: str | None  # skill slug, or None for a plain chat thread
    title: str  # first user question (truncated)
    turn_count: int  # number of user turns in the thread
    last_activity: str  # ISO timestamp of the latest checkpoint


class ConversationBucket(BaseModel):
    bucket: str  # "Today" | "Yesterday" | "Previous 7 Days" | ...
    conversations: list[ConversationSummary]


class ConversationListResponse(BaseModel):
    buckets: list[ConversationBucket]


class ConversationMessage(BaseModel):
    role: str  # "user" | "assistant"
    content: str


class ConversationDetail(BaseModel):
    thread_id: str
    base_thread_id: str
    skill: str | None
    title: str
    last_activity: str
    messages: list[ConversationMessage]
    # Citation map for the latest turn only (older turns are text-only because the
    # graph keeps just the most recent ``sources`` in state).
    latest_sources: list[dict]


class IngestResponse(BaseModel):
    added: int
    updated: int
    unchanged: int
    skipped: int
    chunks_written: int
    errors: list[str]
    row_count: int
