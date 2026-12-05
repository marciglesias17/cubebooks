"""Sales documents. A credit note is an Invoice with kind=credit_note that
references the rectified invoice. Issued documents are immutable: fixes go
through credit notes, never through UPDATE."""

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import GUID, Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.tenancy import TenantMixin


class InvoiceKind(enum.StrEnum):
    invoice = "invoice"
    credit_note = "credit_note"
    quote = "quote"  # presupuesto: never posts to accounting


class InvoiceStatus(enum.StrEnum):
    draft = "draft"
    issued = "issued"
    sent = "sent"
    partially_paid = "partially_paid"
    paid = "paid"
    overdue = "overdue"
    voided = "voided"
    # Quote-only lifecycle states
    accepted = "accepted"
    rejected = "rejected"
    invoiced = "invoiced"  # converted into an invoice


class Invoice(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("organization_id", "full_number", name="uq_invoices_full_number"),
    )

    kind: Mapped[InvoiceKind] = mapped_column(
        Enum(InvoiceKind, native_enum=False, length=15), default=InvoiceKind.invoice, nullable=False
    )
    series_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("number_series.id"))
    number: Mapped[int | None] = mapped_column(Integer)
    full_number: Mapped[str | None] = mapped_column(String(40))  # assigned on issue
    contact_id: Mapped[uuid.UUID] = mapped_column(GUID(), ForeignKey("contacts.id"), nullable=False)
    rectifies_invoice_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("invoices.id"))
    # Invoice created from a quote keeps the link back to it
    source_quote_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("invoices.id"))
    # Project this document bills, whether generated from hours/milestones or
    # attached by hand; drives project revenue and profitability.
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("projects.id"), index=True
    )

    issue_date: Mapped[date | None] = mapped_column()
    due_date: Mapped[date | None] = mapped_column()
    currency: Mapped[str] = mapped_column(String(3), default="EUR", nullable=False)
    fx_rate: Mapped[Decimal] = mapped_column(Numeric(15, 6), default=Decimal("1"), nullable=False)

    subtotal: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)
    tax_total: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)

    status: Mapped[InvoiceStatus] = mapped_column(
        Enum(InvoiceStatus, native_enum=False, length=20),
        default=InvoiceStatus.draft, nullable=False,
    )
    pdf_document_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("documents.id"))
    pdf_template_version: Mapped[int | None] = mapped_column(Integer)
    # Public share-link token, generated lazily on the first share request.
    # NULL means never shared (or revoked); revoking and re-sharing mints a
    # fresh token so old links stay dead.
    share_token: Mapped[str | None] = mapped_column(String(64), unique=True)
    tags: Mapped[list | None] = mapped_column(JSON)
    payment_method: Mapped[str | None] = mapped_column(String(60))
    notes: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))
    issued_at: Mapped[datetime | None] = mapped_column(DateTime)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)

    lines: Mapped[list[InvoiceLine]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan", order_by="InvoiceLine.position"
    )


class InvoiceLine(TenantMixin, UUIDPrimaryKeyMixin, Base):
    __tablename__ = "invoice_lines"

    invoice_id: Mapped[uuid.UUID] = mapped_column(GUID(), ForeignKey("invoices.id"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    qty: Mapped[Decimal] = mapped_column(Numeric(15, 4), default=Decimal("1"), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(15, 4), default=Decimal("0"), nullable=False)
    discount_pct: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=Decimal("0"), nullable=False)
    tax_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("taxes.id"))
    service_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("services.id"))
    # Snapshot of the applied rate: later tax-rate changes never rewrite history
    tax_rate_snapshot: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=Decimal("0"), nullable=False)
    line_subtotal: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)
    line_tax: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)
    line_total: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)

    invoice: Mapped[Invoice] = relationship(back_populates="lines")


class InvoiceEmailStatus(enum.StrEnum):
    queued = "queued"
    sent = "sent"
    failed = "failed"


class InvoiceEmail(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "invoice_emails"

    invoice_id: Mapped[uuid.UUID] = mapped_column(GUID(), ForeignKey("invoices.id"), nullable=False)
    smtp_account_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("smtp_accounts.id"))
    template_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("email_templates.id"))
    to_addr: Mapped[str] = mapped_column(String(255), nullable=False)
    cc_addr: Mapped[str | None] = mapped_column(String(255))
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[InvoiceEmailStatus] = mapped_column(
        Enum(InvoiceEmailStatus, native_enum=False, length=10),
        default=InvoiceEmailStatus.queued, nullable=False,
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    error: Mapped[str | None] = mapped_column(Text)
    # Open-tracking: opaque per-send token embedded in a 1x1 pixel in the email
    # HTML. The public pixel endpoint (share.py) resolves it untenanted and
    # records opens. Nullable + unique like share_token, so historical rows
    # (no token) and multiple NULLs coexist under the UNIQUE index.
    track_token: Mapped[str | None] = mapped_column(String(64), unique=True)
    open_count: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False, server_default="0"
    )
    opened_at: Mapped[datetime | None] = mapped_column(DateTime)       # first open
    last_opened_at: Mapped[datetime | None] = mapped_column(DateTime)  # most recent open
