"""Payment-method catalog: panel-managed options feeding UI selects.

Invoices/expenses/contacts keep their free-text `payment_method` column;
this table only provides the choices offered by the frontend."""

import enum

from sqlalchemy import Boolean, Enum, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.tenancy import TenantMixin


class PaymentMethodKind(enum.StrEnum):
    transfer = "transfer"
    card = "card"
    direct_debit = "direct_debit"
    paypal = "paypal"
    cash = "cash"
    other = "other"


class PaymentMethod(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "payment_methods"
    __table_args__ = (
        UniqueConstraint("organization_id", "name", name="uq_payment_methods_org_name"),
    )

    name: Mapped[str] = mapped_column(String(80), nullable=False)
    kind: Mapped[PaymentMethodKind] = mapped_column(
        Enum(PaymentMethodKind, native_enum=False, length=20),
        default=PaymentMethodKind.other, nullable=False,
    )
    # Free text (e.g. IBAN, payment terms) — printed nowhere yet, future PDF use
    instructions: Mapped[str | None] = mapped_column(Text)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
