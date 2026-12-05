"""Shared FastAPI dependencies: current user + organization, role guard, redis.

`get_current_user` resolves the user's active organization membership and sets
the tenant ContextVar for the request, so every ORM query downstream is
automatically scoped to that organization (see app.db.tenancy). The effective
role for guards is the membership role, exposed as `user.org_role`.
"""

import uuid
from collections.abc import Callable

import jwt as pyjwt
from fastapi import Cookie, Depends, HTTPException, Request, status
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_infra
from app.core.security import decode_token
from app.db.models.orgs import Organization, OrganizationKind, OrganizationMember
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.db.tenancy import set_current_org

_redis: Redis | None = None


def get_redis() -> Redis:
    global _redis
    if _redis is None:
        _redis = Redis.from_url(get_infra().redis_url)
    return _redis


async def _load_authenticated_user(db: AsyncSession, access_token: str | None) -> User:
    """Shared loader: cookie -> token -> active user (401s only, no org logic)."""
    if not access_token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    try:
        payload = decode_token(access_token, "access")
    except pyjwt.PyJWTError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token") from exc
    user = await db.get(User, uuid.UUID(payload["sub"]))
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User disabled")
    return user


def _apply_membership(user: User, membership) -> None:
    """Heal the active-org pointer, set the tenant ctx and the effective role."""
    if user.active_organization_id != membership.organization_id:
        user.active_organization_id = membership.organization_id  # heal stale pointer
    set_current_org(membership.organization_id)
    user.org_role = membership.role  # type: ignore[attr-defined]


async def get_current_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
    access_token: str | None = Cookie(default=None),
) -> User:
    user = await _load_authenticated_user(db, access_token)
    membership = await _resolve_membership(db, user)
    if membership is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "No organization membership")
    _apply_membership(user, membership)
    # Expose actor+org to the write-audit middleware (request.state survives
    # call_next, unlike the tenant ContextVar).
    request.state.user_id = user.id
    request.state.org_id = membership.organization_id
    return user


async def get_current_user_optional_org(
    request: Request,
    db: AsyncSession = Depends(get_db),
    access_token: str | None = Cookie(default=None),
) -> User:
    """Like get_current_user but tolerates users without any membership.

    With a membership: identical behavior (heal + tenant ctx + org_role).
    Without one: the user is returned with org_role None and NO tenant ctx,
    so org-less accounts can still hit /auth/me, create their first
    organization or use the superadmin surface.
    """
    user = await _load_authenticated_user(db, access_token)
    membership = await _resolve_membership(db, user)
    if membership is not None:
        _apply_membership(user, membership)
    else:
        set_current_org(None)  # make sure no tenant ctx leaks into this request
        user.org_role = None  # type: ignore[attr-defined]
    request.state.user_id = user.id
    request.state.org_id = membership.organization_id if membership is not None else None
    return user


async def require_superadmin(
    user: User = Depends(get_current_user_optional_org),
) -> User:
    """Platform guard for /admin endpoints; independent of any membership."""
    if not user.is_superadmin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Solo superadministradores")
    return user


async def _resolve_membership(db: AsyncSession, user: User) -> OrganizationMember | None:
    """Membership for the active org, falling back to the user's first org."""
    if user.active_organization_id is not None:
        membership = (await db.execute(
            select(OrganizationMember).where(
                OrganizationMember.user_id == user.id,
                OrganizationMember.organization_id == user.active_organization_id,
            )
        )).scalar_one_or_none()
        if membership is not None:
            return membership
    return (await db.execute(
        select(OrganizationMember)
        .where(OrganizationMember.user_id == user.id)
        .order_by(OrganizationMember.created_at)
        .limit(1)
    )).scalar_one_or_none()


# Role hierarchy: admin > accountant > readonly
_ROLE_LEVEL = {UserRole.readonly: 0, UserRole.accountant: 1, UserRole.admin: 2}


def effective_role(user: User) -> UserRole:
    """Membership role in the active organization (set by get_current_user).

    Falls back to the user's global default role when there is no membership
    (org_role is None for org-less users on the optional-org dependency)."""
    return getattr(user, "org_role", None) or user.role


def require_role(minimum: UserRole) -> Callable:
    async def guard(user: User = Depends(get_current_user)) -> User:
        if _ROLE_LEVEL[effective_role(user)] < _ROLE_LEVEL[minimum]:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Insufficient role")
        return user

    return guard


async def require_business_org(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Module gate for business-only routers (invoicing, payroll, accounting...).

    get_current_user has already resolved the membership and healed
    user.active_organization_id, so loading that Organization is enough.
    Personal organizations only get the expense-tracking surface.
    """
    org = await db.get(Organization, user.active_organization_id)
    if org is not None and org.kind == OrganizationKind.personal:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Módulo no disponible en organizaciones personales",
        )
    return user
