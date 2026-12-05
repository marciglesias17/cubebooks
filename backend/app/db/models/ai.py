"""AI job ledger: every Anthropic call is recorded with token usage and an
estimated cost so the monthly budget guard can enforce the configured cap."""

import enum
from datetime import datetime

from sqlalchemy import JSON, DateTime, Enum, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.tenancy import TenantMixin


class AIJobKind(enum.StrEnum):
    extract_invoice = "extract_invoice"
    classify = "classify"
    suggest_match = "suggest_match"
    enrich_description = "enrich_description"


class AIJobStatus(enum.StrEnum):
    queued = "queued"
    running = "running"
    done = "done"
    failed = "failed"


class AIJob(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "ai_jobs"

    kind: Mapped[AIJobKind] = mapped_column(
        Enum(AIJobKind, native_enum=False, length=25), nullable=False
    )
    input_ref: Mapped[str | None] = mapped_column(String(100))  # e.g. expense_document:<uuid>
    model: Mapped[str | None] = mapped_column(String(50))
    status: Mapped[AIJobStatus] = mapped_column(
        Enum(AIJobStatus, native_enum=False, length=10), default=AIJobStatus.queued, nullable=False
    )
    tokens_in: Mapped[int | None] = mapped_column(Integer)
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    cost_estimate: Mapped[float | None] = mapped_column(Numeric(10, 6))
    result: Mapped[dict | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
