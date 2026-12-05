"""Platform administration surface (superadmin only).

Cross-organization user and organization management for the instance
operator. Every endpoint requires the `is_superadmin` flag — membership roles
are irrelevant here. There is deliberately no public registration: accounts
are created either from this panel (org-less, the user then creates or is
assigned an organization) or through org invitations.

Audit note: platform actions are recorded with organization_id=None on
purpose — they are instance-level events, not attributable to the acting
superadmin's active organization (audit() would pick that org from the
tenant ctx, so AuditLog rows are written directly here).
"""

import secrets
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import require_superadmin
from app.core.errors import InvalidStateError, NotFoundError
from app.core.security import hash_password
from app.db.models.documents import AuditLog
from app.db.models.orgs import Organization, OrganizationKind, OrganizationMember
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.db.tenancy import tenant_context
from app.seeds import seed_organization

router = APIRouter(
    prefix="/admin", tags=["admin"], dependencies=[Depends(require_superadmin)]
)

GENERATED_PASSWORD_BYTES = 9  # token_urlsafe(9) -> 12 chars


# ---- Schemas (module-local: this surface is not reused elsewhere) ----


class AdminUserOrgOut(BaseModel):
    id: uuid.UUID
    name: str
    role: UserRole


class AdminUserOut(BaseModel):
    id: uuid.UUID
    email: str
    name: str
    is_active: bool
    is_superadmin: bool
    email_verified: bool
    created_at: datetime
    organizations: list[AdminUserOrgOut] = []


class AdminUserCreate(BaseModel):
    email: EmailStr
    name: str = Field(min_length=1, max_length=120)
    password: str | None = Field(default=None, min_length=8)


class AdminUserCreateOut(AdminUserOut):
    # Only set when the password was generated server-side; shown once.
    generated_password: str | None = None


class AdminUserUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    password: str | None = Field(default=None, min_length=8)
    is_active: bool | None = None
    is_superadmin: bool | None = None


class AdminOrgOut(BaseModel):
    id: uuid.UUID
    name: str
    kind: OrganizationKind
    created_at: datetime
    members: int


class AdminOrgCreate(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    kind: OrganizationKind = OrganizationKind.business
    owner_user_id: uuid.UUID


# ---- Helpers ----


def _platform_audit(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    entity: str,
    entity_id: uuid.UUID,
    action: str,
    before: dict | None = None,
    after: dict | None = None,
) -> None:
    """AuditLog row with organization_id=None (instance-level event).

    Passing organization_id explicitly prevents the column default from
    attributing the action to the superadmin's active organization."""
    db.add(AuditLog(
        organization_id=None,
        user_id=user_id,
        entity=entity,
        entity_id=str(entity_id),
        action=action,
        before=before,
        after=after,
    ))


def _admin_user_out(user: User, orgs: list[AdminUserOrgOut]) -> AdminUserOut:
    return AdminUserOut(
        id=user.id, email=user.email, name=user.name,
        is_active=user.is_active, is_superadmin=user.is_superadmin,
        email_verified=user.email_verified_at is not None,
        created_at=user.created_at, organizations=orgs,
    )


# ---- Users ----


@router.get("/users", response_model=list[AdminUserOut])
async def list_all_users(db: AsyncSession = Depends(get_db)):
    """Every account on the instance with its memberships (one query)."""
    rows = (await db.execute(
        select(User, OrganizationMember, Organization)
        .join(OrganizationMember, OrganizationMember.user_id == User.id, isouter=True)
        .join(Organization, Organization.id == OrganizationMember.organization_id,
              isouter=True)
        .order_by(User.created_at, OrganizationMember.created_at)
    )).all()
    out: dict[uuid.UUID, AdminUserOut] = {}
    for user, membership, org in rows:
        entry = out.get(user.id)
        if entry is None:
            entry = out[user.id] = _admin_user_out(user, [])
        if membership is not None and org is not None:
            entry.organizations.append(
                AdminUserOrgOut(id=org.id, name=org.name, role=membership.role)
            )
    return list(out.values())


@router.post("/users", response_model=AdminUserCreateOut, status_code=201)
async def create_platform_user(
    body: AdminUserCreate,
    admin: User = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
):
    """Create an org-less account. Without a password one is generated and
    returned once as `generated_password` — hand it to the user out of band."""
    exists = (await db.execute(
        select(func.count()).select_from(User).where(User.email == body.email)
    )).scalar()
    if exists:
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")
    generated = None
    password = body.password
    if password is None:
        generated = secrets.token_urlsafe(GENERATED_PASSWORD_BYTES)
        password = generated
    user = User(
        email=body.email, name=body.name,
        password_hash=hash_password(password),
    )
    db.add(user)
    await db.flush()
    _platform_audit(db, user_id=admin.id, entity="user", entity_id=user.id,
                    action="admin_create", after={"email": user.email})
    await db.commit()
    return AdminUserCreateOut(
        **_admin_user_out(user, []).model_dump(), generated_password=generated
    )


@router.patch("/users/{user_id}", response_model=AdminUserOut)
async def update_platform_user(
    user_id: uuid.UUID,
    body: AdminUserUpdate,
    admin: User = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
):
    user = await db.get(User, user_id)
    if user is None:
        raise NotFoundError("User not found")
    if body.is_active is False and user.id == admin.id:
        raise InvalidStateError("No puedes desactivar tu propia cuenta")
    if body.is_superadmin is False and user.id == admin.id:
        raise InvalidStateError(
            "No puedes quitarte el rol de superadministrador a ti mismo"
        )
    before = {"name": user.name, "is_active": user.is_active,
              "is_superadmin": user.is_superadmin}
    if body.name is not None:
        user.name = body.name
    if body.password is not None:
        user.password_hash = hash_password(body.password)
    if body.is_active is not None:
        user.is_active = body.is_active
    if body.is_superadmin is not None:
        user.is_superadmin = body.is_superadmin
    _platform_audit(db, user_id=admin.id, entity="user", entity_id=user.id,
                    action="admin_update", before=before,
                    after={"name": user.name, "is_active": user.is_active,
                           "is_superadmin": user.is_superadmin,
                           "password_changed": body.password is not None})
    await db.commit()
    orgs = [
        AdminUserOrgOut(id=org.id, name=org.name, role=m.role)
        for m, org in (await db.execute(
            select(OrganizationMember, Organization)
            .join(Organization, Organization.id == OrganizationMember.organization_id)
            .where(OrganizationMember.user_id == user.id)
            .order_by(OrganizationMember.created_at)
        )).all()
    ]
    return _admin_user_out(user, orgs)


# ---- Organizations ----


@router.get("/organizations", response_model=list[AdminOrgOut])
async def list_all_organizations(db: AsyncSession = Depends(get_db)):
    members_count = (
        select(func.count())
        .select_from(OrganizationMember)
        .where(OrganizationMember.organization_id == Organization.id)
        .scalar_subquery()
    )
    rows = (await db.execute(
        select(Organization, members_count).order_by(Organization.created_at)
    )).all()
    return [
        AdminOrgOut(id=org.id, name=org.name, kind=org.kind,
                    created_at=org.created_at, members=count)
        for org, count in rows
    ]


@router.post("/organizations", response_model=AdminOrgOut, status_code=201)
async def create_organization_for_user(
    body: AdminOrgCreate,
    admin: User = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
):
    """Create an organization owned (admin membership) by the given user."""
    owner = await db.get(User, body.owner_user_id)
    if owner is None:
        raise NotFoundError("Owner user not found")
    org = Organization(name=body.name, kind=body.kind, created_by=admin.id)
    db.add(org)
    await db.flush()
    db.add(OrganizationMember(
        organization_id=org.id, user_id=owner.id, role=UserRole.admin,
    ))
    if owner.active_organization_id is None:
        owner.active_organization_id = org.id
    # Same pattern as orgs.create_org: seed + flush inside the NEW org's
    # tenant context so defaults and idempotency checks bind to it.
    with tenant_context(org.id):
        await seed_organization(db, kind=org.kind)
        await db.flush()
    _platform_audit(db, user_id=admin.id, entity="organization", entity_id=org.id,
                    action="admin_create",
                    after={"name": org.name, "kind": org.kind.value,
                           "owner_user_id": str(owner.id)})
    await db.commit()
    return AdminOrgOut(id=org.id, name=org.name, kind=org.kind,
                       created_at=org.created_at, members=1)
