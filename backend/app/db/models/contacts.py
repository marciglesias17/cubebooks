import enum
import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Enum, ForeignKey, Integer, String, Text, false
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import GUID, Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.tenancy import TenantMixin


class ContactKind(enum.StrEnum):
    customer = "customer"
    supplier = "supplier"
    both = "both"


class Contact(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "contacts"

    kind: Mapped[ContactKind] = mapped_column(
        Enum(ContactKind, native_enum=False, length=10), nullable=False
    )
    legal_name: Mapped[str] = mapped_column(String(255), nullable=False)
    trade_name: Mapped[str | None] = mapped_column(String(255))
    tax_id: Mapped[str | None] = mapped_column(String(30))   # NRT / NIF (national id)
    vat_number: Mapped[str | None] = mapped_column(String(30))  # EU VAT id when different
    is_company: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Partner/administrator: a bank movement to/from this contact that does not
    # match a payslip net is proposed as a 551 shareholder current-account draw.
    is_shareholder: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    country: Mapped[str] = mapped_column(String(2), default="AD", nullable=False)
    address: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str | None] = mapped_column(String(100))
    postal_code: Mapped[str | None] = mapped_column(String(15))
    province: Mapped[str | None] = mapped_column(String(100))
    email: Mapped[str | None] = mapped_column(String(255))
    phone: Mapped[str | None] = mapped_column(String(40))
    mobile: Mapped[str | None] = mapped_column(String(40))
    website: Mapped[str | None] = mapped_column(String(255))
    tags: Mapped[list | None] = mapped_column(JSON)
    payment_method: Mapped[str | None] = mapped_column(String(60))
    iban: Mapped[str | None] = mapped_column(String(42))
    payment_terms_days: Mapped[int] = mapped_column(Integer, default=30, nullable=False)
    default_tax_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("taxes.id"))
    default_category_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("categories.id"))
    language: Mapped[str] = mapped_column(String(5), default="es", nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="EUR", nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime)
