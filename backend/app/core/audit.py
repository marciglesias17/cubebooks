"""Audit trail helper: every relevant mutation (including configuration
changes) is recorded with actor, entity, action and before/after snapshots."""

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.documents import AuditLog


async def audit(
    db: AsyncSession,
    *,
    user_id: uuid.UUID | None,
    entity: str,
    entity_id: uuid.UUID | str | None,
    action: str,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> None:
    db.add(
        AuditLog(
            user_id=user_id,
            entity=entity,
            entity_id=str(entity_id) if entity_id is not None else None,
            action=action,
            before=before,
            after=after,
        )
    )
