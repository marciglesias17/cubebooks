"""AI jobs ledger endpoints: visibility and monthly cost control."""

import time
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user
from app.core.settings_service import get_setting
from app.db.models.ai import AIJob, AIJobKind, AIJobStatus
from app.db.models.users import User
from app.db.session import get_db
from app.modules.ai.extractor import _get_client, monthly_spend_eur

router = APIRouter(prefix="/ai", tags=["ai"])


class AIJobOut(BaseModel):
    id: uuid.UUID
    kind: AIJobKind
    input_ref: str | None
    model: str | None
    status: AIJobStatus
    tokens_in: int | None
    tokens_out: int | None
    cost_estimate: float | None
    error: str | None
    created_at: datetime
    finished_at: datetime | None
    model_config = {"from_attributes": True}


@router.get("/jobs", response_model=list[AIJobOut])
async def list_jobs(
    limit: int = 100, _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    stmt = select(AIJob).order_by(AIJob.created_at.desc()).limit(min(limit, 500))
    return (await db.execute(stmt)).scalars().all()


class AIModelOut(BaseModel):
    id: str
    display_name: str


# Hardcoded fallback used whenever the Anthropic Models API can't be reached
# (no API key, network error, exception) — the selector must never be empty.
_FALLBACK_MODELS: list[dict[str, str]] = [
    {"id": "claude-opus-4-8", "display_name": "Claude Opus 4.8"},
    {"id": "claude-sonnet-5", "display_name": "Claude Sonnet 5"},
    {"id": "claude-haiku-4-5", "display_name": "Claude Haiku 4.5"},
]

# In-memory cache for the Claude model list, so we don't hit the Anthropic API
# on every settings-page load. Refreshed roughly once an hour.
_MODELS_CACHE: dict[str, object] = {"expires_at": 0.0, "value": None}
_MODELS_CACHE_TTL = 3600  # seconds (~1 hour)


@router.get("/models", response_model=list[AIModelOut])
async def list_models(_: User = Depends(get_current_user)):
    """List selectable Claude models for the IA settings tab.

    Auto-populated from the Anthropic Models API (filtered to Claude models),
    cached in-memory for ~1h. On any failure returns a hardcoded fallback list —
    never 500, never empty.
    """
    now = time.monotonic()
    cached = _MODELS_CACHE.get("value")
    if cached is not None and now < _MODELS_CACHE["expires_at"]:
        return cached

    try:
        client = _get_client()
        models = []
        # models.list() auto-paginates; the Claude model set is small.
        async for m in client.models.list(limit=1000):
            if m.id.startswith("claude-"):
                models.append(m)
        # Newest first when creation timestamps are available.
        try:
            models.sort(key=lambda m: m.created_at, reverse=True)
        except Exception:
            pass
        result = [
            {"id": m.id, "display_name": getattr(m, "display_name", None) or m.id}
            for m in models
        ]
        if not result:
            result = list(_FALLBACK_MODELS)
    except Exception:
        result = list(_FALLBACK_MODELS)

    _MODELS_CACHE["value"] = result
    _MODELS_CACHE["expires_at"] = now + _MODELS_CACHE_TTL
    return result


@router.get("/spend")
async def spend(_: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    settings = await get_setting(db, "ai")
    spent = await monthly_spend_eur(db)
    return {
        "month_spent_eur": round(spent, 4),
        "monthly_budget_eur": settings.monthly_budget_eur,
        "budget_exhausted": spent >= settings.monthly_budget_eur,
        "model": settings.model,
    }
