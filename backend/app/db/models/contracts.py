"""Contracts sent out for electronic signature.

A contract wraps an uploaded PDF, the fields a counterparty must fill in, and
the evidence trail of what they did. The signing capability is a per-signer
token, never a per-contract one: signer A's link must never let A sign as B.

Three documents hang off a contract and each has a distinct job:
  - original_document_id: the bytes exactly as uploaded. Evidence; its hash is
    printed on the certificate. Never served inline.
  - source_document_id:   the normalized copy (page rotation baked into the
    content, active content stripped). This is what gets stamped, and the only
    one whose geometry the stored field coordinates describe.
  - signed_document_id:   the final artifact — stamped fields plus the appended
    audit-trail certificate.

Field geometry is normalized to 0..1 with a top-left origin, relative to the
page box of the *normalized* document. That maps to CSS percentages with no
conversion in the browser, and to PDF points with a single Y flip at stamp
time. Because rotation is baked in at upload, that conversion has no special
cases. Numeric (not Float) because the stamped PDF is hash-sealed evidence: a
stored value must always regenerate identical bytes.

Evidence lives in contract_events rather than the shared audit_log, which has
no IP/user-agent columns and is fed by the catch-all HTTP middleware. These
rows are append-only — they are rendered verbatim into a PDF handed to a
counterparty — and are never UPDATEd or DELETEd.
"""

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import GUID, Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.tenancy import TenantMixin


class ContractStatus(enum.StrEnum):
    draft = "draft"
    sent = "sent"
    viewed = "viewed"
    partially_signed = "partially_signed"  # multi-signer; unused while v1 ships one signer
    completed = "completed"
    declined = "declined"
    expired = "expired"
    voided = "voided"


class SignerStatus(enum.StrEnum):
    pending = "pending"
    sent = "sent"
    viewed = "viewed"
    signed = "signed"
    declined = "declined"


class SignatureKind(enum.StrEnum):
    drawn = "drawn"
    typed = "typed"


class FieldKind(enum.StrEnum):
    signature = "signature"
    initials = "initials"
    date = "date"
    text = "text"
    checkbox = "checkbox"


class ContractEventKind(enum.StrEnum):
    created = "created"
    sent = "sent"
    email_sent = "email_sent"
    email_failed = "email_failed"
    viewed = "viewed"
    downloaded = "downloaded"
    signed = "signed"
    declined = "declined"
    completed = "completed"
    certificate_generated = "certificate_generated"
    expired = "expired"
    voided = "voided"


class ContractEmailStatus(enum.StrEnum):
    queued = "queued"
    sent = "sent"
    failed = "failed"


class ContractEmailKind(enum.StrEnum):
    sign_request = "sign_request"
    completed = "completed"
    declined = "declined"


class Contract(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "contracts"
    __table_args__ = (
        Index("ix_contracts_org_status", "organization_id", "status"),
        Index("ix_contracts_org_created", "organization_id", "created_at"),
    )

    title: Mapped[str] = mapped_column(String(200), nullable=False)
    contact_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("contacts.id"))
    status: Mapped[ContractStatus] = mapped_column(
        Enum(ContractStatus, native_enum=False, length=20),
        default=ContractStatus.draft, nullable=False,
    )

    original_document_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("documents.id")
    )
    source_document_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("documents.id"))
    signed_document_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("documents.id"))
    original_sha256: Mapped[str | None] = mapped_column(String(64))
    signed_sha256: Mapped[str | None] = mapped_column(String(64))

    page_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # [{"width": 595.28, "height": 841.89}, ...] in PDF points, cached at upload
    # so the editor can lay out pages without re-parsing the PDF on every load.
    page_sizes: Mapped[list | None] = mapped_column(JSON)

    # Frozen copy of the consent text as it read when the contract was sent.
    # Editing the org setting later must never rewrite what someone accepted.
    legal_notice: Mapped[str | None] = mapped_column(Text)
    message: Mapped[str | None] = mapped_column(Text)  # sender's note, goes in the request email

    expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)
    declined_at: Mapped[datetime | None] = mapped_column(DateTime)
    voided_at: Mapped[datetime | None] = mapped_column(DateTime)
    void_reason: Mapped[str | None] = mapped_column(Text)

    notes: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list | None] = mapped_column(JSON)
    created_by: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))

    signers: Mapped[list[ContractSigner]] = relationship(
        back_populates="contract",
        cascade="all, delete-orphan",
        order_by="ContractSigner.position",
    )
    fields: Mapped[list[ContractField]] = relationship(
        back_populates="contract",
        cascade="all, delete-orphan",
        order_by="ContractField.page",
    )


class ContractSigner(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "contract_signers"
    __table_args__ = (
        UniqueConstraint("contract_id", "email", name="uq_contract_signer_email"),
        Index("ix_contract_signers_contract", "contract_id", "position"),
    )

    contract_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("contracts.id"), nullable=False
    )
    # Signing order when the contract is sequential. v1 always writes 0.
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    role_label: Mapped[str | None] = mapped_column(String(60))

    status: Mapped[SignerStatus] = mapped_column(
        Enum(SignerStatus, native_enum=False, length=12),
        default=SignerStatus.pending, nullable=False,
    )
    # The signing capability. NULL means never sent, revoked, or expired.
    # secrets.token_urlsafe(32) -> 43 chars; unique+nullable, so many NULLs
    # coexist under the index (same shape as Invoice.share_token).
    sign_token: Mapped[str | None] = mapped_column(String(64), unique=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime)

    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    first_viewed_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_viewed_at: Mapped[datetime | None] = mapped_column(DateTime)
    signed_at: Mapped[datetime | None] = mapped_column(DateTime)
    declined_at: Mapped[datetime | None] = mapped_column(DateTime)
    view_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    decline_reason: Mapped[str | None] = mapped_column(Text)

    signature_document_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("documents.id")
    )
    signature_kind: Mapped[SignatureKind | None] = mapped_column(
        Enum(SignatureKind, native_enum=False, length=10)
    )
    typed_name: Mapped[str | None] = mapped_column(String(200))

    # Hash of the exact legal notice this signer accepted, so the certificate
    # can prove *which* wording was agreed to.
    consent_sha256: Mapped[str | None] = mapped_column(String(64))
    signed_ip: Mapped[str | None] = mapped_column(String(45))  # IPv6-safe
    signed_user_agent: Mapped[str | None] = mapped_column(String(300))

    contract: Mapped[Contract] = relationship(back_populates="signers")


class ContractField(TenantMixin, UUIDPrimaryKeyMixin, Base):
    __tablename__ = "contract_fields"
    __table_args__ = (Index("ix_contract_fields_contract", "contract_id", "page"),)

    contract_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("contracts.id"), nullable=False
    )
    signer_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("contract_signers.id")
    )
    page: Mapped[int] = mapped_column(Integer, nullable=False)  # 0-based
    kind: Mapped[FieldKind] = mapped_column(
        Enum(FieldKind, native_enum=False, length=12), nullable=False
    )
    # Normalized 0..1, top-left origin. See the module docstring.
    x: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    y: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    w: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    h: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)

    required: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    label: Mapped[str | None] = mapped_column(String(80))
    value: Mapped[str | None] = mapped_column(Text)  # filled in at signing time
    # Absolute, not normalized: a font size has no meaningful ratio to a page.
    font_size_pt: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # tab order

    contract: Mapped[Contract] = relationship(back_populates="fields")


class ContractEvent(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Append-only evidence trail. created_at IS the occurrence time."""

    __tablename__ = "contract_events"
    __table_args__ = (Index("ix_contract_events_contract", "contract_id", "created_at"),)

    contract_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("contracts.id"), nullable=False
    )
    signer_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("contract_signers.id")
    )
    kind: Mapped[ContractEventKind] = mapped_column(
        Enum(ContractEventKind, native_enum=False, length=24), nullable=False
    )
    # Who caused it: an internal user acting from the panel, or an email address
    # for actions taken through a public signing link.
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    actor_email: Mapped[str | None] = mapped_column(String(255))
    ip: Mapped[str | None] = mapped_column(String(45))
    user_agent: Mapped[str | None] = mapped_column(String(300))
    meta: Mapped[dict | None] = mapped_column(JSON)


class ContractEmail(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Delivery record, written before the send and mutated to sent/failed."""

    __tablename__ = "contract_emails"

    contract_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("contracts.id"), nullable=False
    )
    signer_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("contract_signers.id")
    )
    kind: Mapped[ContractEmailKind] = mapped_column(
        Enum(ContractEmailKind, native_enum=False, length=20), nullable=False
    )
    smtp_account_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("smtp_accounts.id")
    )
    to_addr: Mapped[str] = mapped_column(String(255), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[ContractEmailStatus] = mapped_column(
        Enum(ContractEmailStatus, native_enum=False, length=10),
        default=ContractEmailStatus.queued, nullable=False,
    )
    error: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
