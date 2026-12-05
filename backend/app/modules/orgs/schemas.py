"""Pydantic schemas for the organizations module."""

import uuid
from datetime import datetime

from pydantic import BaseModel, EmailStr, Field

from app.db.models.orgs import InvitationStatus, OrganizationKind
from app.db.models.users import UserRole


class OrgCreate(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    kind: OrganizationKind = OrganizationKind.business


class OrgOut(BaseModel):
    id: uuid.UUID
    name: str
    kind: OrganizationKind
    role: UserRole
    is_active: bool


class MemberOut(BaseModel):
    id: uuid.UUID          # membership id
    user_id: uuid.UUID
    name: str
    email: str
    role: UserRole


class MemberUpdate(BaseModel):
    role: UserRole


class InvitationCreate(BaseModel):
    email: EmailStr
    role: UserRole = UserRole.readonly


class InvitationOut(BaseModel):
    id: uuid.UUID
    email: str
    role: UserRole
    token: str
    invite_url: str
    email_sent: bool


class PendingInvitationOut(BaseModel):
    id: uuid.UUID
    email: str
    role: UserRole
    token: str
    invite_url: str
    created_at: datetime
    expires_at: datetime


class InvitationPublicOut(BaseModel):
    organization_name: str
    email: str
    needs_registration: bool
    status: InvitationStatus
    expired: bool


class InvitationAccept(BaseModel):
    # Required only when the invited email has no account yet.
    name: str | None = None
    password: str | None = None
