import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit
from app.core.deps import get_current_user, require_role
from app.core.errors import NotFoundError
from app.db.base import utcnow
from app.db.models.contacts import Contact, ContactKind
from app.db.models.users import User, UserRole
from app.db.session import get_db

router = APIRouter(prefix="/contacts", tags=["contacts"])


class ContactIn(BaseModel):
    kind: ContactKind
    legal_name: str
    trade_name: str | None = None
    tax_id: str | None = None
    vat_number: str | None = None
    is_company: bool = True
    is_shareholder: bool = False
    country: str = "AD"
    address: str | None = None
    city: str | None = None
    postal_code: str | None = None
    province: str | None = None
    email: EmailStr | None = None
    phone: str | None = None
    mobile: str | None = None
    website: str | None = None
    tags: list[str] | None = None
    payment_method: str | None = None
    iban: str | None = None
    payment_terms_days: int = Field(default=30, ge=0, le=365)
    default_tax_id: uuid.UUID | None = None
    default_category_id: uuid.UUID | None = None
    language: str = "es"
    currency: str = "EUR"
    notes: str | None = None


class ContactOut(ContactIn):
    id: uuid.UUID
    archived_at: datetime | None = None

    model_config = {"from_attributes": True}


@router.get("", response_model=list[ContactOut])
async def list_contacts(
    kind: ContactKind | None = None,
    q: str | None = Query(default=None, description="search in names / tax id"),
    include_archived: bool = False,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Contact).order_by(Contact.legal_name)
    if kind is not None:
        stmt = stmt.where(or_(Contact.kind == kind, Contact.kind == ContactKind.both))
    if not include_archived:
        stmt = stmt.where(Contact.archived_at.is_(None))
    if q:
        like = f"%{q}%"
        stmt = stmt.where(
            or_(Contact.legal_name.like(like), Contact.trade_name.like(like), Contact.tax_id.like(like))
        )
    return (await db.execute(stmt)).scalars().all()


@router.get("/{contact_id}", response_model=ContactOut)
async def get_contact(
    contact_id: uuid.UUID, _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    contact = await db.get(Contact, contact_id)
    if contact is None:
        raise NotFoundError("Contact not found")
    return contact


@router.post("", response_model=ContactOut, status_code=201)
async def create_contact(
    body: ContactIn,
    user: User = Depends(require_role(UserRole.accountant)),
    db: AsyncSession = Depends(get_db),
):
    contact = Contact(**body.model_dump())
    db.add(contact)
    await db.flush()
    await audit(db, user_id=user.id, entity="contact", entity_id=contact.id, action="create",
                after={"legal_name": contact.legal_name})
    await db.commit()
    return contact


@router.put("/{contact_id}", response_model=ContactOut)
async def update_contact(
    contact_id: uuid.UUID,
    body: ContactIn,
    user: User = Depends(require_role(UserRole.accountant)),
    db: AsyncSession = Depends(get_db),
):
    contact = await db.get(Contact, contact_id)
    if contact is None:
        raise NotFoundError("Contact not found")
    # IBAN change on a known supplier is a classic fraud signal — keep it auditable
    before = {"legal_name": contact.legal_name, "iban": contact.iban, "email": contact.email}
    for field, value in body.model_dump().items():
        setattr(contact, field, value)
    await audit(db, user_id=user.id, entity="contact", entity_id=contact.id, action="update",
                before=before, after={"legal_name": contact.legal_name, "iban": contact.iban})
    await db.commit()
    return contact


@router.post("/{contact_id}/archive", response_model=ContactOut)
async def archive_contact(
    contact_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.accountant)),
    db: AsyncSession = Depends(get_db),
):
    contact = await db.get(Contact, contact_id)
    if contact is None:
        raise NotFoundError("Contact not found")
    contact.archived_at = utcnow()
    await audit(db, user_id=user.id, entity="contact", entity_id=contact.id, action="archive")
    await db.commit()
    return contact


@router.get("/{contact_id}/summary")
async def contact_summary(
    contact_id: uuid.UUID, _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Billing overview for the contact drawer: sales (what we invoiced them)
    and purchases (what they invoiced us), plus the latest documents."""
    from decimal import Decimal

    from sqlalchemy import func

    from app.db.models.expenses import Expense, ExpenseStatus
    from app.db.models.invoicing import Invoice, InvoiceKind, InvoiceStatus

    contact = await db.get(Contact, contact_id)
    if contact is None:
        raise NotFoundError("Contact not found")

    async def block(total_stmt, count_stmt, pending_stmt):
        total = Decimal(str((await db.execute(total_stmt)).scalar() or 0))
        count = int((await db.execute(count_stmt)).scalar() or 0)
        pending = Decimal(str((await db.execute(pending_stmt)).scalar() or 0))
        avg = (total / count).quantize(Decimal("0.01")) if count else Decimal("0")
        return {"total": str(total), "count": count, "average": str(avg), "pending": str(pending)}

    issued = Invoice.status.notin_((InvoiceStatus.draft, InvoiceStatus.voided))
    sales = await block(
        select(func.coalesce(func.sum(Invoice.total), 0)).where(
            Invoice.contact_id == contact_id, Invoice.kind == InvoiceKind.invoice, issued),
        select(func.count()).select_from(Invoice).where(
            Invoice.contact_id == contact_id, Invoice.kind == InvoiceKind.invoice, issued),
        select(func.coalesce(func.sum(Invoice.total), 0)).where(
            Invoice.contact_id == contact_id, Invoice.kind == InvoiceKind.invoice,
            Invoice.status.in_((InvoiceStatus.issued, InvoiceStatus.sent,
                                InvoiceStatus.partially_paid, InvoiceStatus.overdue))),
    )
    purchases = await block(
        select(func.coalesce(func.sum(Expense.total), 0)).where(Expense.contact_id == contact_id),
        select(func.count()).select_from(Expense).where(Expense.contact_id == contact_id),
        select(func.coalesce(func.sum(Expense.total), 0)).where(
            Expense.contact_id == contact_id, Expense.status == ExpenseStatus.pending),
    )

    recent_invoices = (await db.execute(
        select(Invoice).where(Invoice.contact_id == contact_id, issued)
        .order_by(Invoice.issue_date.desc()).limit(5)
    )).scalars().all()
    recent_expenses = (await db.execute(
        select(Expense).where(Expense.contact_id == contact_id)
        .order_by(Expense.issue_date.desc()).limit(5)
    )).scalars().all()

    return {
        "sales": sales,
        "purchases": purchases,
        "recent_invoices": [
            {"id": str(i.id), "full_number": i.full_number, "issue_date": str(i.issue_date),
             "total": str(i.total), "status": i.status.value}
            for i in recent_invoices
        ],
        "recent_expenses": [
            {"id": str(e.id), "internal_number": e.internal_number,
             "supplier_invoice_number": e.supplier_invoice_number,
             "issue_date": str(e.issue_date), "total": str(e.total), "status": e.status.value}
            for e in recent_expenses
        ],
    }
