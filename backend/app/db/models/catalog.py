"""Catalog tables: taxes (with validity windows), category tree, number series."""

import enum
import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import Boolean, Date, Enum, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import GUID, Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.tenancy import TenantMixin


class TaxKind(enum.StrEnum):
    igi = "igi"                 # Andorran IGI
    vat = "vat"                 # EU VAT (optional)
    withholding = "withholding"  # negative rate
    other = "other"


class Tax(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "taxes"

    name: Mapped[str] = mapped_column(String(80), nullable=False)
    rate: Mapped[Decimal] = mapped_column(Numeric(6, 3), nullable=False)
    kind: Mapped[TaxKind] = mapped_column(
        Enum(TaxKind, native_enum=False, length=20), default=TaxKind.igi, nullable=False
    )
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class CategoryKind(enum.StrEnum):
    income = "income"
    expense = "expense"


class Category(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "categories"

    parent_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("categories.id"))
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    kind: Mapped[CategoryKind] = mapped_column(
        Enum(CategoryKind, native_enum=False, length=10), nullable=False
    )
    # Optional mapping to the gestor's chart of accounts
    account_code: Mapped[str | None] = mapped_column(String(20))


class SeriesDocType(enum.StrEnum):
    invoice = "invoice"
    credit_note = "credit_note"
    quote = "quote"
    purchase = "purchase"  # internal number for received invoices


class NumberSeries(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Sequential numbering per series. `format` supports %YYYY% and %N…N%
    placeholders (e.g. '%YYYY%-A-%NNNN%' → 2026-A-0042)."""

    __tablename__ = "number_series"

    doc_type: Mapped[SeriesDocType] = mapped_column(
        Enum(SeriesDocType, native_enum=False, length=20), nullable=False
    )
    prefix: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    format: Mapped[str] = mapped_column(String(50), default="%YYYY%-%NNNN%", nullable=False)
    next_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    year_reset: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    current_year: Mapped[int | None] = mapped_column(Integer)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
