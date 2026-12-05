"""Audit-log viewer (admin-only). AuditLog is TenantMixin, so the ORM listener
scopes every read to the active organization automatically."""

import uuid
from datetime import date, datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db, require_role
from app.db.models.documents import AuditLog
from app.db.models.users import User, UserRole

router = APIRouter(prefix="/audit", tags=["audit"])


class AuditLogOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID | None
    user_email: str | None
    entity: str
    entity_id: str | None
    action: str
    before: dict | None
    after: dict | None
    created_at: datetime
    model_config = {"from_attributes": True}


class AuditPageOut(BaseModel):
    items: list[AuditLogOut]
    total: int


@router.get("", response_model=AuditPageOut)
async def list_audit(
    entity: str | None = None,
    action: str | None = None,
    user_id: uuid.UUID | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: User = Depends(require_role(UserRole.admin)),
    db: AsyncSession = Depends(get_db),
):
    """Most recent first. Tenant-scoped by the ORM listener; global (org-less)
    events such as logins are not shown in an organization's view."""
    filters = []
    if entity:
        filters.append(AuditLog.entity == entity)
    if action:
        filters.append(AuditLog.action == action)
    if user_id is not None:
        filters.append(AuditLog.user_id == user_id)
    if date_from is not None:
        filters.append(AuditLog.created_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to is not None:
        filters.append(AuditLog.created_at < datetime.combine(date_to, datetime.max.time()))

    total = (await db.execute(
        select(func.count()).select_from(AuditLog).where(*filters)
    )).scalar_one()

    rows = (await db.execute(
        select(AuditLog, User.email)
        .outerjoin(User, User.id == AuditLog.user_id)
        .where(*filters)
        .order_by(AuditLog.created_at.desc())
        .limit(limit).offset(offset)
    )).all()

    items = [
        AuditLogOut(
            id=row.id, user_id=row.user_id, user_email=email, entity=row.entity,
            entity_id=row.entity_id, action=row.action, before=row.before,
            after=row.after, created_at=row.created_at,
        )
        for row, email in rows
    ]
    return AuditPageOut(items=items, total=total)
