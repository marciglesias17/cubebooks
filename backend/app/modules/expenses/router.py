import asyncio
import uuid
from datetime import date, datetime
from decimal import Decimal

from arq.connections import ArqRedis, create_pool
from arq.connections import RedisSettings as ArqRedisSettings
from fastapi import APIRouter, Depends, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit
from app.core.config import get_infra
from app.core.deps import get_current_user, require_role
from app.core.errors import ConflictError, InvalidStateError, NotFoundError
from app.core.periods import period_conditions
from app.core.storage import read_bytes
from app.db.base import utcnow
from app.db.models.catalog import Category
from app.db.models.contacts import Contact
from app.db.models.documents import Document
from app.db.models.expenses import (
    Expense,
    ExpenseDocSource,
    ExpenseDocStatus,
    ExpenseDocument,
    ExpenseStatus,
)
from app.db.models.mail import EmailMessage
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.modules.expenses.service import (
    ApproveFields,
    approve_expense_document,
    assign_internal_number,
    check_upload,
    find_business_duplicate,
    ingest_document,
    normalize_upload,
    post_expense_journal,
    resolve_supplier,
)

router = APIRouter(prefix="/expenses", tags=["expenses"])

accountant = require_role(UserRole.accountant)

_arq_pool: ArqRedis | None = None


async def get_arq() -> ArqRedis:
    global _arq_pool
    if _arq_pool is None:
        _arq_pool = await create_pool(ArqRedisSettings.from_dsn(get_infra().redis_url))
    return _arq_pool


class ExpenseDocOut(BaseModel):
    id: uuid.UUID
    source: ExpenseDocSource
    document_id: uuid.UUID
    received_at: datetime
    status: ExpenseDocStatus
    ai_extraction: dict | None
    ai_confidence: float | None
    review_flags: list | None
    from_addr: str | None = None
    model_config = {"from_attributes": True}


class ExpenseOut(BaseModel):
    id: uuid.UUID
    expense_document_id: uuid.UUID | None
    internal_number: str | None
    contact_id: uuid.UUID | None
    merchant: str | None
    supplier_invoice_number: str | None
    issue_date: date | None
    due_date: date | None
    currency: str
    subtotal: Decimal
    tax_total: Decimal
    total: Decimal
    category_id: uuid.UUID | None
    tax_id: uuid.UUID | None
    project_id: uuid.UUID | None
    status: ExpenseStatus
    tags: list[str] | None
    payment_method: str | None
    notes: str | None
    model_config = {"from_attributes": True}


class ExpenseListItemOut(ExpenseOut):
    contact_name: str | None
    category_name: str | None


class ExpenseListOut(BaseModel):
    items: list[ExpenseListItemOut]
    total: int
    sum_subtotal: Decimal
    sum_tax: Decimal
    sum_total: Decimal


TWO_PLACES = Decimal("0.01")


def _money_sum(values) -> Decimal:
    return sum((Decimal(str(v)) for v in values), Decimal("0")).quantize(TWO_PLACES)


MAX_UPLOAD_BYTES = 20 * 1024 * 1024
# Photo conversions running at once, over all requests: each one holds a
# decoded picture, so unbounded parallel uploads could exhaust the memory of
# the single API process every organization shares.
_conversions = asyncio.Semaphore(2)


def _upload_size(file: UploadFile) -> int:
    """Size of an uploaded part in bytes, without reading it."""
    if file.size is not None:
        return file.size
    return file.file.seek(0, 2)


@router.post("/documents/upload", response_model=list[ExpenseDocOut], status_code=201)
async def upload_documents(
    files: list[UploadFile],
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Manual upload entry point. Each file becomes an expense document and is
    queued for AI extraction. PDFs are stored as they come; photos (JPEG, PNG,
    WebP) are converted to a one-page PDF first; anything else is a 415 for
    the whole batch."""
    if len(files) > 50:
        raise HTTPException(413, "Too many files (max 50 per upload)")
    # First pass, cheap: size and kind of every file (a few kB read from each,
    # the parts themselves stay spooled on disk), so a bad file rejects the
    # request before anything is stored.
    accepted: list[tuple[UploadFile, str]] = []
    for file in files:
        filename = file.filename or "document.pdf"
        size = await asyncio.to_thread(_upload_size, file)
        if size == 0:
            continue
        if size > MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"{file.filename or 'file'} exceeds 20 MB")
        await asyncio.to_thread(check_upload, file.file, filename)
        accepted.append((file, filename))
    # Second pass: read, convert and store one file at a time, so the request
    # never holds more than one of them in memory.
    results: list[ExpenseDocument] = []
    new_ids: list[str] = []
    for file, filename in accepted:
        await file.seek(0)
        data = await file.read()
        # Decoding and re-encoding a photo is CPU work: keep it off the loop,
        # and bounded across requests.
        async with _conversions:
            data, filename = await asyncio.to_thread(normalize_upload, data, filename)
        doc, is_new = await ingest_document(
            db, data, filename,
            source=ExpenseDocSource.upload, uploaded_by=user.id,
        )
        del data
        if is_new:
            new_ids.append(str(doc.id))
        results.append(doc)
    # Queued only now: a photo whose pixel data turns out damaged fails the
    # request above, and then none of the batch must be left queued.
    queue = await get_arq()
    for doc_id in new_ids:
        await queue.enqueue_job("extract_expense_document", doc_id)
    await audit(db, user_id=user.id, entity="expense_document", entity_id=None,
                action="upload", after={"count": len(results)})
    await db.commit()
    return results


@router.get("/documents", response_model=list[ExpenseDocOut])
async def list_documents(
    status_filter: ExpenseDocStatus | None = None,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    # Left-join the source email so the list can surface the sender address.
    stmt = (
        select(ExpenseDocument, EmailMessage.from_addr)
        .outerjoin(EmailMessage, ExpenseDocument.email_message_id == EmailMessage.id)
        .order_by(ExpenseDocument.received_at.desc())
    )
    if status_filter is not None:
        stmt = stmt.where(ExpenseDocument.status == status_filter)
    rows = (await db.execute(stmt)).all()
    return [
        ExpenseDocOut.model_validate(doc).model_copy(update={"from_addr": from_addr})
        for doc, from_addr in rows
    ]


@router.get("/documents/{doc_id}", response_model=ExpenseDocOut)
async def get_document(
    doc_id: uuid.UUID, _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    doc = await db.get(ExpenseDocument, doc_id)
    if doc is None:
        raise NotFoundError("Expense document not found")
    return doc


@router.get("/documents/{doc_id}/file")
async def get_document_file(
    doc_id: uuid.UUID, _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    doc = await db.get(ExpenseDocument, doc_id)
    if doc is None:
        raise NotFoundError("Expense document not found")
    binary = await db.get(Document, doc.document_id)
    return Response(read_bytes(binary.storage_path), media_type=binary.mime)


@router.post("/documents/{doc_id}/reextract", response_model=ExpenseDocOut)
async def reextract(
    doc_id: uuid.UUID, _: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    doc = await db.get(ExpenseDocument, doc_id)
    if doc is None:
        raise NotFoundError("Expense document not found")
    if doc.status == ExpenseDocStatus.approved:
        # Rewinding an approved doc to `received` would let it be re-approved,
        # creating a second Expense and a duplicate journal entry.
        raise InvalidStateError("Cannot re-extract an approved document")
    doc.status = ExpenseDocStatus.received
    doc.review_flags = [
        flag for flag in (doc.review_flags or [])
        if not flag.startswith("extraction_failed")
    ]
    await db.commit()
    queue = await get_arq()
    await queue.enqueue_job("extract_expense_document", str(doc.id))
    return doc


class ApproveRequest(ApproveFields):
    """Reviewed & possibly corrected fields. Creating the supplier on the fly
    is supported by passing new_supplier_name instead of contact_id; personal
    expenses may instead carry just a merchant name (no contact created)."""


@router.post("/documents/{doc_id}/approve", response_model=ExpenseOut)
async def approve_document(
    doc_id: uuid.UUID, body: ApproveRequest,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    doc = await db.get(ExpenseDocument, doc_id)
    if doc is None:
        raise NotFoundError("Expense document not found")
    return await approve_expense_document(db, doc, body, reviewed_by=user.id)


@router.post("/documents/{doc_id}/reject", response_model=ExpenseDocOut)
async def reject_document(
    doc_id: uuid.UUID, reason: str = "",
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    doc = await db.get(ExpenseDocument, doc_id)
    if doc is None:
        raise NotFoundError("Expense document not found")
    if doc.status == ExpenseDocStatus.approved:
        # Rejecting an approved doc would orphan its live Expense/journal entry.
        raise InvalidStateError("Cannot reject an approved document")
    doc.status = ExpenseDocStatus.rejected
    doc.reviewed_by = user.id
    doc.reviewed_at = utcnow()
    await audit(db, user_id=user.id, entity="expense_document", entity_id=doc.id,
                action="reject", after={"reason": reason})
    await db.commit()
    return doc


@router.delete("/documents/{doc_id}", status_code=204)
async def delete_document(
    doc_id: uuid.UUID,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Discard a useless scanned document (junk, spam, unreadable page) from the
    review queue. Conservative: only the ExpenseDocument row is removed — the
    shared Document row and the on-disk file are kept (storage is reclaimed
    later by a sweep) because the local storage path is sha-based and NOT
    org-scoped, so dropping the bytes could break another organisation that
    happens to reference the same content."""
    doc = await db.get(ExpenseDocument, doc_id)
    if doc is None:
        raise NotFoundError("Expense document not found")
    if doc.status == ExpenseDocStatus.approved:
        # Approved docs back a live Expense/journal entry — never deletable.
        raise InvalidStateError("Cannot delete an approved document")
    # Safety check: refuse if the doc backs a real expense (e.g. an approved
    # doc later moved status, or a manual expense linked to it).
    linked = (await db.execute(
        select(Expense.id).where(Expense.expense_document_id == doc.id)
    )).scalar_one_or_none()
    if linked is not None:
        raise ConflictError(f"Document is linked to expense {linked}")
    prior_status = doc.status.value
    await db.delete(doc)
    await audit(db, user_id=user.id, entity="expense_document", entity_id=doc_id,
                action="delete", before={"status": prior_status})
    await db.commit()
    return Response(status_code=204)


class ExpenseCreateIn(BaseModel):
    """Manual purchase entry: same supplier resolution as the review flow but
    without requiring a source document. At least one of contact_id,
    new_supplier_name or merchant is required."""

    contact_id: uuid.UUID | None = None
    new_supplier_name: str | None = None
    merchant: str | None = Field(default=None, max_length=150)
    new_supplier_tax_id: str | None = None
    new_supplier_iban: str | None = None
    new_supplier_email: str | None = None
    supplier_invoice_number: str | None = None
    issue_date: date | None = None
    due_date: date | None = None
    currency: str = "EUR"
    subtotal: Decimal
    tax_total: Decimal
    total: Decimal
    category_id: uuid.UUID | None = None
    tax_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None   # charge this purchase to a project
    tags: list[str] | None = None
    payment_method: str | None = None
    notes: str | None = None
    expense_document_id: uuid.UUID | None = None


@router.post("", response_model=ExpenseOut, status_code=201)
async def create_expense(
    body: ExpenseCreateIn, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    # A purchase of nothing is always a data-entry slip (typically an amount
    # the client failed to parse), and amounts cannot be edited afterwards.
    if body.total == 0:
        raise InvalidStateError("Purchase total cannot be 0")
    contact = await resolve_supplier(
        db, contact_id=body.contact_id, new_supplier_name=body.new_supplier_name,
        merchant=body.merchant,
        new_supplier_tax_id=body.new_supplier_tax_id, new_supplier_iban=body.new_supplier_iban,
        new_supplier_email=body.new_supplier_email,
    )

    if contact is not None:
        dup = await find_business_duplicate(
            db, contact.id, body.supplier_invoice_number, body.total
        )
        if dup is not None:
            raise ConflictError(f"Duplicate: same supplier, number and total as expense {dup.id}")

    expense = Expense(
        expense_document_id=body.expense_document_id,
        contact_id=contact.id if contact else None, merchant=body.merchant,
        supplier_invoice_number=body.supplier_invoice_number,
        issue_date=body.issue_date, due_date=body.due_date,
        currency=body.currency, subtotal=body.subtotal,
        tax_total=body.tax_total, total=body.total,
        category_id=body.category_id, tax_id=body.tax_id, project_id=body.project_id,
        tags=body.tags, payment_method=body.payment_method, notes=body.notes,
    )
    db.add(expense)
    await assign_internal_number(db, expense)
    await db.flush()
    await post_expense_journal(db, expense)
    await audit(db, user_id=user.id, entity="expense", entity_id=expense.id, action="create",
                after={"supplier": contact.legal_name if contact else expense.merchant,
                       "total": str(expense.total)})
    await db.commit()
    return expense


class ExpensePatchIn(BaseModel):
    """Post-approval edits. Amount fields stay immutable — those belong to the
    document and its journal entry; the payment status flips here or via bank
    reconciliation (which also posts the payment entry)."""

    status: ExpenseStatus | None = None
    category_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    due_date: date | None = None
    payment_method: str | None = None
    tags: list[str] | None = None
    notes: str | None = None


@router.get("/{expense_id}", response_model=ExpenseListItemOut)
async def get_expense(
    expense_id: uuid.UUID,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Single purchase with its supplier and category names resolved (mirrors
    the list rows), for the /purchases detail page."""
    row = (
        await db.execute(
            select(Expense, Contact.legal_name, Category.name)
            .outerjoin(Contact, Contact.id == Expense.contact_id)
            .outerjoin(Category, Category.id == Expense.category_id)
            .where(Expense.id == expense_id)
        )
    ).first()
    if row is None:
        raise NotFoundError("Expense not found")
    expense, contact_name, category_name = row
    return ExpenseListItemOut(
        **ExpenseOut.model_validate(expense).model_dump(),
        contact_name=contact_name or expense.merchant,
        category_name=category_name,
    )


@router.patch("/{expense_id}", response_model=ExpenseOut)
async def update_expense(
    expense_id: uuid.UUID,
    body: ExpensePatchIn,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    expense = await db.get(Expense, expense_id)
    if expense is None:
        raise NotFoundError("Expense not found")
    before = {"status": expense.status.value}
    for field in ("status", "category_id", "due_date",
                  "payment_method", "tags", "notes"):
        value = getattr(body, field)
        if value is not None:
            setattr(expense, field, value)
    # project_id is the one field that must be clearable: everywhere else None
    # means "leave it alone", but "no project" is a real value the UI sends.
    # model_fields_set tells omitted apart from explicitly null.
    if "project_id" in body.model_fields_set:
        expense.project_id = body.project_id
    await audit(db, user_id=user.id, entity="expense", entity_id=expense.id, action="update",
                before=before, after={"status": expense.status.value})
    await db.commit()
    return await db.get(Expense, expense.id)


class ExpenseImportIn(BaseModel):
    """Historical migration entry: original internal number preserved."""

    internal_number: str
    contact_id: uuid.UUID
    supplier_invoice_number: str | None = None
    issue_date: date
    due_date: date | None = None
    currency: str = "EUR"
    subtotal: Decimal
    tax_total: Decimal = Decimal("0")
    total: Decimal
    category_id: uuid.UUID | None = None
    status: ExpenseStatus = ExpenseStatus.paid
    tags: list[str] | None = None
    notes: str | None = None


@router.post("/import", response_model=ExpenseOut, status_code=201)
async def import_expense(
    body: ExpenseImportIn,
    user: User = Depends(require_role(UserRole.admin)),
    db: AsyncSession = Depends(get_db),
):
    contact = await db.get(Contact, body.contact_id)
    if contact is None:
        raise NotFoundError("Contact not found")
    duplicate = (await db.execute(
        select(Expense.id).where(Expense.internal_number == body.internal_number)
    )).scalar_one_or_none()
    if duplicate is not None:
        raise InvalidStateError(f"Expense {body.internal_number} already imported")

    # Historical data may contain two genuine documents with the same
    # (supplier, number, total); disambiguate instead of tripping the
    # business-dedup constraint meant for double data entry.
    supplier_number = body.supplier_invoice_number
    clash = (await db.execute(
        select(Expense.id).where(
            Expense.contact_id == body.contact_id,
            Expense.supplier_invoice_number.is_(None) if supplier_number is None
            else Expense.supplier_invoice_number == supplier_number,
            Expense.total == body.total,
        )
    )).scalar_one_or_none()
    if clash is not None:
        supplier_number = f"{supplier_number or 's/n'} ({body.internal_number})"

    expense = Expense(
        internal_number=body.internal_number, contact_id=body.contact_id,
        supplier_invoice_number=supplier_number,
        issue_date=body.issue_date, due_date=body.due_date,
        currency=body.currency, subtotal=body.subtotal,
        tax_total=body.tax_total, total=body.total,
        category_id=body.category_id, status=body.status,
        tags=body.tags, notes=body.notes,
    )
    db.add(expense)
    await db.flush()
    from app.modules.accounting import service as accounting

    await accounting.post_expense(db, expense)
    await audit(db, user_id=user.id, entity="expense", entity_id=expense.id,
                action="import", after={"internal_number": expense.internal_number})
    await db.commit()
    return await db.get(Expense, expense.id)


@router.get("", response_model=ExpenseListOut)
async def list_expenses(
    q: str | None = None,
    status: ExpenseStatus | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    tag: str | None = None,
    contact_id: uuid.UUID | None = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Filtered expense listing. Totals and sums cover the whole filtered set,
    not just the returned page. Merchant-only expenses (no supplier contact)
    surface their merchant as contact_name."""
    stmt = (
        select(Expense, Contact.legal_name, Category.name)
        .outerjoin(Contact, Contact.id == Expense.contact_id)
        .outerjoin(Category, Category.id == Expense.category_id)
        .order_by(Expense.created_at.desc())
    )
    if status is not None:
        stmt = stmt.where(Expense.status == status)
    if contact_id is not None:
        stmt = stmt.where(Expense.contact_id == contact_id)
    if q:
        pattern = f"%{q}%"
        stmt = stmt.where(or_(
            Expense.supplier_invoice_number.ilike(pattern),
            Expense.internal_number.ilike(pattern),
            Expense.merchant.ilike(pattern),
            Contact.legal_name.ilike(pattern),
        ))
    # Date range applies to the issue date, or to the creation day for
    # expenses that have none yet (drafts, in review), so they show up in the
    # period they were created.
    stmt = stmt.where(*period_conditions(Expense, date_from, date_to))

    rows = (await db.execute(stmt)).all()
    if tag:
        rows = [
            (expense, contact_name, category_name)
            for expense, contact_name, category_name in rows
            if tag in (expense.tags or [])
        ]

    items = [
        ExpenseListItemOut(
            **ExpenseOut.model_validate(expense).model_dump(),
            contact_name=contact_name or expense.merchant,
            category_name=category_name,
        )
        for expense, contact_name, category_name in rows[offset:offset + limit]
    ]
    return ExpenseListOut(
        items=items,
        total=len(rows),
        sum_subtotal=_money_sum(expense.subtotal for expense, _c, _k in rows),
        sum_tax=_money_sum(expense.tax_total for expense, _c, _k in rows),
        sum_total=_money_sum(expense.total for expense, _c, _k in rows),
    )
