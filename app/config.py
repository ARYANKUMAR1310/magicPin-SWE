"""Application configuration and operational constraints for Vera message engine."""

import os
from pydantic import BaseModel, Field


class Settings(BaseModel):
    """Runtime settings enforcing challenge constraints."""

    service_name: str = "vera-message-engine"
    team_name: str = Field(default_factory=lambda: os.getenv("VERA_TEAM_NAME", "Team Vera"))
    team_members: list[str] = Field(default_factory=lambda: [os.getenv("VERA_TEAM_MEMBER", "Aryan")])
    model_name: str = Field(
        default_factory=lambda: os.getenv(
            "VERA_MODEL_LABEL",
            "deterministic-4context-planner+verifier"
            if os.getenv("VERA_USE_LLM", "").lower() not in {"1", "true", "yes"}
            else f"hybrid-{os.getenv('VERA_LLM_PROVIDER', 'llm')}",
        )
    )
    approach: str = (
        "Deterministic 4-context signal ranker, grounded template composer with zero-hallucination "
        "guardrails, and stateful multi-turn reply/auto-reply router"
    )
    contact_email: str = Field(default_factory=lambda: os.getenv("VERA_CONTACT_EMAIL", "team@example.com"))
    version: str = "1.0.0"
    submitted_at: str = "2026-12-15T12:00:00Z"

    max_context_bytes: int = 500 * 1024  # 500 KB context payload cap
    max_actions_per_tick: int = 20       # 20 actions per tick cap
    request_timeout_seconds: float = 25.0
    db_path: str = Field(default_factory=lambda: os.getenv("VERA_DB_PATH", "vera_state.db"))


settings = Settings()
