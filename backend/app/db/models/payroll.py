"""Payroll (Andorra): employees, monthly payroll runs and payslips.

Percentages (CASS employee/employer, IRPF withholding) live per employee so
each contract can differ; company-wide defaults come from panel settings.
Confirming a run posts the aggregate journal entry:
  D 64000000 gross + D 64200000 employer CASS
  C 47510000 IRPF withheld, C 47600000 CASS payable, C 46500000 net payable.
"""

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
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
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import GUID, Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.tenancy import TenantMixin


class Employee(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "employees"

    name: Mapped[str] = mapped_column(String(150), nullable=False)
    tax_id: Mapped[str | None] = mapped_column(String(30))       # NRT / passport
    cass_number: Mapped[str | None] = mapped_column(String(30))
    email: Mapped[str | None] = mapped_column(String(255))
    iban: Mapped[str | None] = mapped_column(String(42))
    position: Mapped[str | None] = mapped_column(String(100))
    # Panel user behind this employee, so time tracking knows whose hours to log.
    # Uniqueness per organization is enforced in the service layer.
    user_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"), index=True)
    gross_monthly: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)
    # Manual override of the cost per hour; NULL derives it from gross + employer CASS
    hourly_cost: Mapped[Decimal | None] = mapped_column(Numeric(15, 4))
    irpf_pct: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=Decimal("0"), nullable=False)
    cass_employee_pct: Mapped[Decimal] = mapped_column(
        Numeric(6, 3), default=Decimal("6.5"), nullable=False
    )
    cass_employer_pct: Mapped[Decimal] = mapped_column(
        Numeric(6, 3), default=Decimal("15.5"), nullable=False
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    hired_at: Mapped[date | None] = mapped_column()
    terminated_at: Mapped[date | None] = mapped_column()
    notes: Mapped[str | None] = mapped_column(Text)


class PayrollRunStatus(enum.StrEnum):
    draft = "draft"          # editable payslips
    confirmed = "confirmed"  # journal entry posted, payslips frozen
    paid = "paid"


class PayrollRun(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "payroll_runs"
    __table_args__ = (
        UniqueConstraint("organization_id", "year", "month", name="uq_payroll_year_month"),
    )

    year: Mapped[int] = mapped_column(Integer, nullable=False)
    month: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[PayrollRunStatus] = mapped_column(
        Enum(PayrollRunStatus, native_enum=False, length=10),
        default=PayrollRunStatus.draft, nullable=False,
    )
    notes: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime)

    payslips: Mapped[list[Payslip]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )


class Payslip(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "payslips"
    __table_args__ = (
        UniqueConstraint("payroll_run_id", "employee_id", name="uq_payslip_run_employee"),
    )

    payroll_run_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("payroll_runs.id"), nullable=False
    )
    employee_id: Mapped[uuid.UUID] = mapped_column(GUID(), ForeignKey("employees.id"), nullable=False)
    gross: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)
    irpf_amount: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)
    cass_employee: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)
    cass_employer: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)
    net: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)
    # Uploaded external payslip PDF or the generated one
    document_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("documents.id"))
    notes: Mapped[str | None] = mapped_column(Text)

    run: Mapped[PayrollRun] = relationship(back_populates="payslips")
