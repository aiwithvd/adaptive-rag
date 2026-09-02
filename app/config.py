"""Application settings loaded from the environment / .env file."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # Don't let pydantic-settings JSON-decode complex fields (e.g. the
        # ``allowed_domains`` list) from the environment before our validators
        # run. This lets ALLOWED_DOMAINS be a plain comma-separated string.
        enable_decoding=False,
    )

    # LLM provider: "ollama" (local) or "openrouter" (hosted, OpenAI-compatible)
    llm_provider: str = "ollama"

    # Ollama
    ollama_base_url: str = "http://host.docker.internal:11434"
    llm_model: str = "qwen3.5:0.8b"
    embed_model: str = "nomic-embed-text"
    embed_dim: int = 768

    # OpenRouter (used when llm_provider == "openrouter")
    openrouter_api_key: str = ""
    openrouter_model: str = "meta-llama/llama-3.3-70b-instruct:free"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"

    # Reranker
    rerank_model: str = "BAAI/bge-reranker-v2-m3"

    # Milvus
    milvus_uri: str = "http://milvus-standalone:19530"
    milvus_collection: str = "knowledge_base"

    # Redis
    redis_url: str = "redis://redis:6379/0"

    # Web allowlist. With ``enable_decoding=False`` the raw env string reaches
    # ``_split_domains`` below, which accepts a comma-separated list or a JSON
    # array.
    allowed_domains: list[str] = Field(
        default=["regulator.example", "legislation.example", "caselaw.example"]
    )

    # Retrieval / rerank tuning
    vector_candidates: int = 20
    web_results: int = 8
    vector_top_n: int = 5
    web_top_m: int = 5
    max_content_chars: int = 6000

    # Self-reflection caps
    max_rewrites: int = 1
    max_regen: int = 1

    # Skills
    skills_dir: str = "skills"
    default_web_mode: str = "alongside"  # base /chat path; skills set their own

    # Observability — Langfuse tracing (all three required to enable; default off)
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = ""

    # Evaluation — DeepEval GEval (async per request; default off). The judge LLM
    # is decoupled: eval_provider/eval_model fall back to the graph LLM when blank.
    eval_enabled: bool = False
    eval_provider: str = ""  # "" -> llm_provider
    eval_model: str = ""  # "" -> provider's default model
    # Referenceless ContextualRelevancy on the live path. Adds judge LLM calls
    # per request, so it can be turned off to save metered-provider quota.
    eval_contextual_relevancy: bool = True

    # Conversation persistence
    sqlite_checkpoint_path: str = "/data/checkpoints.db"

    # Cache TTLs
    web_cache_ttl: int = 86400
    embed_cache_ttl: int = 604800

    # Rate limiting
    rate_limit_requests: int = 30
    rate_limit_window: int = 60

    # Admin
    admin_token: str = "change-me-please"

    # Misc
    request_delay_seconds: float = 1.0
    log_level: str = "INFO"

    @field_validator("allowed_domains", mode="before")
    @classmethod
    def _split_domains(cls, value: object) -> object:
        """Accept a comma-separated string **or** a JSON list from the env."""
        if isinstance(value, str):
            # Try JSON first (e.g. '["a.com","b.com"]'), fall back to CSV.
            value = value.strip()
            if value.startswith("["):
                import json
                return json.loads(value)
            return [d.strip() for d in value.split(",") if d.strip()]
        return value


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
