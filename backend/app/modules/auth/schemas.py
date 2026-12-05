import uuid

from pydantic import BaseModel, EmailStr, Field

from app.db.models.orgs import OrganizationKind
from app.db.models.users import UserRole


class LoginRequest(BaseModel):
    email: EmailStr
    password: str
    totp_code: str | None = None
    # Alternative second factor when the authenticator app is unavailable.
    recovery_code: str | None = None
    turnstile_token: str | None = None


class UserOut(BaseModel):
    id: uuid.UUID
    email: str
    name: str
    role: UserRole
    is_active: bool
    has_totp: bool = False
    email_verified: bool = False

    model_config = {"from_attributes": True}


class OrgMembershipOut(BaseModel):
    id: uuid.UUID
    name: str
    kind: OrganizationKind
    role: UserRole


class MeOut(UserOut):
    """Enriched /auth/me response; /login keeps returning plain UserOut."""

    is_superadmin: bool = False
    organizations: list[OrgMembershipOut] = []
    active_organization_id: uuid.UUID | None = None
    active_organization_kind: OrganizationKind | None = None


class UserCreate(BaseModel):
    email: EmailStr
    name: str
    password: str = Field(min_length=8)
    role: UserRole = UserRole.readonly


class UserUpdate(BaseModel):
    name: str | None = None
    password: str | None = Field(default=None, min_length=8)
    role: UserRole | None = None
    is_active: bool | None = None


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8)


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    password: str = Field(min_length=8)


class PasswordResetInfoOut(BaseModel):
    """Public token check for the reset form: never leaks the full address."""

    valid: bool
    expired: bool = False
    email: str | None = None  # masked, e.g. m***@example.com


# ---- Two-factor authentication (TOTP) ----


class TotpStatusOut(BaseModel):
    enabled: bool
    recovery_codes_remaining: int = 0


class TotpSetupOut(BaseModel):
    """Enrolment material. The secret is also returned as text so it can be
    typed into an authenticator that cannot scan."""

    secret: str
    otpauth_uri: str
    qr_svg: str


class TotpSetupRequest(BaseModel):
    password: str


class TotpEnableRequest(BaseModel):
    # No `secret` field on purpose: the server reads the pending secret it
    # issued, so a client cannot activate a factor of its own choosing.
    code: str = Field(min_length=6, max_length=6)


class TotpEnableOut(BaseModel):
    ok: bool = True
    recovery_codes: list[str]  # shown once, never retrievable again


class TotpDisableRequest(BaseModel):
    password: str


class RecoveryCodesRequest(BaseModel):
    password: str


class RecoveryCodesOut(BaseModel):
    recovery_codes: list[str]
