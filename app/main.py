"""FastAPI entrypoint for the Vera message engine."""

from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse

from app.config import settings
from app.engine.ranker import select_and_compose_tick
from app.engine.reply_handler import handle_reply
from app.models import (
    VALID_SCOPES,
    ContextPushRequest,
    ContextPushResponse,
    HealthResponse,
    MetadataResponse,
    ReplyRequest,
    TickRequest,
    TickResponse,
)
from app.store import ContextStore


store: ContextStore | None = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global store
    store = ContextStore(settings.db_path)
    try:
        yield
    finally:
        if store is not None:
            store.close()
            store = None


app = FastAPI(
    title=settings.service_name,
    version=settings.version,
    lifespan=lifespan,
)


def _get_store() -> ContextStore:
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Context store not initialized",
        )
    return store


@app.get("/v1/healthz", response_model=HealthResponse)
async def healthz() -> HealthResponse:
    s = _get_store()
    return HealthResponse(
        status="ok",
        uptime_seconds=s.uptime_seconds,
        contexts_loaded=s.get_scope_counts(),
    )


@app.get("/v1/metadata", response_model=MetadataResponse)
async def metadata() -> MetadataResponse:
    return MetadataResponse(
        team_name=settings.team_name,
        team_members=settings.team_members,
        model=settings.model_name,
        approach=settings.approach,
        contact_email=settings.contact_email,
        version=settings.version,
        submitted_at=settings.submitted_at,
    )


@app.post("/v1/context", response_model=ContextPushResponse)
async def push_context(request: Request, body: ContextPushRequest):
    raw_body = await request.body()
    if len(raw_body) > settings.max_context_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Context payload exceeds {settings.max_context_bytes} bytes limit",
        )

    if body.scope not in VALID_SCOPES:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "accepted": False,
                "reason": "invalid_scope",
                "details": f"scope must be one of {sorted(VALID_SCOPES)}",
            },
        )

    accepted, current_version, ack_id, stored_at = _get_store().upsert_context(
        scope=body.scope,
        context_id=body.context_id,
        version=body.version,
        payload=body.payload,
        delivered_at=body.delivered_at,
    )
    if not accepted:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "accepted": False,
                "reason": "stale_version",
                "current_version": current_version,
            },
        )

    return ContextPushResponse(accepted=True, ack_id=ack_id, stored_at=stored_at)


@app.post("/v1/tick", response_model=TickResponse)
async def tick(body: TickRequest) -> TickResponse:
    actions = select_and_compose_tick(
        store=_get_store(),
        now_iso=body.now,
        available_triggers=body.available_triggers,
        max_actions=settings.max_actions_per_tick,
    )
    return TickResponse(actions=actions)


@app.post("/v1/reply")
async def reply(body: ReplyRequest) -> dict:
    return handle_reply(
        store=_get_store(),
        conversation_id=body.conversation_id,
        merchant_id=body.merchant_id,
        customer_id=body.customer_id,
        from_role=body.from_role,
        message=body.message,
        received_at=body.received_at,
        turn_number=body.turn_number,
    )


@app.post("/v1/teardown")
async def teardown() -> dict:
    _get_store().clear_all()
    return {"status": "cleared"}
