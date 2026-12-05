"""Quotes (presupuestos): Invoice rows with kind=quote that reuse the whole
invoicing machinery — lines, totals, sequential numbering, PDF — but never
post to accounting. Lifecycle: draft → issued → sent → accepted/rejected →
invoiced (converted into a real draft invoice that keeps source_quote_id)."""

import uuid
from datetime import date
from decimal import Decimal
from email.message import EmailMessage as MimeMessage

import aiosmtplib
from fastapi import APIRouter, Depends, Query, Response
from jinja2 import BaseLoader, Environment
from pydantic import BaseModel, EmailStr
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.audit import audit
from app.core.crypto import decrypt_secret
from app.core.deps import get_current_user, require_business_org, require_role
from app.core.errors import InvalidStateError, NotFoundError
from app.core.periods import period_conditions
from app.core.settings_service import CompanySettings, get_setting
from app.core.storage import read_bytes
from app.db.base import utcnow
from app.db.models.catalog import NumberSeries, SeriesDocType
from app.db.models.contacts import Contact
from app.db.models.documents import Document
from app.db.models.invoicing import (
    Invoice,
    InvoiceEmail,
    InvoiceEmailStatus,
    InvoiceKind,
    InvoiceStatus,
)
from app.db.models.settings import EmailTemplate, EmailTemplateKind, SmtpAccount
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.modules.invoicing import service
from app.modules.invoicing.emailer import (
    delivery_error_message,
    get_default_smtp,
    get_email_template,
)
from app.modules.invoicing.pdf import render_invoice_pdf
from app.modules.invoicing.router import (
    InvoiceOut,
    LineIn,
    _apply_lines,
    _load,
    _money_sum,
    pdf_inline_headers,
)

router = APIRouter(prefix="/quotes", tags=["quotes"],
                   dependencies=[Depends(require_business_org)])

accountant = require_role(UserRole.accountant)

_env = Environment(loader=BaseLoader(), autoescape=True)

# Spanish fallbacks when no quote_send template is configured in the panel
# (get_email_template falls back to the *invoice* wording, so we override).
QUOTE_DEFAULT_SUBJECT = "Presupuesto {{ invoice.full_number }} — {{ company.legal_name }}"
QUOTE_DEFAULT_BODY = (
    "<p>Hola {{ contact.legal_name }},</p>"
    "<p>Adjuntamos el presupuesto <strong>{{ invoice.full_number }}</strong> "
    "por importe de <strong>{{ invoice.total }} {{ invoice.currency }}</strong>"
    "{% if invoice.due_date %} con validez hasta {{ invoice.due_date }}{% endif %}.</p>"
    "<p>Gracias,<br>{{ company.legal_name }}</p>"
)

# States a quote can be decided (accepted/rejected) or converted from
_OPEN_STATES = (InvoiceStatus.issued, InvoiceStatus.sent)
_CONVERTIBLE_STATES = (InvoiceStatus.issued, InvoiceStatus.sent, InvoiceStatus.accepted)


class QuoteLineIn(LineIn):
    service_id: uuid.UUID | None = None


class QuoteIn(BaseModel):
    contact_id: uuid.UUID
    series_id: uuid.UUID | None = None
    due_date: date | None = None  # validity date of the quote
    currency: str = "EUR"
    tags: list[str] | None = None
    payment_method: str | None = None
    notes: str | None = None
    lines: list[QuoteLineIn] = []


class QuoteListItemOut(InvoiceOut):
    contact_name: str | None


class QuoteListOut(BaseModel):
    items: list[QuoteListItemOut]
    total: int
    sum_subtotal: Decimal
    sum_tax: Decimal
    sum_total: Decimal


class ConvertedInvoiceOut(InvoiceOut):
    source_quote_id: uuid.UUID | None


async def _load_quote(db: AsyncSession, quote_id: uuid.UUID) -> Invoice:
    try:
        quote = await _load(db, quote_id)
    except NotFoundError:
        raise NotFoundError("Quote not found") from None
    if quote.kind != InvoiceKind.quote:
        raise NotFoundError("Quote not found")
    return quote


async def _default_quote_series_id(db: AsyncSession) -> uuid.UUID | None:
    stmt = (
        select(NumberSeries.id)
        .where(NumberSeries.doc_type == SeriesDocType.quote)
        .order_by(NumberSeries.is_default.desc(), NumberSeries.created_at)
    )
    return (await db.execute(stmt)).scalars().first()


async def _ensure_quote_series(db: AsyncSession, series_id: uuid.UUID | None) -> None:
    """Reject a non-quote series so issuing a quote can't consume the invoice
    numbering sequence. Tenant-scoped, so a cross-org id resolves to None -> 404."""
    if series_id is None:
        return
    doc_type = (await db.execute(
        select(NumberSeries.doc_type).where(NumberSeries.id == series_id)
    )).scalar_one_or_none()
    if doc_type is None:
        raise NotFoundError("Number series not found")
    if doc_type != SeriesDocType.quote:
        raise InvalidStateError("series_id must be a quote series")


async def _ensure_stored_pdf(db: AsyncSession, quote: Invoice, contact: Contact) -> bytes:
    """Return the immutable PDF of a non-draft quote, rendering and persisting
    it as a Document on first access (same pattern as issued invoices)."""
    if quote.pdf_document_id is not None:
        doc = await db.get(Document, quote.pdf_document_id)
        return read_bytes(doc.storage_path)
    pdf_bytes, template_version = await render_invoice_pdf(db, quote, contact)
    from app.modules.invoicing.pdf import persist_pdf_document

    doc = await persist_pdf_document(db, pdf_bytes, f"{quote.full_number}.pdf")
    quote.pdf_document_id = doc.id
    quote.pdf_template_version = template_version
    return pdf_bytes


async def _send_quote_email(
    db: AsyncSession,
    quote: Invoice,
    contact: Contact,
    pdf_bytes: bytes,
    to_addr: str,
    cc_addr: str | None = None,
) -> tuple[SmtpAccount, EmailTemplate | None, str]:
    """Quote flavour of emailer.send_invoice_email: same SMTP account and
    template machinery, but with the quote_send template kind and Spanish
    quote defaults. Returns (smtp_account, template, subject)."""
    company: CompanySettings = await get_setting(db, "company")
    account = await get_default_smtp(db)
    template, subject_src, body_src = await get_email_template(
        db, EmailTemplateKind.quote_send, contact.language
    )
    if template is None:  # the shared fallback carries invoice wording
        subject_src, body_src = QUOTE_DEFAULT_SUBJECT, QUOTE_DEFAULT_BODY
    ctx = {"invoice": quote, "contact": contact, "company": company}
    subject = _env.from_string(subject_src).render(**ctx)
    body_html = _env.from_string(body_src).render(**ctx)

    message = MimeMessage()
    message["From"] = account.from_addr
    message["To"] = to_addr
    if cc_addr:
        message["Cc"] = cc_addr
    if account.reply_to:
        message["Reply-To"] = account.reply_to
    message["Subject"] = subject
    message.set_content("Este mensaje contiene un presupuesto en PDF adjunto.")
    message.add_alternative(body_html, subtype="html")
    message.add_attachment(
        pdf_bytes, maintype="application", subtype="pdf",
        filename=f"{quote.full_number}.pdf",
    )

    await aiosmtplib.send(
        message,
        hostname=account.host,
        port=account.port,
        start_tls=account.use_tls,
        username=account.username,
        password=decrypt_secret(account.password_encrypted),
        timeout=30,
    )
    return account, template, subject


@router.get("", response_model=QuoteListOut)
async def list_quotes(
    q: str | None = None,
    status: InvoiceStatus | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Filtered quote listing. Totals and sums cover the whole filtered set,
    not just the returned page. Always restricted to kind=quote."""
    stmt = (
        select(Invoice, Contact.legal_name)
        .join(Contact, Contact.id == Invoice.contact_id)
        .options(selectinload(Invoice.lines))
        .where(Invoice.kind == InvoiceKind.quote)
        .order_by(Invoice.created_at.desc())
    )
    if status is not None:
        stmt = stmt.where(Invoice.status == status)
    if q:
        pattern = f"%{q}%"
        stmt = stmt.where(
            or_(Invoice.full_number.ilike(pattern), Contact.legal_name.ilike(pattern))
        )
    # Date range applies to the issue date, or to the creation day for drafts
    # that have none yet, so a new draft shows up in the period it was made.
    stmt = stmt.where(*period_conditions(Invoice, date_from, date_to))

    rows = (await db.execute(stmt)).all()
    items = [
        QuoteListItemOut(**InvoiceOut.model_validate(quote).model_dump(), contact_name=name)
        for quote, name in rows[offset:offset + limit]
    ]
    return QuoteListOut(
        items=items,
        total=len(rows),
        sum_subtotal=_money_sum(quote.subtotal for quote, _n in rows),
        sum_tax=_money_sum(quote.tax_total for quote, _n in rows),
        sum_total=_money_sum(quote.total for quote, _n in rows),
    )


@router.get("/{quote_id}", response_model=InvoiceOut)
async def get_quote(
    quote_id: uuid.UUID, _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    return await _load_quote(db, quote_id)


@router.post("", response_model=InvoiceOut, status_code=201)
async def create_quote(
    body: QuoteIn, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    contact = await db.get(Contact, body.contact_id)
    if contact is None:
        raise NotFoundError("Contact not found")
    await _ensure_quote_series(db, body.series_id)
    quote = Invoice(
        kind=InvoiceKind.quote, contact_id=body.contact_id,
        series_id=body.series_id or await _default_quote_series_id(db),
        due_date=body.due_date, currency=body.currency, notes=body.notes,
        tags=body.tags, payment_method=body.payment_method,
        created_by=user.id, lines=[],
    )
    await _apply_lines(db, quote, body.lines)
    db.add(quote)
    await db.flush()
    await audit(db, user_id=user.id, entity="quote", entity_id=quote.id, action="create")
    await db.commit()
    return await _load(db, quote.id)


@router.put("/{quote_id}", response_model=InvoiceOut)
async def update_quote(
    quote_id: uuid.UUID, body: QuoteIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    quote = await _load_quote(db, quote_id)
    service.assert_editable(quote)
    await _ensure_quote_series(db, body.series_id)
    quote.contact_id = body.contact_id
    quote.series_id = body.series_id or await _default_quote_series_id(db)
    quote.due_date = body.due_date
    quote.currency = body.currency
    quote.tags = body.tags
    quote.payment_method = body.payment_method
    quote.notes = body.notes
    await _apply_lines(db, quote, body.lines)
    await audit(db, user_id=user.id, entity="quote", entity_id=quote.id, action="update")
    await db.commit()
    return await _load(db, quote.id)


@router.post("/{quote_id}/issue", response_model=InvoiceOut)
async def issue_quote(
    quote_id: uuid.UUID,
    issue_date: date | None = None,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Number the quote from its (quote) series. Unlike invoices, issuing a
    quote never posts to accounting — the ledger only sees real invoices."""
    quote = await _load_quote(db, quote_id)
    await service.issue_invoice(db, quote, issue_date or date.today())
    await audit(db, user_id=user.id, entity="quote", entity_id=quote.id, action="issue",
                after={"full_number": quote.full_number, "total": str(quote.total)})
    await db.commit()
    return await _load(db, quote.id)


@router.get("/{quote_id}/pdf")
async def get_quote_pdf(
    quote_id: uuid.UUID, _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Return the quote PDF (the template prints PRESUPUESTO for kind=quote).
    Issued quotes get a stored immutable PDF on first render; drafts render
    a preview on the fly."""
    quote = await _load_quote(db, quote_id)
    contact = await db.get(Contact, quote.contact_id)
    headers = pdf_inline_headers(quote.full_number, "presupuesto-borrador")
    if quote.status == InvoiceStatus.draft:
        pdf_bytes, _version = await render_invoice_pdf(db, quote, contact)
        return Response(pdf_bytes, media_type="application/pdf", headers=headers)
    pdf_bytes = await _ensure_stored_pdf(db, quote, contact)
    await db.commit()
    return Response(pdf_bytes, media_type="application/pdf", headers=headers)


class SendRequest(BaseModel):
    to_addr: EmailStr | None = None  # defaults to contact email
    cc_addr: EmailStr | None = None


@router.post("/{quote_id}/send", response_model=InvoiceOut)
async def send_quote(
    quote_id: uuid.UUID, body: SendRequest,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    quote = await _load_quote(db, quote_id)
    if quote.status == InvoiceStatus.draft:
        raise InvalidStateError("Emite el presupuesto antes de enviarlo.")
    contact = await db.get(Contact, quote.contact_id)
    to_addr = body.to_addr or contact.email
    if not to_addr:
        raise InvalidStateError(
            "El contacto no tiene email. Añádelo en su ficha o indica un destinatario."
        )

    pdf_bytes = await _ensure_stored_pdf(db, quote, contact)
    record = InvoiceEmail(invoice_id=quote.id, to_addr=to_addr, cc_addr=body.cc_addr, subject="")
    try:
        account, template, subject = await _send_quote_email(
            db, quote, contact, pdf_bytes, to_addr, body.cc_addr
        )
        record.smtp_account_id = account.id
        record.template_id = template.id if template else None
        record.subject = subject
        record.status = InvoiceEmailStatus.sent
        record.sent_at = utcnow()
        if quote.status == InvoiceStatus.issued:
            quote.status = InvoiceStatus.sent
            quote.sent_at = utcnow()
    except Exception as exc:
        record.status = InvoiceEmailStatus.failed
        record.error = delivery_error_message(exc)
    db.add(record)
    await audit(db, user_id=user.id, entity="quote", entity_id=quote.id, action="send",
                after={"to": to_addr, "status": record.status.value})
    await db.commit()
    if record.status == InvoiceEmailStatus.failed:
        raise InvalidStateError(record.error)
    return await _load(db, quote.id)


@router.post("/{quote_id}/accept", response_model=InvoiceOut)
async def accept_quote(
    quote_id: uuid.UUID, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    quote = await _load_quote(db, quote_id)
    if quote.status not in _OPEN_STATES:
        raise InvalidStateError("Only issued or sent quotes can be accepted")
    quote.status = InvoiceStatus.accepted
    await audit(db, user_id=user.id, entity="quote", entity_id=quote.id, action="accept")
    await db.commit()
    return await _load(db, quote.id)


@router.post("/{quote_id}/reject", response_model=InvoiceOut)
async def reject_quote(
    quote_id: uuid.UUID, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    quote = await _load_quote(db, quote_id)
    if quote.status not in _OPEN_STATES:
        raise InvalidStateError("Only issued or sent quotes can be rejected")
    quote.status = InvoiceStatus.rejected
    await audit(db, user_id=user.id, entity="quote", entity_id=quote.id, action="reject")
    await db.commit()
    return await _load(db, quote.id)


@router.post("/{quote_id}/convert", response_model=ConvertedInvoiceOut)
async def convert_quote(
    quote_id: uuid.UUID, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    """Turn the quote into a fresh draft invoice. Lines are rebuilt through
    the normal invoicing pipeline (fresh tax snapshots) rather than copied,
    so a tax-rate change between quote and invoice is picked up. The quote
    keeps the link via source_quote_id and ends its lifecycle as invoiced."""
    quote = await _load_quote(db, quote_id)
    if quote.status == InvoiceStatus.invoiced:
        raise InvalidStateError("Quote has already been converted into an invoice")
    if quote.status not in _CONVERTIBLE_STATES:
        raise InvalidStateError("Only issued, sent or accepted quotes can be converted")

    invoice = Invoice(
        kind=InvoiceKind.invoice, contact_id=quote.contact_id,
        currency=quote.currency, tags=list(quote.tags) if quote.tags else None,
        payment_method=quote.payment_method, notes=quote.notes,
        source_quote_id=quote.id, created_by=user.id, lines=[],
    )
    line_inputs = [
        QuoteLineIn(
            description=line.description, qty=line.qty, unit_price=line.unit_price,
            discount_pct=line.discount_pct, tax_id=line.tax_id, service_id=line.service_id,
        )
        for line in quote.lines
    ]
    await _apply_lines(db, invoice, line_inputs)
    db.add(invoice)
    quote.status = InvoiceStatus.invoiced
    await db.flush()
    await audit(db, user_id=user.id, entity="quote", entity_id=quote.id, action="convert",
                after={"invoice_id": str(invoice.id)})
    await audit(db, user_id=user.id, entity="invoice", entity_id=invoice.id, action="create",
                after={"source_quote_id": str(quote.id)})
    await db.commit()
    return await _load(db, invoice.id)
