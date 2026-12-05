"""Organizations: listing/creation/switching, member role management and
email invitations (including the public token endpoints used by /invite/*)."""

import secrets
import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit
from app.core.config import get_infra
from app.core.deps import get_current_user, get_current_user_optional_org, require_role
from app.core.errors import ConflictError, InvalidStateError, NotFoundError
from app.core.ratelimit import rate_limit
from app.core.security import hash_password
from app.db.base import utcnow
from app.db.models.orgs import (
    Invitation,
    InvitationStatus,
    Organization,
    OrganizationMember,
)
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.db.tenancy import require_current_org, tenant_context
from app.modules.orgs import schemas as s
from app.modules.orgs.emailer import send_invitation_email
from app.seeds import seed_organization

router = APIRouter(prefix="/orgs", tags=["orgs"])

org_admin = require_role(UserRole.admin)

INVITATION_EXPIRY_DAYS = 14
MIN_PASSWORD_LENGTH = 8


async def _memberships_with_orgs(db: AsyncSession, user_id: uuid.UUID):
    return (await db.execute(
        select(OrganizationMember, Organization)
        .join(Organization, Organization.id == OrganizationMember.organization_id)
        .where(OrganizationMember.user_id == user_id)
        .order_by(OrganizationMember.created_at)
    )).all()


async def _ensure_other_admin(
    db: AsyncSession, org_id: uuid.UUID, membership_id: uuid.UUID
) -> None:
    """Guard: the organization must never be left without an admin."""
    others = (await db.execute(
        select(func.count()).select_from(OrganizationMember).where(
            OrganizationMember.organization_id == org_id,
            OrganizationMember.role == UserRole.admin,
            OrganizationMember.id != membership_id,
        )
    )).scalar()
    if not others:
        raise InvalidStateError("The organization must keep at least one admin")


def _invite_url(token: str) -> str:
    return f"{get_infra().public_url}/invite/{token}"


# ---- My organizations ----


@router.get("", response_model=list[s.OrgOut])
async def list_my_orgs(
    user: User = Depends(get_current_user_optional_org), db: AsyncSession = Depends(get_db)
):
    rows = await _memberships_with_orgs(db, user.id)
    return [
        s.OrgOut(id=org.id, name=org.name, kind=org.kind, role=membership.role,
                 is_active=org.id == user.active_organization_id)
        for membership, org in rows
    ]


@router.post("", response_model=s.OrgOut, status_code=201)
async def create_org(
    body: s.OrgCreate,
    user: User = Depends(get_current_user_optional_org),
    db: AsyncSession = Depends(get_db),
):
    """Any authenticated user can create an organization; they become its admin
    and the new organization becomes their active one. Membership-less users
    (created from the /admin panel) use this to create their first one — the
    seeding below runs inside tenant_context(org.id), so no prior ctx needed."""
    org = Organization(name=body.name, kind=body.kind, created_by=user.id)
    db.add(org)
    await db.flush()
    db.add(OrganizationMember(
        organization_id=org.id, user_id=user.id, role=UserRole.admin,
    ))
    user.active_organization_id = org.id
    # Seed per-org defaults (branched by kind: business gets taxes/series/chart,
    # personal gets spending categories) inside the NEW org's tenant context:
    # inserts pick up its organization_id and the idempotency count checks are
    # scoped to it. Flush inside the context so column defaults evaluate against
    # the right organization.
    with tenant_context(org.id):
        await seed_organization(db, kind=org.kind)
        await audit(db, user_id=user.id, entity="organization", entity_id=org.id,
                    action="create", after={"name": org.name, "kind": org.kind.value})
        await db.flush()
    await db.commit()
    return s.OrgOut(id=org.id, name=org.name, kind=org.kind, role=UserRole.admin,
                    is_active=True)


# ---- Members of the active organization ----


@router.get("/current/members", response_model=list[s.MemberOut])
async def list_members(
    _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    org_id = require_current_org()
    rows = (await db.execute(
        select(OrganizationMember, User)
        .join(User, User.id == OrganizationMember.user_id)
        .where(OrganizationMember.organization_id == org_id)
        .order_by(OrganizationMember.created_at)
    )).all()
    return [
        s.MemberOut(id=m.id, user_id=u.id, name=u.name, email=u.email, role=m.role)
        for m, u in rows
    ]


@router.patch("/current/members/{membership_id}", response_model=s.MemberOut)
async def update_member(
    membership_id: uuid.UUID,
    body: s.MemberUpdate,
    admin: User = Depends(org_admin),
    db: AsyncSession = Depends(get_db),
):
    org_id = require_current_org()
    membership = await db.get(OrganizationMember, membership_id)
    if membership is None or membership.organization_id != org_id:
        raise NotFoundError("Membership not found")
    if membership.role == UserRole.admin and body.role != UserRole.admin:
        await _ensure_other_admin(db, org_id, membership.id)
    before = membership.role.value
    membership.role = body.role
    member_user = await db.get(User, membership.user_id)
    await audit(db, user_id=admin.id, entity="org_member", entity_id=membership.id,
                action="update", before={"role": before}, after={"role": body.role.value})
    await db.commit()
    return s.MemberOut(id=membership.id, user_id=member_user.id, name=member_user.name,
                       email=member_user.email, role=membership.role)


@router.delete("/current/members/{membership_id}")
async def remove_member(
    membership_id: uuid.UUID,
    admin: User = Depends(org_admin),
    db: AsyncSession = Depends(get_db),
):
    org_id = require_current_org()
    membership = await db.get(OrganizationMember, membership_id)
    if membership is None or membership.organization_id != org_id:
        raise NotFoundError("Membership not found")
    if membership.role == UserRole.admin:
        await _ensure_other_admin(db, org_id, membership.id)
    member_user = await db.get(User, membership.user_id)
    if member_user is not None and member_user.active_organization_id == org_id:
        # get_current_user falls back to their first remaining membership.
        member_user.active_organization_id = None
    await db.delete(membership)
    await audit(db, user_id=admin.id, entity="org_member", entity_id=membership.id,
                action="delete", before={"user_id": str(membership.user_id),
                                         "role": membership.role.value})
    await db.commit()
    return {"ok": True}


# ---- Invitations (admin of the active organization) ----


@router.post("/current/invitations", response_model=s.InvitationOut, status_code=201)
async def create_invitation(
    body: s.InvitationCreate,
    admin: User = Depends(org_admin),
    db: AsyncSession = Depends(get_db),
    _rl: None = Depends(rate_limit("invite", 30, 3600)),
):
    org_id = require_current_org()
    org = await db.get(Organization, org_id)
    invitation = Invitation(
        organization_id=org_id,
        email=body.email,
        role=body.role,
        token=secrets.token_urlsafe(32),
        invited_by=admin.id,
        expires_at=utcnow() + timedelta(days=INVITATION_EXPIRY_DAYS),
    )
    db.add(invitation)
    await db.flush()
    invite_url = _invite_url(invitation.token)
    # Best-effort: failures (no SMTP configured, network, auth) never block.
    email_sent = await send_invitation_email(db, body.email, org.name, invite_url)
    await audit(db, user_id=admin.id, entity="invitation", entity_id=invitation.id,
                action="create",
                after={"email": body.email, "role": body.role.value, "email_sent": email_sent})
    await db.commit()
    return s.InvitationOut(
        id=invitation.id, email=invitation.email, role=invitation.role,
        token=invitation.token, invite_url=invite_url, email_sent=email_sent,
    )


@router.get("/current/invitations", response_model=list[s.PendingInvitationOut])
async def list_pending_invitations(
    _: User = Depends(org_admin), db: AsyncSession = Depends(get_db)
):
    org_id = require_current_org()
    rows = (await db.execute(
        select(Invitation).where(
            Invitation.organization_id == org_id,
            Invitation.status == InvitationStatus.pending,
        ).order_by(Invitation.created_at)
    )).scalars().all()
    return [
        s.PendingInvitationOut(
            id=i.id, email=i.email, role=i.role, token=i.token,
            invite_url=_invite_url(i.token),
            created_at=i.created_at, expires_at=i.expires_at,
        )
        for i in rows
    ]


@router.delete("/current/invitations/{invitation_id}")
async def revoke_invitation(
    invitation_id: uuid.UUID,
    admin: User = Depends(org_admin),
    db: AsyncSession = Depends(get_db),
):
    org_id = require_current_org()
    invitation = await db.get(Invitation, invitation_id)
    if invitation is None or invitation.organization_id != org_id:
        raise NotFoundError("Invitation not found")
    if invitation.status != InvitationStatus.pending:
        raise InvalidStateError("Only pending invitations can be revoked")
    invitation.status = InvitationStatus.revoked
    await audit(db, user_id=admin.id, entity="invitation", entity_id=invitation.id,
                action="revoke", after={"email": invitation.email})
    await db.commit()
    return {"ok": True}


# ---- Public invitation endpoints (no auth: consumed by /invite/{token}) ----


@router.get("/invitations/{token}", response_model=s.InvitationPublicOut)
async def invitation_info(token: str, db: AsyncSession = Depends(get_db)):
    invitation = (await db.execute(
        select(Invitation).where(Invitation.token == token)
    )).scalar_one_or_none()
    if invitation is None:
        raise NotFoundError("Invitation not found")
    org = await db.get(Organization, invitation.organization_id)
    existing = (await db.execute(
        select(User.id).where(User.email == invitation.email)
    )).scalar_one_or_none()
    return s.InvitationPublicOut(
        organization_name=org.name,
        email=invitation.email,
        needs_registration=existing is None,
        status=invitation.status,
        expired=invitation.expires_at < utcnow(),
    )


@router.post("/invitations/{token}/accept")
async def accept_invitation(
    token: str, body: s.InvitationAccept, db: AsyncSession = Depends(get_db)
):
    invitation = (await db.execute(
        select(Invitation).where(Invitation.token == token)
    )).scalar_one_or_none()
    if invitation is None:
        raise NotFoundError("Invitation not found")
    if invitation.status != InvitationStatus.pending:
        raise InvalidStateError("Invitation is no longer valid")
    if invitation.expires_at < utcnow():
        raise InvalidStateError("Invitation has expired")

    user = (await db.execute(
        select(User).where(User.email == invitation.email)
    )).scalar_one_or_none()
    if user is None:
        # Registration path: the invited email has no account yet.
        if not body.name or not body.password:
            raise InvalidStateError("Name and password are required to register")
        if len(body.password) < MIN_PASSWORD_LENGTH:
            raise InvalidStateError(
                f"Password must be at least {MIN_PASSWORD_LENGTH} characters"
            )
        user = User(
            email=invitation.email, name=body.name,
            password_hash=hash_password(body.password),
            role=UserRole.readonly,  # global default; the org role is on the membership
        )
        db.add(user)
        await db.flush()
    else:
        already = (await db.execute(
            select(OrganizationMember.id).where(
                OrganizationMember.user_id == user.id,
                OrganizationMember.organization_id == invitation.organization_id,
            )
        )).scalar_one_or_none()
        if already is not None:
            raise ConflictError("Already a member of this organization")

    db.add(OrganizationMember(
        organization_id=invitation.organization_id,
        user_id=user.id,
        role=invitation.role,
    ))
    user.active_organization_id = invitation.organization_id
    invitation.status = InvitationStatus.accepted
    invitation.accepted_at = utcnow()
    # Flush inside the org's tenant context so the AuditLog row (org from ctx
    # at flush time) is attributed to the inviting organization.
    with tenant_context(invitation.organization_id):
        await audit(db, user_id=user.id, entity="invitation", entity_id=invitation.id,
                    action="accept", after={"email": invitation.email,
                                            "role": invitation.role.value})
        await db.flush()
    await db.commit()
    return {"ok": True}


# ---- Switch active organization ----


@router.delete("/{org_id}")
async def delete_org(
    org_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Permanently delete an organization and every row it owns.

    Requires being an admin of that organization, and the requester must keep
    at least one other membership so they are never locked out.
    """
    from app.db.models.users import UserRole
    from app.modules.orgs.purge import purge_organization

    membership = (await db.execute(
        select(OrganizationMember).where(
            OrganizationMember.user_id == user.id,
            OrganizationMember.organization_id == org_id,
        )
    )).scalar_one_or_none()
    if membership is None or membership.role != UserRole.admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Solo un admin de la organización puede eliminarla")
    other = (await db.execute(
        select(OrganizationMember.id).where(
            OrganizationMember.user_id == user.id,
            OrganizationMember.organization_id != org_id,
        ).limit(1)
    )).scalar_one_or_none()
    if other is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "No puedes eliminar tu única organización — crea otra antes",
        )
    org = await db.get(Organization, org_id)
    name = org.name if org else str(org_id)
    await purge_organization(db, org_id)
    await db.commit()
    return {"ok": True, "deleted": name}


@router.post("/{org_id}/switch")
async def switch_org(
    org_id: uuid.UUID,
    user: User = Depends(get_current_user_optional_org),
    db: AsyncSession = Depends(get_db),
):
    membership = (await db.execute(
        select(OrganizationMember).where(
            OrganizationMember.user_id == user.id,
            OrganizationMember.organization_id == org_id,
        )
    )).scalar_one_or_none()
    if membership is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not a member of that organization")
    user.active_organization_id = org_id
    await db.commit()
    return {"ok": True}
