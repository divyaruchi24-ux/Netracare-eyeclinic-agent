"""Application settings loaded from environment variables / `.env`."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_JWT_SECRET = "change-me-dev-only"  # noqa: S105 - dev default, refused outside dev
DEFAULT_SEED_PASSWORD = "NetraCare#Dev1"  # noqa: S105 - dev default, refused outside dev
MIN_JWT_SECRET_LEN = 32


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Core
    environment: str = "dev"
    log_level: str = "INFO"
    database_url: str = "sqlite:///./data/netracare.db"
    jwt_secret: SecretStr = SecretStr(DEFAULT_JWT_SECRET)
    clinic_timezone: str = "Asia/Kolkata"
    seed_default_password: SecretStr = SecretStr(DEFAULT_SEED_PASSWORD)

    # Auth / API
    access_token_minutes: int = Field(default=15, ge=1, le=120)
    refresh_token_days: int = Field(default=7, ge=1, le=90)
    api_base_url: str = "http://localhost:8000"
    cors_origins: list[str] = ["http://localhost:8501"]
    # Phase 7: largest accepted request body (chat messages are capped far lower in the app).
    max_request_bytes: int = Field(default=1_000_000, ge=10_000)
    # Version of the privacy summary + AI-assistant notice patients accept at registration.
    consent_notice_version: str = "2026-12"
    # Share of HTTP requests traced to Opik (1.0 locally; lower in production: the free Opik
    # account allows 25,000 spans). Jobs and eval runs are always traced.
    opik_sample_rate: float = Field(default=1.0, ge=0, le=1)
    # Warn (log + admin banner) when today's LLM spend reaches this share of the daily budget.
    budget_warn_ratio: float = Field(default=0.8, gt=0, le=1)
    # Run reminders, overdue notices and the lab sync inside the API every N minutes (0 = off;
    # Render's free tier has no cron jobs). Only one instance should run them.
    jobs_interval_min: float = Field(default=0, ge=0)

    # LLM (Groq)
    groq_api_key: SecretStr | None = None
    groq_model_reasoning: str = "openai/gpt-oss-120b"
    groq_model_fast: str = "openai/gpt-oss-20b"
    llm_enabled: bool = True
    llm_timeout_fast_s: float = Field(default=15.0, gt=0)
    llm_timeout_reasoning_s: float = Field(default=45.0, gt=0)
    llm_max_retries: int = Field(default=3, ge=1, le=6)
    prompts_dir: str = "prompts"
    # Pinned prompt versions, e.g. "intent_router=1,chat_answer=1". Unpinned prompts use the
    # latest version in prompts_dir, so a new version can be evaluated before it ships.
    prompt_pins: str = ""
    pricing_file: str = "config/model_pricing.yaml"

    # Triage
    triage_confidence_threshold: float = Field(default=0.6, ge=0, le=1)
    triage_rate_limit_per_min: int = Field(default=10, ge=1)

    # LLM-as-judge
    judge_provider: str = "groq"
    judge_model: str = "qwen/qwen3.8-27b"
    judge_reasoning_effort: str = "none"
    judge_max_tokens: int = 900
    # Minimum seconds between uncached judge calls (the Groq preview judge has a low RPM).
    judge_min_interval_s: float = Field(default=2.0, ge=0)
    # Live evals only: tokens per minute per model (Groq free tier is ~8,000).
    eval_tpm_limit: int = Field(default=7000, ge=500)

    # Observability
    opik_api_key: SecretStr | None = None
    opik_workspace: str | None = None
    opik_project_name: str = "netracare"
    opik_eval_project_name: str = "netracare-evals"
    opik_enabled: bool = False
    opik_url_override: str | None = None

    # Retrieval (fastembed ONNX models; see docs/phase-3/understanding.md 3.1)
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    reranker_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    chroma_path: str = "./data/chroma"
    kb_dir: str = "kb"
    models_cache_dir: str = "./models"
    rag_bm25_k: int = Field(default=20, ge=1, le=100)
    rag_vector_k: int = Field(default=20, ge=1, le=100)
    rag_rrf_k: int = Field(default=60, ge=1)
    rag_top_k: int = Field(default=5, ge=1, le=20)
    # Off by default: the T6 sweep (scripts/rag_sweep.py, 2026-11-24) showed recall@3/@5 = 1.0
    # with or without it, while it added 0.3-1.2 s per query on CPU (docs/phase-3 Decisions Log).
    rag_rerank: bool = False
    # Phase 7: vectors off = BM25-only retrieval (a memory safety valve on small instances).
    rag_vectors: bool = True
    # A fresh instance (e.g. Render, no persistent disk) has an empty vector store: rebuild it
    # from kb_chunks (the source of truth) instead of falling back to BM25-only.
    rag_rebuild_on_stale: bool = True
    # Build the retrieval index in the background at startup (deployments), so the first chat
    # after a cold start doesn't wait for the embedding model and a vector rebuild.
    rag_warmup_on_start: bool = False
    rag_rerank_k: int = Field(default=5, ge=1, le=50)
    # Retrieval-confidence refusal threshold (top cosine without rerank), calibrated on
    # evals/datasets/rag_retrieval_v1.jsonl: keeps in-KB answerable >= 0.95.
    rag_min_confidence: float = Field(default=0.605, ge=0, le=1)

    # Chat
    chat_max_turns: int = Field(default=30, ge=1)
    chat_max_chars: int = Field(default=2000, ge=1)
    chat_rate_limit_per_min: int = Field(default=20, ge=1)
    chat_anon_rate_limit_per_min: int = Field(default=10, ge=1)
    chat_history_turns: int = Field(default=3, ge=0, le=10)
    router_confidence_threshold: float = Field(default=0.6, ge=0, le=1)
    alert_dedup_minutes: int = Field(default=10, ge=0)
    chat_retention_days: int = Field(default=90, ge=1)

    # Booking agent (Phase 4)
    agent_checkpoint_path: str = "./data/agent_checkpoints.db"
    agent_options_count: int = Field(default=3, ge=1, le=6)
    agent_proposal_ttl_minutes: int = Field(default=30, ge=1)
    agent_flow_expiry_hours: int = Field(default=24, ge=1)
    agent_search_days: int = Field(default=14, ge=1, le=56)
    agent_max_tool_failures: int = Field(default=2, ge=1)
    approval_overdue_hours: float = Field(default=4.0, gt=0)

    # MCP (Phase 6)
    mcp_enabled: bool = True
    # Public URL of the clinic MCP endpoint (the OAuth "resource" it advertises).
    mcp_public_url: str = "http://localhost:8001/mcp"
    # Host headers accepted by /mcp (DNS-rebinding protection stays on).
    mcp_allowed_hosts: list[str] = ["localhost:8001", "127.0.0.1:8001"]
    mcp_rate_per_min: int = Field(default=60, ge=1)
    mcp_confirm_ttl_s: int = Field(default=600, ge=30, le=3600)
    # How the booking agent reaches its tools: through the clinic MCP server, or directly.
    agent_tool_gateway: Literal["mcp", "direct"] = "mcp"
    # Partner lab (a mock MCP server in its own process, with its own database).
    lab_mcp_url: str = "http://localhost:8601/mcp"
    lab_mcp_token: SecretStr | None = None
    lab_mcp_port: int = Field(default=8601, ge=1024, le=65535)
    lab_partner_db_path: str = "./data/lab_partner.db"
    # http: the partner lab at LAB_MCP_URL (needs LAB_MCP_TOKEN); embedded: the mock lab inside
    # the API process, in memory (single-service demo deployments); off: no labs.
    lab_mode: Literal["http", "embedded", "off"] = "http"

    # Budgets (USD)
    monthly_llm_budget_usd: float = Field(default=20.0, ge=0)
    daily_llm_budget_usd: float = Field(default=1.5, ge=0)
    conversation_budget_usd: float = Field(default=0.05, ge=0)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.clinic_timezone)

    @field_validator("database_url")
    @classmethod
    def _postgres_driver(cls, v: str) -> str:
        """Render (and most hosts) give `postgres://` or `postgresql://` URLs; SQLAlchemy needs
        the driver named: `postgresql+psycopg://`."""
        for prefix in ("postgres://", "postgresql://"):
            if v.startswith(prefix):
                return "postgresql+psycopg://" + v[len(prefix) :]
        return v

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")

    @field_validator("prompt_pins")
    @classmethod
    def _check_pins(cls, v: str) -> str:
        parse_pins(v)
        return v

    @property
    def pins(self) -> dict[str, int]:
        return parse_pins(self.prompt_pins)


def parse_pins(raw: str) -> dict[str, int]:
    """`"a=1, b=2"` -> `{"a": 1, "b": 2}`. Raises ValueError on a malformed entry."""
    out: dict[str, int] = {}
    for item in (x.strip() for x in raw.split(",")):
        if not item:
            continue
        name, sep, version = item.partition("=")
        name, version = name.strip(), version.strip()
        if not sep or not name or not version.isdigit() or int(version) < 1:
            raise ValueError(f"PROMPT_PINS entry {item!r} must look like prompt_id=N")
        out[name] = int(version)
    return out


def assert_safe_secrets(s: Settings) -> None:
    """Refuse to start outside dev with default or weak secrets."""
    if s.environment == "dev":
        return
    problems: list[str] = []
    secret = s.jwt_secret.get_secret_value()
    if secret == DEFAULT_JWT_SECRET or len(secret) < MIN_JWT_SECRET_LEN:
        problems.append(f"JWT_SECRET must be a non-default value of >= {MIN_JWT_SECRET_LEN} chars")
    if s.seed_default_password.get_secret_value() == DEFAULT_SEED_PASSWORD:
        problems.append("SEED_DEFAULT_PASSWORD must not be the default")
    if problems:
        raise RuntimeError(
            f"unsafe configuration for environment={s.environment!r}: " + "; ".join(problems)
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
