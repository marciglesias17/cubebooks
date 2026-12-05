"""Recurring invoices API: template CRUD, pause/resume, manual run-now and
the per-template run history. Materialization itself lives in service.py and
is shared with the worker cron (tasks.py)."""

import uuid
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit
from app.core.deps import get_current_user, require_business_org, require_role
from app.core.errors import InvalidStateError, NotFoundError
from app.db.models.catalog import NumberSeries, SeriesDocType, Tax
from app.db.models.contacts import Contact
from app.db.models.invoicing import Invoice
from app.db.models.recurring import (
    RecurringFrequency,
    RecurringInvoice,
    RecurringRun,
    RecurringRunStatus,
)
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.modules.invoicing import service as invoicing
from app.modules.recurring import service

router = APIRouter(prefix="/recurring-invoices", tags=["recurring"],
                   dependencies=[Depends(require_business_org)])

accountant = require_role(UserRole.accountant)

TWO_PLACES = Decimal("0.01")


class TemplateLineIn(BaseModel):
    description: str
    qty: Decimal = Field(default=Decimal("1"), ge=0)
    unit_price: Decimal = Field(default=Decimal("0"), ge=0)
    discount_pct: Decimal = Field(default=Decimal("0"), ge=0, le=100)
    tax_id: uuid.UUID | None = None


class RecurringIn(BaseModel):
    name: str
    contact_id: uuid.UUID
    series_id: uuid.UUID | None = None
    frequency: RecurringFrequency
    interval: int = Field(1, ge=1)
    next_run_date: date
    end_date: date | None = None
    auto_issue: bool = True
    auto_send: bool = False
    currency: str = Field(default="EUR", max_length=3)
    payment_method: str | None = None
    tags: list[str] | None = None
    notes: str | None = None
    template_lines: list[TemplateLineIn] = []


class RecurringOut(BaseModel):
    id: uuid.UUID
    name: str
    contact_id: uuid.UUID
    series_id: uuid.UUID | None
    frequency: RecurringFrequency
    interval: int
    next_run_date: date
    end_date: date | None
    auto_issue: bool
    auto_send: bool
    currency: str
    payment_method: str | None
    tags: list[str] | None
    notes: str | None
    template_lines: list[TemplateLineIn]
    active: bool
    last_run_at: datetime | None
    model_config = {"from_attributes": True}


class RecurringListItemOut(RecurringOut):
    contact_name: str | None
    next_amount: str


class RecurringListOut(BaseModel):
    items: list[RecurringListItemOut]
    total: int


class RunOut(BaseModel):
    id: uuid.UUID
    run_date: date
    status: RecurringRunStatus
    invoice_id: uuid.UUID | None
    invoice_full_number: str | None
    amount_total: Decimal | None
    error: str | None
    created_at: datetime


def _next_amount(template: RecurringInvoice, rates: dict[uuid.UUID, Decimal]) -> str:
    """Projected total of the next materialization using today's tax rates
    (per-line rounding mirrors invoicing service.compute_line)."""
    subtotal = tax_total = Decimal("0")
    for raw in template.template_lines or []:
        qty = Decimal(str(raw.get("qty") or "1"))
        unit_price = Decimal(str(raw.get("unit_price") or "0"))
        discount_pct = Decimal(str(raw.get("discount_pct") or "0"))
        discounted = qty * unit_price * (Decimal("1") - discount_pct / Decimal("100"))
        rate = Decimal("0")
        if raw.get("tax_id"):
            rate = rates.get(uuid.UUID(str(raw["tax_id"])), Decimal("0"))
        subtotal += discounted.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
        tax_total += (discounted * rate / Decimal("100")).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    return str((subtotal + tax_total).quantize(TWO_PLACES, rounding=ROUND_HALF_UP))


async def _load(db: AsyncSession, recurring_id: uuid.UUID) -> RecurringInvoice:
    template = await db.get(RecurringInvoice, recurring_id)
    if template is None:
        raise NotFoundError("Recurring invoice not found")
    return template


async def _validate_refs(db: AsyncSession, body: RecurringIn) -> None:
    if not body.template_lines:
        raise InvalidStateError("A recurring invoice needs at least one template line")
    if await db.get(Contact, body.contact_id) is None:
        raise NotFoundError("Contact not found")
    if body.series_id is not None:
        # Reject a non-invoice series so a template can't consume the quote or
        # purchase sequence. Tenant-scoped, so a cross-org id resolves to None.
        series = await db.get(NumberSeries, body.series_id)
        if series is None:
            raise NotFoundError("Number series not found")
        if series.doc_type != SeriesDocType.invoice:
            raise InvalidStateError("series_id must be an invoice series")
    tax_ids = {line.tax_id for line in body.template_lines if line.tax_id is not None}
    if tax_ids:
        known = set((await db.execute(select(Tax.id).where(Tax.id.in_(tax_ids)))).scalars())
        missing = tax_ids - known
        if missing:
            raise NotFoundError("Tax not found")


async def _apply(db: AsyncSession, template: RecurringInvoice, body: RecurringIn) -> None:
    template.name = body.name
    template.contact_id = body.contact_id
    # Resolve the organization's default when the client omits the series, so a
    # save from a client without a series picker cannot blank an existing one.
    template.series_id = body.series_id or await invoicing.default_series_id(
        db, SeriesDocType.invoice
    )
    template.frequency = body.frequency
    template.interval = body.interval
    template.next_run_date = body.next_run_date
    template.end_date = body.end_date
    template.auto_issue = body.auto_issue
    template.auto_send = body.auto_send
    template.currency = body.currency
    template.payment_method = body.payment_method
    template.tags = body.tags
    template.notes = body.notes
    # JSON-mode dump keeps Decimals as exact strings inside the JSON column
    template.template_lines = [line.model_dump(mode="json") for line in body.template_lines]


def _run_out(run: RecurringRun, full_number: str | None) -> RunOut:
    return RunOut(
        id=run.id,
        run_date=run.run_date,
        status=run.status,
        invoice_id=run.invoice_id,
        invoice_full_number=full_number,
        amount_total=run.amount_total,
        error=run.error,
        created_at=run.created_at,
    )


@router.get("", response_model=RecurringListOut)
async def list_recurring(
    q: str | None = None,
    active: bool | None = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Template listing with contact name and the projected next amount
    (computed from template_lines with the current tax rates)."""
    stmt = (
        select(RecurringInvoice, Contact.legal_name)
        .join(Contact, Contact.id == RecurringInvoice.contact_id)
        .order_by(RecurringInvoice.created_at.desc())
    )
    if active is not None:
        stmt = stmt.where(RecurringInvoice.active.is_(active))
    if q:
        pattern = f"%{q}%"
        stmt = stmt.where(
            or_(RecurringInvoice.name.ilike(pattern), Contact.legal_name.ilike(pattern))
        )
    rows = (await db.execute(stmt)).all()

    tax_ids = {
        uuid.UUID(str(raw["tax_id"]))
        for template, _name in rows
        for raw in (template.template_lines or [])
        if raw.get("tax_id")
    }
    rates: dict[uuid.UUID, Decimal] = {}
    if tax_ids:
        found = (await db.execute(select(Tax.id, Tax.rate).where(Tax.id.in_(tax_ids)))).all()
        rates = {tax_id: Decimal(str(rate)) for tax_id, rate in found}

    items = [
        RecurringListItemOut(
            **RecurringOut.model_validate(template).model_dump(),
            contact_name=name,
            next_amount=_next_amount(template, rates),
        )
        for template, name in rows[offset:offset + limit]
    ]
    return RecurringListOut(items=items, total=len(rows))


@router.get("/{recurring_id}", response_model=RecurringOut)
async def get_recurring(
    recurring_id: uuid.UUID,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _load(db, recurring_id)


@router.post("", response_model=RecurringOut, status_code=201)
async def create_recurring(
    body: RecurringIn, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    await _validate_refs(db, body)
    template = RecurringInvoice(created_by=user.id, template_lines=[])
    await _apply(db, template, body)
    db.add(template)
    await db.flush()
    await audit(
        db, user_id=user.id, entity="recurring_invoice", entity_id=template.id, action="create"
    )
    await db.commit()
    return template


@router.put("/{recurring_id}", response_model=RecurringOut)
async def update_recurring(
    recurring_id: uuid.UUID,
    body: RecurringIn,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    template = await _load(db, recurring_id)
    await _validate_refs(db, body)
    await _apply(db, template, body)
    await audit(
        db, user_id=user.id, entity="recurring_invoice", entity_id=template.id, action="update"
    )
    await db.commit()
    return template


@router.post("/{recurring_id}/pause", response_model=RecurringOut)
async def pause_recurring(
    recurring_id: uuid.UUID,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    template = await _load(db, recurring_id)
    template.active = False
    await audit(
        db, user_id=user.id, entity="recurring_invoice", entity_id=template.id, action="pause"
    )
    await db.commit()
    return template


@router.post("/{recurring_id}/resume", response_model=RecurringOut)
async def resume_recurring(
    recurring_id: uuid.UUID,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    template = await _load(db, recurring_id)
    template.active = True
    await audit(
        db, user_id=user.id, entity="recurring_invoice", entity_id=template.id, action="resume"
    )
    await db.commit()
    return template


@router.post("/{recurring_id}/run-now", response_model=RunOut)
async def run_now(
    recurring_id: uuid.UUID,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Materialize the next scheduled period immediately, regardless of its
    date — same code path as the cron, so the schedule advances and the cron
    will not create a duplicate for the period."""
    template = await _load(db, recurring_id)
    run, _created = await service.run_once(db, template, actor_id=user.id)
    await db.commit()
    full_number = None
    if run.invoice_id is not None:
        invoice = await db.get(Invoice, run.invoice_id)
        full_number = invoice.full_number if invoice else None
    return _run_out(run, full_number)


@router.get("/{recurring_id}/runs", response_model=list[RunOut])
async def list_runs(
    recurring_id: uuid.UUID,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Run history for a template, newest first, with the materialized
    invoice's full number joined in."""
    await _load(db, recurring_id)
    rows = (
        await db.execute(
            select(RecurringRun, Invoice.full_number)
            .outerjoin(Invoice, Invoice.id == RecurringRun.invoice_id)
            .where(RecurringRun.recurring_invoice_id == recurring_id)
            .order_by(RecurringRun.run_date.desc(), RecurringRun.created_at.desc())
        )
    ).all()
    return [_run_out(run, full_number) for run, full_number in rows]
