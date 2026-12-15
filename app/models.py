"""Pydantic models for the Vera API contract."""

from typing import Any, Literal
from pydantic import BaseModel, Field


VALID_SCOPES = {"category", "merchant", "customer", "trigger"}


class ContextPushRequest(BaseModel):
    """Request body for POST /v1/context."""

    scope: str = Field(..., description="Context scope: category, merchant, customer, or trigger")
    context_id: str = Field(..., description="Unique identifier within the scope")
    version: int = Field(..., ge=0, description="Monotonic version number")
    payload: dict[str, Any] = Field(default_factory=dict, description="Structured context JSON payload")
    delivered_at: str | None = Field(default=None, description="ISO-8601 delivery timestamp")


class ContextPushResponse(BaseModel):
    """200 response body for POST /v1/context."""

    accepted: bool = True
    ack_id: str
    stored_at: str


class TickRequest(BaseModel):
    """Request body for POST /v1/tick."""

    now: str = Field(..., description="Current simulated ISO-8601 timestamp")
    available_triggers: list[str] = Field(default_factory=list, description="Active trigger IDs")


class TickAction(BaseModel):
    """Single proactive message action returned by POST /v1/tick."""

    conversation_id: str
    merchant_id: str
    customer_id: str | None = None
    send_as: Literal["vera", "merchant_on_behalf"]
    trigger_id: str
    template_name: str
    template_params: list[str] = Field(default_factory=list)
    body: str
    cta: str
    suppression_key: str
    rationale: str


class TickResponse(BaseModel):
    """Response body for POST /v1/tick."""

    actions: list[TickAction] = Field(default_factory=list)


class ReplyRequest(BaseModel):
    """Request body for POST /v1/reply."""

    conversation_id: str
    merchant_id: str | None = None
    customer_id: str | None = None
    from_role: str = "merchant"
    message: str
    received_at: str
    turn_number: int = Field(..., ge=1)


class HealthResponse(BaseModel):
    """Response body for GET /v1/healthz."""

    status: str = "ok"
    uptime_seconds: int
    contexts_loaded: dict[str, int]


class MetadataResponse(BaseModel):
    """Response body for GET /v1/metadata."""

    team_name: str
    team_members: list[str]
    model: str
    approach: str
    contact_email: str
    version: str
    submitted_at: str
