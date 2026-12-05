import secrets
import unicodedata
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.audit import audit
from app.core.deps import get_current_user, require_business_org, require_role
from app.core.errors import InvalidStateError, NotFoundError
from app.core.periods import period_conditions
from app.core.storage import store_bytes
from app.db.base import utcnow
from app.db.models.contacts import Contact
from app.db.models.documents import Document
from app.db.models.invoicing import (
    Invoice,
    InvoiceEmail,
    InvoiceEmailStatus,
    InvoiceKind,
    InvoiceLine,
    InvoiceStatus,
)
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.modules.invoicing import service
from app.modules.invoicing.emailer import delivery_error_message, send_invoice_email
from app.modules.invoicing.pdf import render_invoice_pdf

router = APIRouter(prefix="/invoices", tags=["invoicing"],
                   dependencies=[Depends(require_business_org)])

accountant = require_role(UserRole.accountant)


class LineIn(BaseModel):
    # With a service_id, description/unit_price/tax_id may be omitted and are
    # then defaulted from the catalog entry (see service.compute_line).
    service_id: uuid.UUID | None = None
    description: str = ""
    qty: Decimal = Field(default=Decimal("1"), ge=0)
    unit_price: Decimal = Field(default=Decimal("0"), ge=0)
    discount_pct: Decimal = Field(default=Decimal("0"), ge=0, le=100)
    tax_id: uuid.UUID | None = None


class LineOut(LineIn):
    id: uuid.UUID
    position: int
    tax_rate_snapshot: Decimal
    line_subtotal: Decimal
    line_tax: Decimal
    line_total: Decimal
    model_config = {"from_attributes": True}


class InvoiceIn(BaseModel):
    kind: InvoiceKind = InvoiceKind.invoice
    contact_id: uuid.UUID
    series_id: uuid.UUID | None = None
    rectifies_invoice_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None   # attribute this document to a project
    due_date: date | None = None
    currency: str = "EUR"
    tags: list[str] | None = None
    payment_method: str | None = None
    notes: str | None = None
    lines: list[LineIn] = []


class InvoiceOut(BaseModel):
    id: uuid.UUID
    kind: InvoiceKind
    contact_id: uuid.UUID
    series_id: uuid.UUID | None
    rectifies_invoice_id: uuid.UUID | None
    project_id: uuid.UUID | None
    full_number: str | None
    issue_date: date | None
    due_date: date | None
    currency: str
    subtotal: Decimal
    tax_total: Decimal
    total: Decimal
    status: InvoiceStatus
    tags: list[str] | None
    payment_method: str | None
    notes: str | None
    lines: list[LineOut]
    model_config = {"from_attributes": True}


class InvoiceListItemOut(InvoiceOut):
    contact_name: str | None
    effective_status: InvoiceStatus


class InvoiceListOut(BaseModel):
    items: list[InvoiceListItemOut]
    total: int
    sum_subtotal: Decimal
    sum_tax: Decimal
    sum_total: Decimal


TWO_PLACES = Decimal("0.01")


def _money_sum(values) -> Decimal:
    return sum((Decimal(str(v)) for v in values), Decimal("0")).quantize(TWO_PLACES)


def _effective_status(invoice: Invoice) -> InvoiceStatus:
    """Derived status: open documents past their due date read as overdue."""
    if (
        invoice.status in (InvoiceStatus.issued, InvoiceStatus.sent, InvoiceStatus.partially_paid)
        and invoice.due_date is not None
        and invoice.due_date < date.today()
    ):
        return InvoiceStatus.overdue
    return invoice.status


async def _load(db: AsyncSession, invoice_id: uuid.UUID) -> Invoice:
    stmt = select(Invoice).options(selectinload(Invoice.lines)).where(Invoice.id == invoice_id)
    invoice = (await db.execute(stmt)).scalar_one_or_none()
    if invoice is None:
        raise NotFoundError("Invoice not found")
    return invoice


async def _apply_lines(db: AsyncSession, invoice: Invoice, lines: list[LineIn]) -> None:
    invoice.lines.clear()
    for position, line_in in enumerate(lines):
        line = InvoiceLine(position=position, **line_in.model_dump())
        await service.compute_line(db, line)
        invoice.lines.append(line)
    service.compute_totals(invoice)


class InvoiceImportIn(BaseModel):
    """Historical migration entry (Holded etc.): the original number, dates
    and paid state are preserved verbatim; totals come as document-level
    figures and land as a single line with an explicit tax snapshot."""

    full_number: str
    contact_id: uuid.UUID
    issue_date: date
    due_date: date | None = None
    description: str = ""
    currency: str = "EUR"
    subtotal: Decimal
    tax_total: Decimal = Decimal("0")
    total: Decimal
    paid_amount: Decimal = Decimal("0")
    income_account_code: str | None = None
    tags: list[str] | None = None
    notes: str | None = None


@router.post("/import", response_model=InvoiceOut, status_code=201)
async def import_invoice(
    body: InvoiceImportIn,
    user: User = Depends(require_role(UserRole.admin)),
    db: AsyncSession = Depends(get_db),
):
    contact = await db.get(Contact, body.contact_id)
    if contact is None:
        raise NotFoundError("Contact not found")
    duplicate = (await db.execute(
        select(Invoice.id).where(Invoice.full_number == body.full_number)
    )).scalar_one_or_none()
    if duplicate is not None:
        raise InvalidStateError(f"Invoice {body.full_number} already imported")

    if body.paid_amount >= body.total:
        status_ = InvoiceStatus.paid
    elif body.paid_amount > 0:
        status_ = InvoiceStatus.partially_paid
    else:
        status_ = InvoiceStatus.issued

    rate = (
        (body.tax_total / body.subtotal * 100).quantize(Decimal("0.01"))
        if body.subtotal else Decimal("0")
    )
    invoice = Invoice(
        kind=InvoiceKind.invoice, contact_id=body.contact_id, series_id=None,
        full_number=body.full_number, issue_date=body.issue_date,
        due_date=body.due_date, currency=body.currency,
        subtotal=body.subtotal, tax_total=body.tax_total, total=body.total,
        status=status_, tags=body.tags, notes=body.notes, created_by=user.id,
        issued_at=utcnow(),
        lines=[InvoiceLine(
            position=0, description=body.description or body.full_number,
            qty=Decimal("1"), unit_price=body.subtotal,
            tax_rate_snapshot=rate, line_subtotal=body.subtotal,
            line_tax=body.tax_total, line_total=body.total,
        )],
    )
    db.add(invoice)
    await db.flush()
    from app.modules.accounting import service as accounting

    await accounting.post_invoice(db, invoice, income_account=body.income_account_code)
    await audit(db, user_id=user.id, entity="invoice", entity_id=invoice.id,
                action="import", after={"full_number": invoice.full_number})
    await db.commit()
    return await _load(db, invoice.id)


@router.get("", response_model=InvoiceListOut)
async def list_invoices(
    q: str | None = None,
    status: InvoiceStatus | None = None,
    kind: InvoiceKind | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    tag: str | None = None,
    contact_id: uuid.UUID | None = None,
    project_id: uuid.UUID | None = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Filtered invoice listing. Totals and sums cover the whole filtered set,
    not just the returned page. Quotes never show up here unless explicitly
    requested via kind=quote (they live in their own module)."""
    stmt = (
        select(Invoice, Contact.legal_name)
        .join(Contact, Contact.id == Invoice.contact_id)
        .options(selectinload(Invoice.lines))
        .order_by(Invoice.created_at.desc())
    )
    if kind is not None:
        stmt = stmt.where(Invoice.kind == kind)
    else:
        stmt = stmt.where(Invoice.kind != InvoiceKind.quote)
    if status is not None:
        stmt = stmt.where(Invoice.status == status)
    if contact_id is not None:
        stmt = stmt.where(Invoice.contact_id == contact_id)
    if project_id is not None:
        stmt = stmt.where(Invoice.project_id == project_id)
    if q:
        pattern = f"%{q}%"
        stmt = stmt.where(
            or_(Invoice.full_number.ilike(pattern), Contact.legal_name.ilike(pattern))
        )
    # Date range applies to the issue date, or to the creation day for drafts
    # that have none yet, so a new draft shows up in the period it was made.
    stmt = stmt.where(*period_conditions(Invoice, date_from, date_to))

    rows = (await db.execute(stmt)).all()
    if tag:
        rows = [(invoice, name) for invoice, name in rows if tag in (invoice.tags or [])]

    items = [
        InvoiceListItemOut(
            **InvoiceOut.model_validate(invoice).model_dump(),
            contact_name=name,
            effective_status=_effective_status(invoice),
        )
        for invoice, name in rows[offset:offset + limit]
    ]
    return InvoiceListOut(
        items=items,
        total=len(rows),
        sum_subtotal=_money_sum(invoice.subtotal for invoice, _n in rows),
        sum_tax=_money_sum(invoice.tax_total for invoice, _n in rows),
        sum_total=_money_sum(invoice.total for invoice, _n in rows),
    )


@router.get("/{invoice_id}", response_model=InvoiceOut)
async def get_invoice(
    invoice_id: uuid.UUID, _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    return await _load(db, invoice_id)


@router.post("", response_model=InvoiceOut, status_code=201)
async def create_invoice(
    body: InvoiceIn, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    contact = await db.get(Contact, body.contact_id)
    if contact is None:
        raise NotFoundError("Contact not found")
    invoice = Invoice(
        kind=body.kind, contact_id=body.contact_id, series_id=body.series_id,
        rectifies_invoice_id=body.rectifies_invoice_id, project_id=body.project_id,
        due_date=body.due_date, currency=body.currency, notes=body.notes,
        tags=body.tags, payment_method=body.payment_method,
        created_by=user.id, lines=[],
    )
    await _apply_lines(db, invoice, body.lines)
    db.add(invoice)
    await db.flush()
    await audit(db, user_id=user.id, entity="invoice", entity_id=invoice.id, action="create")
    await db.commit()
    return await _load(db, invoice.id)


@router.post("/{invoice_id}/duplicate", response_model=InvoiceOut, status_code=201)
async def duplicate_invoice(
    invoice_id: uuid.UUID, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    """Create a fresh draft copying the source header and lines. Numbering,
    dates, PDF and share state are reset — the copy is a numberless draft that
    mints its own sequential number only when the user later issues it."""
    source = await _load(db, invoice_id)
    invoice = Invoice(
        kind=source.kind, contact_id=source.contact_id, series_id=source.series_id,
        currency=source.currency, notes=source.notes,
        tags=list(source.tags) if source.tags else None,
        payment_method=source.payment_method,
        status=InvoiceStatus.draft, created_by=user.id, lines=[],
    )
    for position, src in enumerate(source.lines):
        line = InvoiceLine(
            position=position, description=src.description, qty=src.qty,
            unit_price=src.unit_price, discount_pct=src.discount_pct,
            tax_id=src.tax_id, service_id=src.service_id,
        )
        await service.compute_line(db, line)
        invoice.lines.append(line)
    service.compute_totals(invoice)
    db.add(invoice)
    await db.flush()
    await audit(db, user_id=user.id, entity="invoice", entity_id=invoice.id,
                action="duplicate", after={"source_invoice_id": str(source.id)})
    await db.commit()
    return await _load(db, invoice.id)


@router.put("/{invoice_id}", response_model=InvoiceOut)
async def update_invoice(
    invoice_id: uuid.UUID, body: InvoiceIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    invoice = await _load(db, invoice_id)
    service.assert_editable(invoice)
    # Tenant-scoped lookup: a contact id from another organization resolves
    # to None here, so cross-org references are rejected (mirrors create).
    contact = await db.get(Contact, body.contact_id)
    if contact is None:
        raise NotFoundError("Contact not found")
    invoice.contact_id = body.contact_id
    invoice.series_id = body.series_id
    invoice.project_id = body.project_id
    invoice.due_date = body.due_date
    invoice.currency = body.currency
    invoice.tags = body.tags
    invoice.payment_method = body.payment_method
    invoice.notes = body.notes
    await _apply_lines(db, invoice, body.lines)
    await audit(db, user_id=user.id, entity="invoice", entity_id=invoice.id, action="update")
    await db.commit()
    return await _load(db, invoice.id)


class PaymentMethodIn(BaseModel):
    payment_method: str | None = None


@router.patch("/{invoice_id}/payment-method", response_model=InvoiceOut)
async def update_payment_method(
    invoice_id: uuid.UUID, body: PaymentMethodIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    """Payment method stays editable after issue: unlike lines/totals/number it
    is not part of the document's legal content, only how it is collected. This
    deliberately skips assert_editable (which locks the full update endpoint)."""
    invoice = await _load(db, invoice_id)
    invoice.payment_method = body.payment_method
    await audit(db, user_id=user.id, entity="invoice", entity_id=invoice.id,
                action="update_payment_method", after={"payment_method": body.payment_method})
    await db.commit()
    return await _load(db, invoice.id)


@router.post("/{invoice_id}/issue", response_model=InvoiceOut)
async def issue(
    invoice_id: uuid.UUID,
    issue_date: date | None = None,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    invoice = await _load(db, invoice_id)
    effective = issue_date or date.today()
    await service.issue_invoice(db, invoice, effective)
    if invoice.due_date is None:
        contact = await db.get(Contact, invoice.contact_id)
        invoice.due_date = effective + timedelta(days=contact.payment_terms_days)
    # Lazy import to avoid module cycles. Quotes never post to accounting.
    if invoice.kind != InvoiceKind.quote:
        from app.modules.accounting import service as accounting

        await accounting.post_invoice(db, invoice)
    await audit(db, user_id=user.id, entity="invoice", entity_id=invoice.id, action="issue",
                after={"full_number": invoice.full_number, "total": str(invoice.total)})
    await db.commit()
    return await _load(db, invoice.id)


def pdf_inline_headers(number: str | None, fallback: str) -> dict[str, str]:
    """Content-Disposition for a document PDF: shown inline, but named after
    the document number so a saved or shared copy is not just called "pdf".
    Drafts have no number yet and use `fallback`. ASCII name plus the RFC 5987
    UTF-8 form; path separators and quotes never reach the header."""
    stem = "".join(
        "-" if c in '/\\' else c for c in (number or fallback) if c.isprintable() and c != '"'
    ).strip() or fallback
    filename = f"{stem}.pdf"
    ascii_name = unicodedata.normalize("NFKD", filename).encode("ascii", "ignore").decode()
    return {
        "Content-Disposition":
            f'inline; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(filename)}'
    }


@router.get("/{invoice_id}/pdf")
async def get_pdf(
    invoice_id: uuid.UUID, _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Return the invoice PDF. An invoice keeps a frozen copy only once it has
    been emailed to the customer (persisted at send time); until then it always
    renders on the fly so branding, company and bank changes are reflected."""
    invoice = await _load(db, invoice_id)
    contact = await db.get(Contact, invoice.contact_id)
    headers = pdf_inline_headers(invoice.full_number, "factura-borrador")

    if invoice.pdf_document_id is not None:
        # Immutable copy of what was sent to the customer.
        doc = await db.get(Document, invoice.pdf_document_id)
        from app.core.storage import read_bytes

        return Response(
            read_bytes(doc.storage_path), media_type="application/pdf", headers=headers
        )

    # Viewing never freezes the PDF; only /send does. This keeps issued invoices
    # dynamic while preserving the exact document that reached the customer.
    pdf_bytes, _ = await render_invoice_pdf(db, invoice, contact)
    return Response(pdf_bytes, media_type="application/pdf", headers=headers)


class SendRequest(BaseModel):
    to_addr: EmailStr | None = None    # defaults to contact email
    cc_addr: EmailStr | None = None


@router.post("/{invoice_id}/send", response_model=InvoiceOut)
async def send(
    invoice_id: uuid.UUID, body: SendRequest,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    invoice = await _load(db, invoice_id)
    if invoice.status == InvoiceStatus.draft:
        raise InvalidStateError("Emite la factura antes de enviarla.")
    contact = await db.get(Contact, invoice.contact_id)
    to_addr = body.to_addr or contact.email
    if not to_addr:
        raise InvalidStateError(
            "El contacto no tiene email. Añádelo en su ficha o indica un destinatario."
        )

    # Render the PDF to email. If already frozen (a previous successful send),
    # reuse the stored copy. A freshly rendered PDF is frozen onto the invoice
    # ONLY when the send succeeds — otherwise a failed send would permanently
    # pin a stale PDF while the invoice stays dynamic-by-contract.
    template_version = 0
    doc: Document | None = None
    if invoice.pdf_document_id is None:
        pdf_bytes, template_version = await render_invoice_pdf(db, invoice, contact)
        sha, path = store_bytes(pdf_bytes, suffix=".pdf")
        doc = Document(sha256=sha, storage_path=path, mime="application/pdf",
                       size=len(pdf_bytes), original_filename=f"{invoice.full_number}.pdf")
    else:
        from app.core.storage import read_bytes

        doc = await db.get(Document, invoice.pdf_document_id)
        pdf_bytes = read_bytes(doc.storage_path)

    # Mint the open-tracking token up front so it is embedded in the email body
    # and persisted with the record (a failed send simply never fires the pixel).
    record = InvoiceEmail(
        invoice_id=invoice.id, to_addr=to_addr, cc_addr=body.cc_addr, subject="",
        track_token=secrets.token_urlsafe(24),
    )
    try:
        account, template, subject = await send_invoice_email(
            db, invoice, contact, pdf_bytes, to_addr, body.cc_addr,
            track_token=record.track_token,
        )
        record.smtp_account_id = account.id
        record.template_id = template.id if template else None
        record.subject = subject
        record.status = InvoiceEmailStatus.sent
        record.sent_at = utcnow()
        if invoice.status == InvoiceStatus.issued:
            invoice.status = InvoiceStatus.sent
            invoice.sent_at = utcnow()
        # Freeze the emailed copy now that it actually went out.
        if invoice.pdf_document_id is None:
            db.add(doc)
            await db.flush()
            invoice.pdf_document_id = doc.id
            invoice.pdf_template_version = template_version
    except Exception as exc:
        record.status = InvoiceEmailStatus.failed
        record.error = delivery_error_message(exc)
    db.add(record)
    await audit(db, user_id=user.id, entity="invoice", entity_id=invoice.id, action="send",
                after={"to": to_addr, "status": record.status.value})
    await db.commit()
    if record.status == InvoiceEmailStatus.failed:
        raise InvalidStateError(record.error)
    return await _load(db, invoice.id)


@router.post("/{invoice_id}/void", response_model=InvoiceOut)
async def void(
    invoice_id: uuid.UUID, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    """Void is only allowed while nothing points at the invoice; the standard
    correction path is a credit note."""
    invoice = await _load(db, invoice_id)
    if invoice.status not in (InvoiceStatus.draft, InvoiceStatus.issued):
        raise InvalidStateError("Only draft or freshly issued invoices can be voided")
    was_issued = invoice.status == InvoiceStatus.issued
    invoice.status = InvoiceStatus.voided
    if was_issued:
        # Lazy import to avoid module cycles
        from app.db.models.accounting import JournalSource
        from app.modules.accounting import service as accounting

        await accounting.reverse_entries_for_source(db, JournalSource.invoice, invoice.id)
    # Hours and milestones billed here go back to the pool, so the work can be
    # invoiced again instead of silently disappearing from the project.
    from app.modules.projects.service import release_invoice_links

    await release_invoice_links(db, invoice.id)
    await audit(db, user_id=user.id, entity="invoice", entity_id=invoice.id, action="void")
    await db.commit()
    return await _load(db, invoice.id)


@router.delete("/{invoice_id}", status_code=204)
async def delete_invoice(
    invoice_id: uuid.UUID, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    """Hard-delete a draft. A draft has no number, no journal entry, no
    reconciliation and cannot have been emailed, so removing it leaves nothing
    dangling. Issued documents keep their number and audit trail for good —
    correct them with a void (draft/just-issued) or a credit note instead."""
    invoice = await _load(db, invoice_id)
    if invoice.status != InvoiceStatus.draft:
        raise InvalidStateError(
            "Solo se pueden borrar borradores. Anula la factura o emite un abono."
        )
    # A draft may have been materialized by a recurring schedule; clear the run's
    # pointer (nullable FK) so the delete doesn't violate it. The run row stays
    # as the idempotency record for that due date.
    from app.db.models.recurring import RecurringRun

    await db.execute(
        update(RecurringRun)
        .where(RecurringRun.invoice_id == invoice.id)
        .values(invoice_id=None)
    )
    # Same for project work billed on this draft: release it before the row goes
    # away, or the hours would stay marked as invoiced against a dead id.
    from app.modules.projects.service import release_invoice_links

    await release_invoice_links(db, invoice.id)
    await audit(db, user_id=user.id, entity="invoice", entity_id=invoice.id, action="delete",
                before={"kind": invoice.kind.value, "total": str(invoice.total)})
    await db.delete(invoice)
    await db.commit()
    return Response(status_code=204)


class InvoiceEmailOut(BaseModel):
    id: uuid.UUID
    to_addr: str
    cc_addr: str | None
    subject: str
    status: InvoiceEmailStatus
    sent_at: datetime | None
    error: str | None
    open_count: int
    opened_at: datetime | None
    last_opened_at: datetime | None
    model_config = {"from_attributes": True}


@router.get("/{invoice_id}/emails", response_model=list[InvoiceEmailOut])
async def list_invoice_emails(
    invoice_id: uuid.UUID,
    _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """Send history for one invoice: each attempt, its delivery status and how
    many times the tracking pixel has fired (opens). Tenant-scoped via the
    InvoiceEmail listener."""
    rows = (await db.execute(
        select(InvoiceEmail)
        .where(InvoiceEmail.invoice_id == invoice_id)
        .order_by(InvoiceEmail.created_at.desc())
    )).scalars().all()
    return rows
