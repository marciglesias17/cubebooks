import enum
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, String, false
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import GUID, Base, TimestampMixin, UUIDPrimaryKeyMixin


class UserRole(enum.StrEnum):
    admin = "admin"
    accountant = "accountant"   # the gestor: read + categorize/reconcile/export
    readonly = "readonly"


class User(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Global account. The effective role comes from the membership in the
    active organization; `role` is only the default granted at bootstrap."""

    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole, native_enum=False, length=20), default=UserRole.readonly, nullable=False
    )
    # Active org for the session; membership is checked on every request.
    # Plain GUID (no FK) to avoid circular DDL with organizations.created_by.
    active_organization_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    totp_secret: Mapped[str | None] = mapped_column(String(64))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Platform-level flag: grants access to the /admin surface across all
    # organizations. Granted to the bootstrap admin at seed time.
    is_superadmin: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    # Set when the address is confirmed via the email-verification flow
    # (or at creation for flows that already prove mailbox ownership).
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime)
