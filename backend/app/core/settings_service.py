"""Business settings service: typed key/value config stored in DB.

Each key is declared in SETTINGS_REGISTRY with a Pydantic model and a code
default, so the app boots with an empty table. Values are cached in-process
and invalidated via Redis pub/sub so API and workers pick up changes live.
"""

import json
from typing import Any

from pydantic import BaseModel, field_validator
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_infra
from app.db.models.settings import Setting
from app.db.tenancy import require_current_org

INVALIDATION_CHANNEL = "cubebooks:settings:invalidate"


class CompanySettings(BaseModel):
    legal_name: str = "Mi Empresa"
    tax_id: str = ""                    # NRT
    address: str = ""
    country: str = "AD"
    email: str = ""                     # printed on invoice PDFs (issuer block)
    phone: str = ""                     # printed on invoice PDFs (issuer block)
    # Free text (IBAN/BIC/holder) always printed in the invoice "Datos de pago"
    # block. Independent of the per-invoice payment method, so it shows on every
    # invoice — the method's own instructions, when set, take precedence.
    bank_details: str = ""
    base_currency: str = "EUR"
    logo_document_id: str | None = None
    invoice_footer: str = ""
    pdf_accent_color: str = "#1a3a6b"  # headline/total accent on PDFs
    languages: list[str] = ["es", "ca", "en"]


class AISettings(BaseModel):
    model: str = "claude-opus-4-8"
    monthly_budget_eur: float = 50.0
    confidence_review_threshold: float = 0.85  # below → flagged for careful review
    extra_instructions: str = ""               # appended AFTER the cached system prefix
    # Scanner auto-approval (default OFF). When enabled, a freshly-extracted
    # expense document is approved into an Expense automatically — creating the
    # supplier if needed and posting its journal entry, with no human review —
    # only when its ai_confidence >= auto_approve_min_confidence AND it carries
    # no blocking review flag. This auto-posts real accounting entries, so it is
    # deliberately gated and defaults off.
    auto_approve_enabled: bool = False
    auto_approve_min_confidence: float = 0.95
    # AI reconciliation suggestions for the residual (opt-in, async worker pass).
    # Proposes a posting (write-off / advisory) for no-document movements the
    # deterministic engine and ledger rails left unmatched. Never auto-applies.
    recon_suggest_enabled: bool = False
    recon_suggest_model: str = "claude-sonnet-5"
    recon_suggest_max_movements: int = 200   # per run, a cost backstop


class ReconciliationSettings(BaseModel):
    date_window_days: int = 21
    amount_tolerance_abs: float = 2.0
    amount_tolerance_pct: float = 1.0
    fuzzy_auto_threshold: float = 92.0   # score 0-100 required to auto-match
    fuzzy_margin: float = 8.0            # required lead over 2nd candidate
    suggest_threshold: float = 70.0
    detect_transfers: bool = True        # pair opposite movements between own accounts
    group_matching: bool = True          # one payment covering several documents
    match_settled: bool = False          # offer already-paid docs (migrated backlogs) as suggestions
    auto_match_settled: bool = True      # unambiguous historical matches may auto-link (needs match_settled)
    detect_ledger: bool = True           # suggest settling open ledger liabilities (payroll net 465, …)


class PayrollSettings(BaseModel):
    auto_generate: bool = False        # create the month's draft run automatically
    day_of_month: int = 25             # from this day on, the cron may generate it
    auto_confirm: bool = False         # post the journal entry without review


class InvoicingSettings(BaseModel):
    default_payment_terms_days: int = 30
    overdue_reminders_enabled: bool = False
    reminder_after_days: int = 7


class ContractSettings(BaseModel):
    """Electronic signature defaults. The legal notice is snapshotted onto each
    contract when it is sent, so editing it here never rewrites what somebody
    already accepted."""

    legal_notice: str = (
        "Al marcar esta casilla y firmar, acepto que mi firma electrónica y los datos "
        "de la traza de auditoría (fecha y hora, dirección IP y navegador) tienen la "
        "misma validez que una firma manuscrita, y que quedan incorporados al documento."
    )
    default_expiry_days: int = 30
    signature_label_on_stamp: bool = True
    typed_signature_enabled: bool = True

    @field_validator("default_expiry_days")
    @classmethod
    def _sane_expiry(cls, v: int) -> int:
        if not 1 <= v <= 365:
            raise ValueError("default_expiry_days must be between 1 and 365")
        return v


class AccountantExportSettings(BaseModel):
    """Scheduled monthly CSV export of sales (ventas) and purchases (compras)
    emailed to the accountant (gestoría). Edited from Settings → Gestoría."""

    enabled: bool = False
    day_of_month: int = 1              # cron sends on/after this day of the month
    send_hour: int = 6                 # 0-23, worker-local hour (see tasks docstring)
    recipients: list[str] = []         # gestoría To: addresses
    include_sales: bool = True         # ventas = invoices
    include_purchases: bool = True     # compras = expenses
    period: str = "previous_month"     # only value today; reserved for future
    file_format: str = "csv"           # "csv" | "xlsx"

    @field_validator("day_of_month")
    @classmethod
    def _day_bounds(cls, v: int) -> int:
        if not 1 <= v <= 28:           # 28 avoids short-month surprises
            raise ValueError("day_of_month must be 1-28")
        return v

    @field_validator("send_hour")
    @classmethod
    def _hour_bounds(cls, v: int) -> int:
        if not 0 <= v <= 23:
            raise ValueError("send_hour must be 0-23")
        return v

    @field_validator("recipients")
    @classmethod
    def _clean_recipients(cls, v: list[str]) -> list[str]:
        out = [e.strip() for e in v if e and e.strip()]
        for e in out:
            if "@" not in e:
                raise ValueError(f"invalid email: {e}")
        return out

    @field_validator("file_format")
    @classmethod
    def _format_choice(cls, v: str) -> str:
        if v not in ("csv", "xlsx"):
            raise ValueError("file_format must be 'csv' or 'xlsx'")
        return v


class AccountantExportState(BaseModel):
    """Worker-owned bookkeeping for the accountant export cron. The settings UI
    never writes this key, so an admin save of AccountantExportSettings can't
    reset the idempotency marker."""

    last_sent_ym: str | None = None    # "YYYY-MM" of the reporting month last sent


class ProjectsSettings(BaseModel):
    """Defaults for time tracking. `annual_hours` is the divisor that turns a
    monthly gross salary into a cost per hour, so it drives every project margin;
    1760 is 220 working days x 8 h."""

    annual_hours: int = 1760
    default_billable: bool = True      # new time entries start billable

    @field_validator("annual_hours")
    @classmethod
    def _sane_hours(cls, v: int) -> int:
        if not 1 <= v <= 4000:
            raise ValueError("annual_hours must be between 1 and 4000")
        return v


SETTINGS_REGISTRY: dict[str, type[BaseModel]] = {
    "company": CompanySettings,
    "ai": AISettings,
    "reconciliation": ReconciliationSettings,
    "invoicing": InvoicingSettings,
    "payroll": PayrollSettings,
    "projects": ProjectsSettings,
    "contracts": ContractSettings,
    "accountant_export": AccountantExportSettings,
    "accountant_export_state": AccountantExportState,
}

# Cache is per (organization, key) — the active org comes from the tenant
# ContextVar, so callers keep the simple get_setting(db, key) signature.
_cache: dict[tuple[Any, str], BaseModel] = {}


def invalidate_local(key: str | None = None) -> None:
    if key is None:
        _cache.clear()
    else:
        # Drop the key for every organization; cheap and always correct.
        for cached in [k for k in _cache if k[1] == key]:
            _cache.pop(cached, None)


async def get_setting(db: AsyncSession, key: str) -> BaseModel:
    """Return the typed settings object for `key` in the active organization."""
    org = require_current_org()
    if (org, key) in _cache:
        return _cache[(org, key)]
    model = SETTINGS_REGISTRY[key]
    row = await db.get(Setting, (org, key))
    value = model.model_validate(row.value) if row else model()
    _cache[(org, key)] = value
    return value


async def put_setting(
    db: AsyncSession, redis: Redis | None, key: str, raw_value: dict[str, Any]
) -> BaseModel:
    """Validate and persist a settings object, then broadcast invalidation."""
    org = require_current_org()
    model = SETTINGS_REGISTRY[key]
    value = model.model_validate(raw_value)  # raises 422 upstream on bad input
    row = await db.get(Setting, (org, key))
    if row is None:
        row = Setting(key=key, value=json.loads(value.model_dump_json()))
        db.add(row)
    else:
        row.value = json.loads(value.model_dump_json())
    invalidate_local(key)
    if redis is not None:
        # Best-effort broadcast: a down Redis must not block config changes
        # (workers will pick the new value up on their next cache expiry).
        try:
            await redis.publish(INVALIDATION_CHANNEL, key)
        except Exception:
            pass
    return value


async def run_invalidation_listener() -> None:
    """Long-running task for workers/API: drop local cache when notified."""
    redis = Redis.from_url(get_infra().redis_url)
    pubsub = redis.pubsub()
    await pubsub.subscribe(INVALIDATION_CHANNEL)
    async for message in pubsub.listen():
        if message["type"] == "message":
            invalidate_local(message["data"].decode())
