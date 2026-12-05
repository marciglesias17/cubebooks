"""Double-entry accounting: chart of accounts and journal entries.

Postings are generated automatically from business documents (invoice issue,
expense approval, reconciliation) and can also be created manually. Every
entry must balance: sum(debit) == sum(credit), enforced by the service layer.
"""

import enum
import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import (
    Boolean,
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


class AccountKind(enum.StrEnum):
    asset = "asset"
    liability = "liability"
    equity = "equity"
    income = "income"
    expense = "expense"


class ChartAccount(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __table_args__ = (UniqueConstraint("organization_id", "code", name="uq_chart_org_code"),)

    """PGC-style ledger account (8-digit codes, e.g. 70000000 Ventas)."""

    __tablename__ = "chart_accounts"

    code: Mapped[str] = mapped_column(String(10), nullable=False)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    kind: Mapped[AccountKind] = mapped_column(
        Enum(AccountKind, native_enum=False, length=10), nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class JournalSource(enum.StrEnum):
    invoice = "invoice"
    expense = "expense"
    reconciliation = "reconciliation"
    manual = "manual"


class JournalEntry(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "journal_entries"
    __table_args__ = (
        UniqueConstraint("organization_id", "year", "entry_number", name="uq_journal_year_number"),
    )

    year: Mapped[int] = mapped_column(Integer, nullable=False)
    entry_number: Mapped[int] = mapped_column(Integer, nullable=False)  # sequential per year
    entry_date: Mapped[date] = mapped_column(nullable=False)
    description: Mapped[str] = mapped_column(String(255), nullable=False)
    source: Mapped[JournalSource] = mapped_column(
        Enum(JournalSource, native_enum=False, length=15), nullable=False
    )
    source_id: Mapped[uuid.UUID | None] = mapped_column(GUID())  # invoice/expense/recon id
    reverses_entry_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("journal_entries.id"))

    lines: Mapped[list[JournalLine]] = relationship(
        back_populates="entry", cascade="all, delete-orphan", order_by="JournalLine.position"
    )


class JournalLine(TenantMixin, UUIDPrimaryKeyMixin, Base):
    __tablename__ = "journal_lines"

    entry_id: Mapped[uuid.UUID] = mapped_column(GUID(), ForeignKey("journal_entries.id"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    account_code: Mapped[str] = mapped_column(String(10), nullable=False)
    debit: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)
    credit: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    contact_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("contacts.id"))

    entry: Mapped[JournalEntry] = relationship(back_populates="lines")
