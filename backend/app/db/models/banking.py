"""Bank accounts and the canonical transaction model (file imports only in v1;
the schema already supports a future Wise API sync via external_id/source)."""

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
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


class BankAccountKind(enum.StrEnum):
    bank = "bank"
    cash = "cash"


class BankAccount(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "bank_accounts"

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    kind: Mapped[BankAccountKind] = mapped_column(
        Enum(BankAccountKind, native_enum=False, length=10),
        default=BankAccountKind.bank, nullable=False,
    )
    currency: Mapped[str] = mapped_column(String(3), default="EUR", nullable=False)
    iban: Mapped[str | None] = mapped_column(String(42))
    default_import_profile_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("import_profiles.id")
    )
    current_balance: Mapped[Decimal] = mapped_column(
        Numeric(15, 2), default=Decimal("0"), server_default="0.00", nullable=False
    )
    # Money already in the account before the imported history begins. The
    # balance is derived (sum of movements), which only equals the bank's figure
    # when the statements reach back to the account's opening — and they rarely
    # do, since banks export the period you ask for. Without this the balance is
    # short by a constant amount forever.
    opening_balance: Mapped[Decimal] = mapped_column(
        Numeric(15, 2), default=Decimal("0"), nullable=False
    )
    # The date `opening_balance` refers to. Informational, but it is what lets us
    # warn when older movements are imported later, which would otherwise
    # double-count the opening balance silently.
    opening_balance_date: Mapped[date | None] = mapped_column(Date())
    # Ledger account this bank account posts to (57x in the PGC-style chart)
    ledger_account_code: Mapped[str] = mapped_column(String(10), default="57200000", nullable=False)


class TxSourceFormat(enum.StrEnum):
    csv = "csv"
    n43 = "n43"
    camt053 = "camt053"
    ofx = "ofx"
    manual = "manual"
    migration = "migration"


class TxStatus(enum.StrEnum):
    unmatched = "unmatched"
    suggested = "suggested"
    matched_auto = "matched_auto"
    matched_manual = "matched_manual"
    excluded = "excluded"


class BankTransaction(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "bank_transactions"
    __table_args__ = (
        UniqueConstraint("bank_account_id", "external_id", name="uq_banktx_external"),
        UniqueConstraint("bank_account_id", "dedupe_hash", name="uq_banktx_dedupe"),
    )

    bank_account_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("bank_accounts.id"), nullable=False
    )
    # Personal-mode: direct spending category on the movement itself
    category_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("categories.id"))
    booking_date: Mapped[date] = mapped_column(nullable=False)
    value_date: Mapped[date | None] = mapped_column()
    amount: Mapped[Decimal] = mapped_column(Numeric(15, 2), nullable=False)  # signed
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    original_amount: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
    original_currency: Mapped[str | None] = mapped_column(String(3))
    fx_rate: Mapped[Decimal | None] = mapped_column(Numeric(15, 6))
    fee: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
    counterparty_name: Mapped[str | None] = mapped_column(String(255))
    counterparty_iban: Mapped[str | None] = mapped_column(String(42))
    description: Mapped[str | None] = mapped_column(Text)
    structured_ref: Mapped[str | None] = mapped_column(String(140))
    external_id: Mapped[str | None] = mapped_column(String(100))  # bank-stable unique id
    dedupe_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    source_format: Mapped[TxSourceFormat] = mapped_column(
        Enum(TxSourceFormat, native_enum=False, length=10), nullable=False
    )
    import_batch_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("import_batches.id"))
    raw_payload: Mapped[dict | None] = mapped_column(JSON)
    status: Mapped[TxStatus] = mapped_column(
        Enum(TxStatus, native_enum=False, length=15), default=TxStatus.unmatched, nullable=False
    )
    suggestions: Mapped[list | None] = mapped_column(JSON)  # serialized candidates + scores
    # Soft delete: row (and its dedupe_hash) survives so re-imports stay clean
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)


class CategoryRule(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Org-owned categorization rule, learned from a manual categorization:
    a normalized substring searched in counterparty+description assigns the
    category to future (and optionally existing) uncategorized movements.
    Runs before the built-in merchant dictionary and the AI pass."""

    __tablename__ = "category_rules"
    __table_args__ = (
        UniqueConstraint("organization_id", "pattern", name="uq_catrule_pattern"),
    )

    # Normalized with categorize._norm (lowercase, accents stripped) at write time.
    pattern: Mapped[str] = mapped_column(String(120), nullable=False)
    category_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("categories.id"), nullable=False
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Movements this rule has categorized so far — shows which rules earn their keep.
    hits: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class ImportBatch(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "import_batches"

    bank_account_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("bank_accounts.id"), nullable=False
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    source_format: Mapped[TxSourceFormat] = mapped_column(
        Enum(TxSourceFormat, native_enum=False, length=10), nullable=False
    )
    import_profile_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("import_profiles.id"))
    rows_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rows_imported: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rows_duplicated: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    imported_by: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))


class ImportProfile(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """CSV column-mapping profile, fully editable from the panel. Seeded with
    Wise / N26 / Revolut / generic defaults on first boot."""

    __tablename__ = "import_profiles"

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    bank_label: Mapped[str | None] = mapped_column(String(100))
    # {"booking_date": "Date", "amount": "Amount", "description": "Description", ...}
    column_mapping: Mapped[dict] = mapped_column(JSON, nullable=False)
    date_format: Mapped[str] = mapped_column(String(30), default="%Y-%m-%d", nullable=False)
    decimal_separator: Mapped[str] = mapped_column(String(1), default=".", nullable=False)
    delimiter: Mapped[str] = mapped_column(String(1), default=",", nullable=False)
    encoding: Mapped[str] = mapped_column(String(20), default="utf-8", nullable=False)
    skip_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_builtin_seed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
