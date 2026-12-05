"""Shareable public links for sales documents (invoices, credit notes, quotes).

An accountant mints a per-document token; anyone holding the resulting
{public_url}/share/{token} URL can read the document JSON or download its PDF
without authentication. Tokens are generated lazily, stay stable across
repeated share requests, and are revocable: revoking nulls the token, so a
later share mints a fresh one and old links stay dead.

Tenancy: the public endpoints run with no authenticated user, so no tenant
context is set for the request. The token lookup itself runs inside
untenanted() — the unguessable token is the access capability — and every
org-scoped read that follows (company settings, contact, PDF template, stored
document) is wrapped in tenant_context(invoice.organization_id) so nothing
can leak across organizations.
"""

import secrets
import uuid
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.audit import audit
from app.core.config import get_infra
from app.core.deps import require_business_org, require_role
from app.core.errors import InvalidStateError, NotFoundError
from app.core.settings_service import CompanySettings, get_setting
from app.core.storage import read_bytes
from app.db.base import utcnow
from app.db.models.contacts import Contact
from app.db.models.documents import Document
from app.db.models.invoicing import Invoice, InvoiceEmail, InvoiceKind, InvoiceStatus
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.db.tenancy import tenant_context, untenanted
from app.modules.invoicing.pdf import render_invoice_pdf
from app.modules.invoicing.router import _load, pdf_inline_headers

router = APIRouter(tags=["share"])

accountant = require_role(UserRole.accountant)

_TOKEN_BYTES = 24  # token_urlsafe(24) → 32 URL-safe characters


def _share_url(token: str) -> str:
    return f"{get_infra().public_url}/share/{token}"


class ShareOut(BaseModel):
    token: str
    url: str


class PublicCompanyOut(BaseModel):
    legal_name: str
    tax_id: str
    address: str


class PublicLineOut(BaseModel):
    description: str
    qty: Decimal
    unit_price: Decimal
    tax_rate_snapshot: Decimal
    line_total: Decimal
    model_config = {"from_attributes": True}


class PublicDocumentOut(BaseModel):
    kind: InvoiceKind
    full_number: str | None
    issue_date: date | None
    due_date: date | None
    status: InvoiceStatus
    currency: str
    subtotal: Decimal
    tax_total: Decimal
    total: Decimal
    company: PublicCompanyOut
    contact_name: str | None
    lines: list[PublicLineOut]
    payment_method: str | None
    notes: str | None


# ---- Share management (authenticated; works for invoices, credit notes and
# quotes — all of them are Invoice rows) ----


@router.post("/invoices/{invoice_id}/share", response_model=ShareOut,
             dependencies=[Depends(require_business_org)])
async def share_document(
    invoice_id: uuid.UUID,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Return the document's public share link, minting the token on first use.

    Repeated calls return the same token (links already sent out keep
    working); only drafts are refused — they have no number and may still
    change."""
    invoice = await _load(db, invoice_id)
    if invoice.status == InvoiceStatus.draft:
        raise InvalidStateError("Draft documents cannot be shared — issue them first")
    if invoice.share_token is None:
        invoice.share_token = secrets.token_urlsafe(_TOKEN_BYTES)
        await audit(db, user_id=user.id, entity="invoice", entity_id=invoice.id,
                    action="share", after={"full_number": invoice.full_number})
        await db.commit()
    return ShareOut(token=invoice.share_token, url=_share_url(invoice.share_token))


@router.delete("/invoices/{invoice_id}/share",
               dependencies=[Depends(require_business_org)])
async def revoke_share(
    invoice_id: uuid.UUID,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Revoke the public link. Idempotent; a later share mints a new token."""
    invoice = await _load(db, invoice_id)
    if invoice.share_token is not None:
        invoice.share_token = None
        await audit(db, user_id=user.id, entity="invoice", entity_id=invoice.id,
                    action="unshare", after={"full_number": invoice.full_number})
        await db.commit()
    return {"ok": True}


# ---- Public endpoints (no auth: consumed by /share/{token}) ----


async def _load_shared(db: AsyncSession, token: str) -> Invoice:
    """Resolve a share token to its non-draft document.

    The lookup bypasses tenant scoping (no user, hence no tenant ctx): the
    token itself is the capability. Unknown/revoked tokens 404; drafts 404 as
    well so a stale link never exposes an unissued document."""
    with untenanted():
        stmt = (
            select(Invoice)
            .options(selectinload(Invoice.lines))
            .where(Invoice.share_token == token)
        )
        invoice = (await db.execute(stmt)).scalar_one_or_none()
    if invoice is None or invoice.status == InvoiceStatus.draft:
        raise NotFoundError("Document not found")
    return invoice


@router.get("/public/documents/{token}", response_model=PublicDocumentOut)
async def public_document(token: str, db: AsyncSession = Depends(get_db)):
    invoice = await _load_shared(db, token)
    with tenant_context(invoice.organization_id):
        company: CompanySettings = await get_setting(db, "company")
        contact = await db.get(Contact, invoice.contact_id)
    return PublicDocumentOut(
        kind=invoice.kind,
        full_number=invoice.full_number,
        issue_date=invoice.issue_date,
        due_date=invoice.due_date,
        status=invoice.status,
        currency=invoice.currency,
        subtotal=invoice.subtotal,
        tax_total=invoice.tax_total,
        total=invoice.total,
        company=PublicCompanyOut(
            legal_name=company.legal_name, tax_id=company.tax_id, address=company.address,
        ),
        contact_name=contact.legal_name if contact else None,
        lines=[PublicLineOut.model_validate(line) for line in invoice.lines],
        payment_method=invoice.payment_method,
        notes=invoice.notes,
    )


@router.get("/public/documents/{token}/pdf")
async def public_document_pdf(token: str, db: AsyncSession = Depends(get_db)):
    """Same immutable PDF as the internal endpoint: the stored document is
    reused when present, rendered and persisted on first access otherwise.
    WeasyPrint missing locally surfaces as the usual 422."""
    invoice = await _load_shared(db, token)
    headers = pdf_inline_headers(invoice.full_number, "documento")
    with tenant_context(invoice.organization_id):
        if invoice.pdf_document_id is not None:
            doc = await db.get(Document, invoice.pdf_document_id)
            if doc is not None:
                return Response(
                    read_bytes(doc.storage_path), media_type="application/pdf", headers=headers
                )
            # Dangling reference: fall through and re-render instead of 500ing.

        contact = await db.get(Contact, invoice.contact_id)
        pdf_bytes, template_version = await render_invoice_pdf(db, invoice, contact)
        # Non-draft (drafts 404 above): persist as the immutable PDF, exactly
        # like the internal endpoints. The helper reuses an identical stored
        # PDF (flushing inside the tenant ctx keeps the org on new rows).
        from app.modules.invoicing.pdf import persist_pdf_document

        doc = await persist_pdf_document(db, pdf_bytes, f"{invoice.full_number}.pdf")
        invoice.pdf_document_id = doc.id
        invoice.pdf_template_version = template_version
    await db.commit()
    return Response(pdf_bytes, media_type="application/pdf", headers=headers)


# 1x1 transparent GIF (43 bytes) served for every email-open request.
_PIXEL_GIF = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\xff\xff\xff\x00\x00\x00!\xf9\x04\x01"
    b"\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
)


@router.get("/public/documents/{token}/pixel.gif")
async def tracking_pixel(token: str, db: AsyncSession = Depends(get_db)):
    """Email open-tracking pixel. Public (no auth → no tenant ctx): the opaque
    token is the capability. Resolve the InvoiceEmail untenanted, record the
    open under its own org context, and ALWAYS return the GIF — a mail client
    must never see a 404/500. Accuracy is best-effort (Apple MPP / Gmail proxy
    prefetch images), so counts are a "seen" signal, not a read receipt."""
    try:
        with untenanted():
            email = (await db.execute(
                select(InvoiceEmail).where(InvoiceEmail.track_token == token)
            )).scalar_one_or_none()
        if email is not None:
            with tenant_context(email.organization_id):
                now = utcnow()
                email.open_count = (email.open_count or 0) + 1
                if email.opened_at is None:
                    email.opened_at = now      # first open only, idempotent
                email.last_opened_at = now
                await db.commit()
    except Exception:
        # Never surface a tracking error to the recipient's mail client.
        await db.rollback()
    return Response(_PIXEL_GIF, media_type="image/gif")
