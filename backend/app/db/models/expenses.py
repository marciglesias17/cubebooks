"""Purchase side: incoming documents (from upload/email/migration) flow through
a review state machine; approval creates the accounting-relevant Expense."""

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    DateTime,
    Enum,
    Float,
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


class ExpenseDocSource(enum.StrEnum):
    upload = "upload"
    email = "email"
    migration = "migration"


class ExpenseDocStatus(enum.StrEnum):
    received = "received"
    extracting = "extracting"
    pending_review = "pending_review"
    approved = "approved"
    rejected = "rejected"
    duplicate = "duplicate"


class ExpenseDocument(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "expense_documents"

    source: Mapped[ExpenseDocSource] = mapped_column(
        Enum(ExpenseDocSource, native_enum=False, length=10), nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(GUID(), ForeignKey("documents.id"), nullable=False)
    email_message_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("email_messages.id"))
    received_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    status: Mapped[ExpenseDocStatus] = mapped_column(
        Enum(ExpenseDocStatus, native_enum=False, length=20),
        default=ExpenseDocStatus.received, nullable=False,
    )
    ai_extraction: Mapped[dict | None] = mapped_column(JSON)
    ai_confidence: Mapped[float | None] = mapped_column(Float)
    ai_model: Mapped[str | None] = mapped_column(String(50))
    review_flags: Mapped[list | None] = mapped_column(JSON)  # e.g. ["new_sender", "dmarc_fail"]
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)


class ExpenseStatus(enum.StrEnum):
    pending = "pending"
    paid = "paid"
    disputed = "disputed"


class Expense(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "expenses"
    # Business-level dedup: same supplier + invoice number + total = same expense
    __table_args__ = (
        UniqueConstraint(
            "contact_id", "supplier_invoice_number", "total", name="uq_expenses_business_dedup"
        ),
        UniqueConstraint("organization_id", "internal_number", name="uq_expenses_internal_number"),
    )

    expense_document_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("expense_documents.id")
    )
    internal_number: Mapped[str | None] = mapped_column(String(40))  # PUR00001, unique per org
    # Nullable: personal-org expenses may carry only a merchant name
    contact_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("contacts.id"))
    merchant: Mapped[str | None] = mapped_column(String(150))
    supplier_invoice_number: Mapped[str | None] = mapped_column(String(60))
    issue_date: Mapped[date | None] = mapped_column()
    due_date: Mapped[date | None] = mapped_column()
    currency: Mapped[str] = mapped_column(String(3), default="EUR", nullable=False)
    fx_rate: Mapped[Decimal] = mapped_column(Numeric(15, 6), default=Decimal("1"), nullable=False)
    subtotal: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)
    tax_total: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)
    category_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("categories.id"))
    tax_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("taxes.id"))
    # Direct cost charged to a project (counts against its margin)
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("projects.id"), index=True
    )
    status: Mapped[ExpenseStatus] = mapped_column(
        Enum(ExpenseStatus, native_enum=False, length=10),
        default=ExpenseStatus.pending, nullable=False,
    )
    tags: Mapped[list | None] = mapped_column(JSON)
    payment_method: Mapped[str | None] = mapped_column(String(60))
    notes: Mapped[str | None] = mapped_column(Text)

    lines: Mapped[list[ExpenseLine]] = relationship(
        back_populates="expense", cascade="all, delete-orphan", order_by="ExpenseLine.position"
    )


class ExpenseLine(TenantMixin, UUIDPrimaryKeyMixin, Base):
    __tablename__ = "expense_lines"

    expense_id: Mapped[uuid.UUID] = mapped_column(GUID(), ForeignKey("expenses.id"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    qty: Mapped[Decimal | None] = mapped_column(Numeric(15, 4))
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(15, 4))
    line_total: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)

    expense: Mapped[Expense] = relationship(back_populates="lines")
