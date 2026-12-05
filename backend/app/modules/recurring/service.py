"""Recurring invoice domain logic: schedule arithmetic and materialization.

A template stores invoice defaults plus JSON template_lines; materializing a
period builds a real Invoice (draft, or issued + posted to the journal, and
optionally emailed) and records a RecurringRun for that period. One run per
(template, run_date) is enforced by a unique constraint, so re-processing a
period is always a skip — that makes the cron idempotent and downtime-safe.

Callers own the commit (flush-only, like the invoicing/accounting services).
"""

import calendar
import uuid
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit
from app.core.errors import NotFoundError
from app.db.base import utcnow
from app.db.models.catalog import SeriesDocType
from app.db.models.contacts import Contact
from app.db.models.invoicing import (
    Invoice,
    InvoiceEmail,
    InvoiceEmailStatus,
    InvoiceKind,
    InvoiceLine,
    InvoiceStatus,
)
from app.db.models.recurring import (
    RecurringFrequency,
    RecurringInvoice,
    RecurringRun,
    RecurringRunStatus,
)
from app.modules.invoicing import service as invoicing

# Month steps per frequency unit (weekly is handled with timedelta instead)
_MONTHS_PER_STEP = {
    RecurringFrequency.monthly: 1,
    RecurringFrequency.quarterly: 3,
    RecurringFrequency.yearly: 12,
}


def add_months(day: date, months: int) -> date:
    """Calendar month arithmetic clamping the day-of-month to the target
    month's length (e.g. Jan 31 + 1 month -> Feb 28, or Feb 29 on leap years)."""
    index = day.year * 12 + (day.month - 1) + months
    year, month_zero_based = divmod(index, 12)
    month = month_zero_based + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last_day))


def advance_date(day: date, frequency: RecurringFrequency, interval: int) -> date:
    """Next due date after `day` for the given frequency and interval."""
    if frequency == RecurringFrequency.weekly:
        return day + timedelta(weeks=interval)
    return add_months(day, _MONTHS_PER_STEP[frequency] * interval)


def _template_line(raw: dict, position: int) -> InvoiceLine:
    """Build an invoice line from a stored JSON template line."""
    return InvoiceLine(
        position=position,
        description=raw["description"],
        qty=Decimal(str(raw.get("qty") or "1")),
        unit_price=Decimal(str(raw.get("unit_price") or "0")),
        discount_pct=Decimal(str(raw.get("discount_pct") or "0")),
        tax_id=uuid.UUID(str(raw["tax_id"])) if raw.get("tax_id") else None,
    )


async def _try_send(db: AsyncSession, invoice: Invoice, contact: Contact) -> str | None:
    """Email the issued invoice, mirroring the manual send endpoint (immutable
    PDF persisted once, InvoiceEmail record either way). Returns an error
    string instead of raising: a failed email must never fail the run."""
    from app.core.storage import store_bytes
    from app.db.models.documents import Document
    from app.modules.invoicing.emailer import delivery_error_message, send_invoice_email
    from app.modules.invoicing.pdf import render_invoice_pdf

    record = InvoiceEmail(invoice_id=invoice.id, to_addr=contact.email, subject="")
    try:
        pdf_bytes, template_version = await render_invoice_pdf(db, invoice, contact)
        sha, path = store_bytes(pdf_bytes, suffix=".pdf")
        doc = Document(
            sha256=sha, storage_path=path, mime="application/pdf",
            size=len(pdf_bytes), original_filename=f"{invoice.full_number}.pdf",
        )
        db.add(doc)
        await db.flush()
        invoice.pdf_document_id = doc.id
        invoice.pdf_template_version = template_version

        account, template, subject = await send_invoice_email(
            db, invoice, contact, pdf_bytes, contact.email
        )
        record.smtp_account_id = account.id
        record.template_id = template.id if template else None
        record.subject = subject
        record.status = InvoiceEmailStatus.sent
        record.sent_at = utcnow()
        if invoice.status == InvoiceStatus.issued:
            invoice.status = InvoiceStatus.sent
            invoice.sent_at = utcnow()
        db.add(record)
        return None
    except Exception as exc:
        record.status = InvoiceEmailStatus.failed
        record.error = delivery_error_message(exc)
        db.add(record)
        return f"No se ha podido enviar el correo: {record.error}"


async def _existing_run(
    db: AsyncSession, template_id: uuid.UUID, run_date: date
) -> RecurringRun | None:
    stmt = select(RecurringRun).where(
        RecurringRun.recurring_invoice_id == template_id,
        RecurringRun.run_date == run_date,
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def materialize(
    db: AsyncSession, template: RecurringInvoice, run_date: date
) -> RecurringRun:
    """Create the invoice for one period and record its run (flush, no commit).

    Draft only when auto_issue is off; otherwise issued + posted to the
    journal (mirroring the manual issue endpoint) and optionally emailed."""
    contact = await db.get(Contact, template.contact_id)
    if contact is None:
        raise NotFoundError("Contact not found")

    # Templates predating the series selector (and any future client that omits
    # it) carry series_id=NULL, which would fail issue_invoice. Fall back to the
    # organization's default invoice series so the cron never loses a period.
    series_id = template.series_id or await invoicing.default_series_id(
        db, SeriesDocType.invoice
    )

    invoice = Invoice(
        kind=InvoiceKind.invoice,
        # Explicit draft status: column defaults only apply at flush time,
        # but issue_invoice() checks the status before the first flush.
        status=InvoiceStatus.draft,
        contact_id=template.contact_id,
        series_id=series_id,
        currency=template.currency,
        payment_method=template.payment_method,
        tags=list(template.tags) if template.tags else None,
        notes=template.notes,
        created_by=template.created_by,
        lines=[],
    )
    for position, raw in enumerate(template.template_lines or []):
        line = _template_line(raw, position)
        await invoicing.compute_line(db, line)
        invoice.lines.append(line)
    invoicing.compute_totals(invoice)
    db.add(invoice)

    status = RecurringRunStatus.created
    error: str | None = None
    if template.auto_issue:
        await invoicing.issue_invoice(db, invoice, run_date)
        if invoice.due_date is None:
            invoice.due_date = run_date + timedelta(days=contact.payment_terms_days)
        # Lazy import to avoid module cycles (mirrors the issue endpoint)
        from app.modules.accounting import service as accounting

        await accounting.post_invoice(db, invoice)
        status = RecurringRunStatus.issued
    await db.flush()

    if template.auto_issue and template.auto_send and contact.email:
        error = await _try_send(db, invoice, contact)
        if error is None:
            status = RecurringRunStatus.sent

    run = RecurringRun(
        recurring_invoice_id=template.id,
        run_date=run_date,
        invoice_id=invoice.id,
        status=status,
        amount_total=invoice.total,
        error=error,
    )
    db.add(run)
    await db.flush()
    return run


async def run_once(
    db: AsyncSession, template: RecurringInvoice, actor_id: uuid.UUID | None = None
) -> tuple[RecurringRun, bool]:
    """Materialize the template's next scheduled period idempotently and
    advance the schedule. Returns (run, created): when a run already exists
    for the period it is returned as-is (created=False) and only the schedule
    moves forward, so re-runs never duplicate invoices."""
    run_date = template.next_run_date
    existing = await _existing_run(db, template.id, run_date)
    if existing is None:
        run = await materialize(db, template, run_date)
        template.last_run_at = utcnow()
        created = True
        await audit(
            db, user_id=actor_id, entity="recurring_invoice", entity_id=template.id,
            action="materialize",
            after={
                "run_date": run_date.isoformat(),
                "status": run.status.value,
                "invoice_id": str(run.invoice_id),
            },
        )
    else:
        run, created = existing, False
    template.next_run_date = advance_date(run_date, template.frequency, template.interval)
    await db.flush()
    return run, created
