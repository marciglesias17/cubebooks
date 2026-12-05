"""Reconciliation links (N:M between bank transactions and invoices/expenses,
with typed write-offs) and user-configurable matching rules."""

import enum
import uuid
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    Enum,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import GUID, Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.tenancy import TenantMixin


class ReconTargetType(enum.StrEnum):
    invoice = "invoice"
    expense = "expense"
    transfer = "transfer"      # movement between own accounts
    writeoff = "writeoff"
    ledger = "ledger"          # settle a PGC account directly (no document):
                               # payroll net (465), tax liabilities (47x), 551…


class WriteoffKind(enum.StrEnum):
    bank_fee = "bank_fee"
    fx_difference = "fx_difference"
    discount = "discount"
    rounding = "rounding"


class MatchedBy(enum.StrEnum):
    rule = "rule"
    engine = "engine"
    ai = "ai"
    manual = "manual"
    migration = "migration"


class Reconciliation(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "reconciliations"

    bank_transaction_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("bank_transactions.id"), nullable=False
    )
    target_type: Mapped[ReconTargetType] = mapped_column(
        Enum(ReconTargetType, native_enum=False, length=10), nullable=False
    )
    # invoice/expense id; for transfer links, the counterpart bank transaction id;
    # for ledger links, the settled sub-item id (e.g. a payslip) or NULL
    target_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    writeoff_kind: Mapped[WriteoffKind | None] = mapped_column(
        Enum(WriteoffKind, native_enum=False, length=15)
    )
    writeoff_category_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("categories.id"))
    # target_type == ledger: the PGC account this movement settles (e.g. 46500000)
    account_code: Mapped[str | None] = mapped_column(String(10))
    # optional subledger tag on the ledger leg (shareholder Contact for 551);
    # NULL for payroll/tax settlements
    contact_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("contacts.id"))
    amount_applied: Mapped[Decimal] = mapped_column(Numeric(15, 2), nullable=False)
    matched_by: Mapped[MatchedBy] = mapped_column(
        Enum(MatchedBy, native_enum=False, length=10), nullable=False
    )
    rule_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("reconciliation_rules.id"))
    score: Mapped[float | None] = mapped_column(Float)
    explanation: Mapped[str | None] = mapped_column(String(255))
    created_by: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))


class ReconciliationRule(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """User rule: conditions (JSON) -> actions (JSON), evaluated by priority
    after dedup, before the generic matching cascade.

    conditions: {"description_regex": "...", "amount_min": ..., "amount_max": ...,
                 "sign": "debit|credit", "bank_account_id": "..."}
    actions:    {"set_contact_id": "...", "set_category_id": "...",
                 "writeoff_kind": "bank_fee", "auto_exclude": true}
    """

    __tablename__ = "reconciliation_rules"

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    conditions: Mapped[dict] = mapped_column(JSON, nullable=False)
    actions: Mapped[dict] = mapped_column(JSON, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class ReconAlias(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Learned counterparty alias: normalized bank counterparty string -> contact.

    Upserted on every manual match so the engine recognizes payers/payees whose
    bank descriptor never resembles the contact's legal name. `pattern` holds the
    output of engine.normalize_counterparty(), one contact per pattern per org
    (the latest manual decision wins)."""

    __tablename__ = "recon_aliases"
    __table_args__ = (
        UniqueConstraint("organization_id", "pattern", name="uq_recon_alias_org_pattern"),
    )

    pattern: Mapped[str] = mapped_column(String(255), nullable=False)
    contact_id: Mapped[uuid.UUID] = mapped_column(GUID(), ForeignKey("contacts.id"), nullable=False)
