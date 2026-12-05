"""Inbound email ingestion state. The IMAP mailbox folders are the primary
state machine; these tables provide dedup keys and the audit/review trail."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import GUID, Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.tenancy import TenantMixin


class EmailStatus(enum.StrEnum):
    processed = "processed"
    needs_review = "needs_review"
    error = "error"
    ignored = "ignored"


class EmailMessage(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "email_messages"
    __table_args__ = (
        UniqueConstraint("imap_account_id", "message_id_header", name="uq_email_msgid"),
    )

    imap_account_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("imap_accounts.id"), nullable=False
    )
    message_id_header: Mapped[str] = mapped_column(String(255), nullable=False)
    uid: Mapped[int | None] = mapped_column(Integer)
    folder: Mapped[str | None] = mapped_column(String(100))
    from_addr: Mapped[str | None] = mapped_column(String(255))
    subject: Mapped[str | None] = mapped_column(String(500))
    received_at: Mapped[datetime | None] = mapped_column(DateTime)
    auth_results: Mapped[str | None] = mapped_column(Text)  # SPF/DKIM/DMARC header
    eml_document_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("documents.id"))
    status: Mapped[EmailStatus] = mapped_column(
        Enum(EmailStatus, native_enum=False, length=15), nullable=False
    )
    error: Mapped[str | None] = mapped_column(Text)


class SenderTrust(enum.StrEnum):
    allowlist = "allowlist"
    blocklist = "blocklist"
    unknown = "unknown"


class EmailSender(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "email_senders"
    __table_args__ = (UniqueConstraint("organization_id", "pattern", name="uq_sender_org_pattern"),)

    pattern: Mapped[str] = mapped_column(String(255), nullable=False)  # email or domain
    trust: Mapped[SenderTrust] = mapped_column(
        Enum(SenderTrust, native_enum=False, length=10), default=SenderTrust.unknown, nullable=False
    )
    # Auto-approve extraction (never payment) for trusted recurring senders
    auto_approve: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
