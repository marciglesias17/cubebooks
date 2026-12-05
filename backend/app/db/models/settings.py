"""Business configuration tables — everything editable from the admin panel.

Credentials are Fernet-encrypted (columns suffixed `_encrypted`) and exposed
write-only through the API.
"""

import enum
import uuid
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, Enum, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import GUID, Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.tenancy import TenantMixin
from app.db.tenancy import require_current_org as _require_org


class Setting(TenantMixin, TimestampMixin, Base):
    """Typed key/value store, per organization. Each key has a Pydantic schema
    + code default, so the app boots with an empty table and sane defaults."""

    __tablename__ = "settings"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), default=lambda: _require_org(), primary_key=True
    )
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON, nullable=False)
    is_secret: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(String(36))


class SmtpAccount(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "smtp_accounts"

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    port: Mapped[int] = mapped_column(Integer, default=587, nullable=False)
    use_tls: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    username: Mapped[str] = mapped_column(String(255), nullable=False)
    password_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    from_addr: Mapped[str] = mapped_column(String(255), nullable=False)
    reply_to: Mapped[str | None] = mapped_column(String(255))
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class ImapAuthKind(enum.StrEnum):
    password = "password"       # regular password or app password
    xoauth2 = "xoauth2"


class ImapAccount(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "imap_accounts"

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    port: Mapped[int] = mapped_column(Integer, default=993, nullable=False)
    auth_kind: Mapped[ImapAuthKind] = mapped_column(
        Enum(ImapAuthKind, native_enum=False, length=20),
        default=ImapAuthKind.password, nullable=False,
    )
    username: Mapped[str] = mapped_column(String(255), nullable=False)
    secret_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    folder_inbox: Mapped[str] = mapped_column(String(100), default="INBOX", nullable=False)
    # Ingestion cursor: highest UID of folder_inbox already read, valid only for
    # the folder's UIDVALIDITY stored next to it. NULL = rebuild on next poll.
    # The worker never moves or flags mail; this is its only progress state.
    last_uid: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    uid_validity: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    poll_seconds: Mapped[int] = mapped_column(Integer, default=180, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Only ingest messages addressed to one of these aliases. NULL/[] = accept all
    # (backward compatible). Matched case-insensitively against the recipient headers.
    invoice_aliases: Mapped[list | None] = mapped_column(JSON, nullable=True)


class PdfTemplate(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Invoice PDF template (Jinja2 HTML + CSS), versioned, editable with preview."""

    __tablename__ = "pdf_templates"

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    html: Mapped[str] = mapped_column(Text, nullable=False)
    css: Mapped[str] = mapped_column(Text, default="", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class EmailTemplateKind(enum.StrEnum):
    invoice_send = "invoice_send"
    invoice_reminder = "invoice_reminder"
    credit_note_send = "credit_note_send"
    quote_send = "quote_send"
    contract_sign_request = "contract_sign_request"
    contract_completed = "contract_completed"
    contract_declined = "contract_declined"


class EmailTemplate(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "email_templates"

    kind: Mapped[EmailTemplateKind] = mapped_column(
        Enum(EmailTemplateKind, native_enum=False, length=30), nullable=False
    )
    language: Mapped[str] = mapped_column(String(5), default="es", nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    body_html: Mapped[str] = mapped_column(Text, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class FeatureFlag(TenantMixin, TimestampMixin, Base):
    __tablename__ = "feature_flags"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), default=lambda: _require_org(), primary_key=True
    )
    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    config: Mapped[dict | None] = mapped_column(JSON)
