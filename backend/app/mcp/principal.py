"""Resolving an MCP credential into a fully-authorized ToolContext.

One seam, two credential kinds:

* an **OAuth access token** (`cbk_oat_…`) issued by the authorization server;
* a **static development token**, only when one is configured, so the tool
  surface can be exercised locally before the OAuth flow exists. It is refused
  outright when `environment == "prod"`.

Whichever arrives, the outcome is identical: the acting user, the organization
**pinned by the credential**, the role re-read live from `organization_members`,
and the effective scopes (credential ∩ role ceiling).

The pinning is the point. `users.active_organization_id` is the human's browser
state; an assistant that wrote to it would silently move the view of whoever has
the panel open — the failure that once looked like data loss in this system.
Nothing here ever writes that column.
"""

import logging
import os
import uuid
from dataclasses import dataclass
from datetime import timedelta

from fastapi import Request
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_infra
from app.db.base import utcnow
from app.db.models.oauth import OAuthGrant
from app.db.models.orgs import Organization, OrganizationMember
from app.db.models.users import User, UserRole
from app.db.tenancy import set_current_org
from app.mcp.registry import ToolContext
from app.mcp.scopes import effective_scopes
from app.modules.oauth.service import ACCESS_TOKEN_PREFIX, client_ip, hash_token

logger = logging.getLogger(__name__)

# `last_used_at` would otherwise turn every read into a write. Five minutes is
# enough resolution for "when did this assistant last touch my books".
_TOUCH_INTERVAL = timedelta(minutes=5)

DEV_TOKEN_ENV = "CUBEBOOKS_MCP_DEV_TOKEN"


class AuthError(Exception):
    """401. `detail` is safe to return; it never distinguishes *why* a token
    failed, so this is not an oracle over live tokens."""

    def __init__(self, detail: str = "Credencial inválida o caducada"):
        self.detail = detail
        super().__init__(detail)


@dataclass(frozen=True)
class Principal:
    user: User
    organization_id: uuid.UUID
    role: UserRole
    scopes: frozenset[str]
    grant_id: uuid.UUID | None


def bearer_token(request: Request) -> str | None:
    """The Authorization header only.

    Deliberately not the session cookie. An endpoint that executes accounting
    operations from a JSON body must not be reachable from a browser carrying
    ambient credentials: that is CSRF with the whole ledger as the target.
    """
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        token = header[7:].strip()
        return token or None
    return None


async def _membership(
    db: AsyncSession, user_id: uuid.UUID, organization_id: uuid.UUID
) -> OrganizationMember | None:
    stmt = select(OrganizationMember).where(
        OrganizationMember.user_id == user_id,
        OrganizationMember.organization_id == organization_id,
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def _resolve_oauth_token(db: AsyncSession, token: str, request: Request) -> Principal:
    """Re-derive authorization from scratch on every request.

    Not a cache and not a JWT: the grant row is read every time, which is what
    makes "disconnect this app" take effect on the assistant's next call rather
    than at token expiry. Everything that could have changed since consent is
    re-checked here — revocation, expiry, the user's status, the membership and
    its role, and whether the organization still exists.
    """
    stmt = select(OAuthGrant).where(OAuthGrant.access_token_hash == hash_token(token))
    grant = (await db.execute(stmt)).scalar_one_or_none()
    if grant is None:
        raise AuthError()
    if grant.revoked_at is not None:
        raise AuthError()
    if grant.access_expires_at is None or grant.access_expires_at <= utcnow():
        raise AuthError()

    # Audience: a token consented for this resource is not usable against
    # another. Configured value wins; a grant with no resource predates the
    # allowlist and is refused rather than trusted.
    expected = get_infra().mcp_public_url.rstrip("/")
    if (grant.resource or "").rstrip("/") != expected:
        raise AuthError()

    user = await db.get(User, grant.user_id)
    if user is None or not user.is_active:
        raise AuthError()

    org = await db.get(Organization, grant.organization_id)
    if org is None:
        raise AuthError()

    membership = await _membership(db, user.id, grant.organization_id)
    if membership is None:
        # Consent happened; the membership did not survive. The assistant loses
        # access the moment the person does.
        raise AuthError()

    if grant.last_used_at is None or utcnow() - grant.last_used_at > _TOUCH_INTERVAL:
        await db.execute(
            update(OAuthGrant)
            .where(OAuthGrant.id == grant.id)
            .values(last_used_at=utcnow(), last_used_ip=client_ip(request))
        )
        await db.commit()

    return Principal(
        user=user,
        organization_id=grant.organization_id,
        role=membership.role,
        scopes=effective_scopes(grant.scopes, membership.role),
        grant_id=grant.id,
    )


async def _resolve_dev_token(db: AsyncSession, token: str) -> Principal:
    """Development-only static token: `<token>` grants the first membership of
    the bootstrap admin. Refused in production, and absent unless the operator
    sets the env var, so this cannot become a back door by accident."""
    infra = get_infra()
    configured = os.environ.get(DEV_TOKEN_ENV, "")
    if not configured or infra.environment == "prod":
        raise AuthError()
    import secrets as _secrets

    if not _secrets.compare_digest(configured, token):
        raise AuthError()

    membership = (
        await db.execute(select(OrganizationMember).order_by(OrganizationMember.created_at))
    ).scalars().first()
    if membership is None:
        raise AuthError("No hay ninguna membresía en la base de datos")
    user = await db.get(User, membership.user_id)
    if user is None or not user.is_active:
        raise AuthError()

    from app.mcp.scopes import known_scopes

    return Principal(
        user=user,
        organization_id=membership.organization_id,
        role=membership.role,
        scopes=effective_scopes(sorted(known_scopes()), membership.role),
        grant_id=None,
    )


async def resolve(request: Request, db: AsyncSession) -> Principal:
    token = bearer_token(request)
    if not token:
        raise AuthError("Falta la credencial")
    if token.startswith(ACCESS_TOKEN_PREFIX):
        return await _resolve_oauth_token(db, token, request)
    return await _resolve_dev_token(db, token)


async def build_context(request: Request, db: AsyncSession) -> ToolContext:
    """Resolve the credential and *enter* its organization.

    `set_current_org` is what makes the ORM listener scope every SELECT the
    tools trigger. It is set from the credential's pinned organization and from
    nowhere else — in particular never from `user.active_organization_id`.
    """
    principal = await resolve(request, db)
    set_current_org(principal.organization_id)
    # Exposed for the write-audit middleware, which reads request.state and
    # cannot see the tenant ContextVar after call_next.
    request.state.user_id = principal.user.id
    request.state.org_id = principal.organization_id
    return ToolContext(
        request=request,
        db=db,
        current_user=principal.user,
        organization_id=principal.organization_id,
        role=principal.role,
        scopes=principal.scopes,
        api_key_id=principal.grant_id,
    )
