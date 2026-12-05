"""Recurring invoices: a template that materializes real invoices on schedule.

A daily worker cron picks templates whose next_run_date is due, creates the
invoice (draft, or issued — optionally emailed), records the run, and advances
next_run_date by the configured frequency.
"""

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import GUID, Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.tenancy import TenantMixin


class RecurringFrequency(enum.StrEnum):
    weekly = "weekly"
    monthly = "monthly"
    quarterly = "quarterly"
    yearly = "yearly"


class RecurringInvoice(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "recurring_invoices"

    name: Mapped[str] = mapped_column(String(120), nullable=False)
    contact_id: Mapped[uuid.UUID] = mapped_column(GUID(), ForeignKey("contacts.id"), nullable=False)
    series_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("number_series.id"))
    frequency: Mapped[RecurringFrequency] = mapped_column(
        Enum(RecurringFrequency, native_enum=False, length=10),
        default=RecurringFrequency.monthly, nullable=False,
    )
    # Every N frequency units (e.g. every 2 months)
    interval: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    next_run_date: Mapped[date] = mapped_column(nullable=False)
    end_date: Mapped[date | None] = mapped_column()
    auto_issue: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    auto_send: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="EUR", nullable=False)
    payment_method: Mapped[str | None] = mapped_column(String(60))
    tags: Mapped[list | None] = mapped_column(JSON)
    notes: Mapped[str | None] = mapped_column(Text)
    # [{description, qty, unit_price, discount_pct, tax_id}]
    template_lines: Mapped[list] = mapped_column(JSON, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_by: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))


class RecurringRunStatus(enum.StrEnum):
    created = "created"     # draft invoice created
    issued = "issued"
    sent = "sent"
    failed = "failed"


class RecurringRun(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Audit of each materialization (one per due date, idempotent)."""

    __tablename__ = "recurring_runs"
    __table_args__ = (
        UniqueConstraint("recurring_invoice_id", "run_date", name="uq_recurring_run_date"),
    )

    recurring_invoice_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("recurring_invoices.id"), nullable=False
    )
    run_date: Mapped[date] = mapped_column(nullable=False)
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("invoices.id"))
    status: Mapped[RecurringRunStatus] = mapped_column(
        Enum(RecurringRunStatus, native_enum=False, length=10), nullable=False
    )
    amount_total: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
    error: Mapped[str | None] = mapped_column(Text)
