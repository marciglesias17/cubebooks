"""Global log of sent invoice emails for the active organization.

Tenant-scoped: the InvoiceEmail listener auto-filters to the current org, so
this lists every invoice email of the active organization (never cross-org).
"""

import uuid
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user, require_business_org
from app.db.models.invoicing import Invoice, InvoiceEmail, InvoiceEmailStatus
from app.db.models.users import User
from app.db.session import get_db

router = APIRouter(
    prefix="/communications", tags=["communications"],
    dependencies=[Depends(require_business_org)],
)


class CommunicationRow(BaseModel):
    id: uuid.UUID
    sent_at: datetime | None
    invoice_id: uuid.UUID
    full_number: str | None
    to_addr: str
    subject: str
    status: InvoiceEmailStatus
    open_count: int
    opened_at: datetime | None
    last_opened_at: datetime | None


class CommunicationListOut(BaseModel):
    items: list[CommunicationRow]
    total: int


@router.get("", response_model=CommunicationListOut)
async def list_communications(
    q: str | None = None,
    status: InvoiceEmailStatus | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 25,
    offset: int = 0,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Paginated log of sent invoice emails, joined to the invoice number and
    filterable by recipient/number (q), delivery status and send date."""
    base = select(InvoiceEmail).join(Invoice, InvoiceEmail.invoice_id == Invoice.id)
    if q:
        like = f"%{q}%"
        base = base.where(or_(InvoiceEmail.to_addr.ilike(like), Invoice.full_number.ilike(like)))
    if status is not None:
        base = base.where(InvoiceEmail.status == status)
    # Filter and sort on created_at (the send-attempt time, always populated),
    # not sent_at: failed/queued rows have sent_at IS NULL and would otherwise
    # fall outside the date window and never appear under the "Fallido" filter.
    # Ordering on created_at also avoids MySQL's lack of NULLS LAST support.
    if date_from is not None:
        base = base.where(InvoiceEmail.created_at >= date_from)
    if date_to is not None:
        # Half-open upper bound: include the whole `date_to` day.
        base = base.where(InvoiceEmail.created_at < date_to + timedelta(days=1))

    total = (await db.execute(
        select(func.count()).select_from(base.subquery())
    )).scalar_one()

    rows = (await db.execute(
        base.add_columns(Invoice.full_number)
        .order_by(InvoiceEmail.created_at.desc())
        .limit(limit).offset(offset)
    )).all()

    items = [
        CommunicationRow(
            id=email.id, sent_at=email.sent_at, invoice_id=email.invoice_id,
            full_number=full_number, to_addr=email.to_addr, subject=email.subject,
            status=email.status, open_count=email.open_count,
            opened_at=email.opened_at, last_opened_at=email.last_opened_at,
        )
        for email, full_number in rows
    ]
    return CommunicationListOut(items=items, total=total)
