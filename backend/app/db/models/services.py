"""Service/product catalog: reusable line items for invoices and quotes."""

import uuid
from decimal import Decimal

from sqlalchemy import Boolean, ForeignKey, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import GUID, Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.tenancy import TenantMixin


class Service(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "services"
    __table_args__ = (UniqueConstraint("organization_id", "code", name="uq_services_org_code"),)

    code: Mapped[str | None] = mapped_column(String(30))  # optional SKU, unique per org
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(15, 4), default=Decimal("0"), nullable=False)
    tax_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("taxes.id"))
    # Income category (maps to the ledger account used on sales reporting)
    category_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("categories.id"))
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
