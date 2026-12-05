"""Turning project work into invoices: approved hours and fixed-price milestones.

Both routes land on a plain draft Invoice built through the normal invoicing
pipeline (``_apply_lines`` -> ``compute_line``), exactly like quote conversion in
``app/modules/quotes/router.py``. Nothing about tax, rounding or numbering is
reimplemented here: the draft picks up a number only when somebody issues it.

The source rows are stamped with the invoice id under an optimistic guard, so
two people clicking "invoice" at the same time cannot bill the same hour twice.
Deleting or voiding that draft releases them again — see
``projects.service.release_invoice_links``.
"""

import uuid
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit
from app.core.deps import get_current_user, require_business_org, require_role
from app.core.errors import ConflictError, InvalidStateError, NotFoundError
from app.db.base import utcnow
from app.db.models.catalog import SeriesDocType, Tax
from app.db.models.contacts import Contact
from app.db.models.invoicing import Invoice, InvoiceKind
from app.db.models.payroll import Employee
from app.db.models.projects import (
    MilestoneStatus,
    Project,
    ProjectMilestone,
    ProjectTask,
    TimeEntry,
    TimeEntryStatus,
)
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.modules.invoicing.router import InvoiceOut, LineIn, _apply_lines, _load
from app.modules.invoicing.service import default_series_id
from app.modules.projects.service import load_project

router = APIRouter(prefix="/projects", tags=["projects"],
                   dependencies=[Depends(require_business_org)])

accountant = require_role(UserRole.accountant)

GroupBy = Literal["task", "employee", "service", "single"]

TWO_PLACES = Decimal("0.01")
FOUR_PLACES = Decimal("0.0001")


class BillingSelectionIn(BaseModel):
    """Which hours to bill and how to lay them out as invoice lines."""

    date_from: date | None = None
    date_to: date | None = None
    entry_ids: list[uuid.UUID] | None = None   # explicit selection wins over dates
    group_by: GroupBy = "task"
    service_id: uuid.UUID | None = None        # catalog item for the generated lines
    tax_id: uuid.UUID | None = None


class BillingInvoiceIn(BillingSelectionIn):
    contact_id: uuid.UUID | None = None        # defaults to the project's customer
    notes: str | None = None


class PreviewLineOut(BaseModel):
    description: str
    qty: Decimal
    unit_price: Decimal
    amount: Decimal
    rate_source: str
    entry_ids: list[uuid.UUID]


class UnbillableOut(BaseModel):
    entry_id: uuid.UUID
    entry_date: date
    minutes: int
    reason: str


class BillingPreviewOut(BaseModel):
    lines: list[PreviewLineOut]
    subtotal: Decimal
    entry_count: int
    unbillable: list[UnbillableOut]


class MilestoneIn(BaseModel):
    name: str
    description: str | None = None
    amount: Decimal = Decimal("0")
    due_date: date | None = None
    service_id: uuid.UUID | None = None
    tax_id: uuid.UUID | None = None


class MilestoneOut(MilestoneIn):
    id: uuid.UUID
    position: int
    status: MilestoneStatus
    invoice_id: uuid.UUID | None = None
    model_config = {"from_attributes": True}


class MilestoneInvoiceIn(BaseModel):
    milestone_ids: list[uuid.UUID]
    contact_id: uuid.UUID | None = None
    notes: str | None = None


def _round2(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


async def _selected_entries(
    db: AsyncSession, project: Project, body: BillingSelectionIn
) -> list[TimeEntry]:
    """Approved, billable, not-yet-invoiced hours of the project."""
    stmt = (
        select(TimeEntry)
        .where(
            TimeEntry.project_id == project.id,
            TimeEntry.billable.is_(True),
            TimeEntry.status == TimeEntryStatus.approved,
            TimeEntry.invoice_id.is_(None),
        )
        .order_by(TimeEntry.entry_date)
    )
    if body.entry_ids:
        stmt = stmt.where(TimeEntry.id.in_(body.entry_ids))
    else:
        if body.date_from is not None:
            stmt = stmt.where(TimeEntry.entry_date >= body.date_from)
        if body.date_to is not None:
            stmt = stmt.where(TimeEntry.entry_date <= body.date_to)
    return list((await db.execute(stmt)).scalars().all())


async def _group_key(
    db: AsyncSession, entry: TimeEntry, group_by: GroupBy
) -> tuple[str, str]:
    """(key, human label) for the grouping the caller asked for."""
    if group_by == "task":
        if entry.task_id is None:
            return "task:none", "Trabajos varios"
        task = await db.get(ProjectTask, entry.task_id)
        return f"task:{entry.task_id}", task.name if task else "Tarea"
    if group_by == "employee":
        employee = await db.get(Employee, entry.employee_id)
        return f"employee:{entry.employee_id}", employee.name if employee else "Equipo"
    # "service" and "single" both collapse into one line per rate
    return "all", "Horas de proyecto"


async def _build_lines(
    db: AsyncSession, project: Project, entries: list[TimeEntry], group_by: GroupBy
) -> tuple[list[PreviewLineOut], list[UnbillableOut]]:
    """Group hours into invoice lines. Within a group, entries billed at
    different rates become separate lines — a single line could not represent
    two prices without inventing an average."""
    unbillable: list[UnbillableOut] = []
    buckets: dict[tuple[str, Decimal], dict] = {}
    order: list[tuple[str, Decimal]] = []

    for entry in entries:
        if entry.hourly_rate is None:
            unbillable.append(UnbillableOut(
                entry_id=entry.id, entry_date=entry.entry_date, minutes=entry.minutes,
                reason="Sin tarifa: fíjala en la tarea, en el miembro o en el proyecto",
            ))
            continue
        key, label = await _group_key(db, entry, group_by)
        rate = Decimal(entry.hourly_rate)
        bucket_key = (key, rate)
        if bucket_key not in buckets:
            buckets[bucket_key] = {"label": label, "minutes": 0, "entry_ids": []}
            order.append(bucket_key)
        buckets[bucket_key]["minutes"] += entry.minutes
        buckets[bucket_key]["entry_ids"].append(entry.id)

    lines: list[PreviewLineOut] = []
    for bucket_key in order:
        key, rate = bucket_key
        bucket = buckets[bucket_key]
        qty = (Decimal(bucket["minutes"]) / 60).quantize(FOUR_PLACES, rounding=ROUND_HALF_UP)
        label = bucket["label"]
        description = f"{project.name} — {label}" if key != "all" else f"{project.name} — horas"
        lines.append(PreviewLineOut(
            description=description, qty=qty, unit_price=rate,
            amount=_round2(qty * rate), rate_source="snapshot",
            entry_ids=bucket["entry_ids"],
        ))
    return lines, unbillable


async def _resolve_tax_id(
    db: AsyncSession, contact: Contact, explicit: uuid.UUID | None
) -> uuid.UUID | None:
    """Which tax the generated lines carry.

    Hours are not catalog items, so ``compute_line`` has no service to inherit
    a tax from: without this the invoice would silently come out at 0 % IGI.
    Most specific first: what the caller asked for, then the customer's default,
    then the organization's default tax.
    """
    if explicit is not None:
        return explicit
    if contact.default_tax_id is not None:
        return contact.default_tax_id
    stmt = select(Tax.id).where(Tax.is_default.is_(True))
    return (await db.execute(stmt)).scalars().first()


async def _resolve_contact(
    db: AsyncSession, project: Project, contact_id: uuid.UUID | None
) -> Contact:
    target = contact_id or project.contact_id
    if target is None:
        raise InvalidStateError(
            "El proyecto no tiene cliente; indica uno para poder facturar"
        )
    contact = await db.get(Contact, target)
    if contact is None:
        raise NotFoundError("Contact not found")
    return contact


# --- Milestones ------------------------------------------------------------


async def _load_milestone(
    db: AsyncSession, project_id: uuid.UUID, milestone_id: uuid.UUID
) -> ProjectMilestone:
    milestone = await db.get(ProjectMilestone, milestone_id)
    if milestone is None or milestone.project_id != project_id:
        raise NotFoundError("Milestone not found")
    return milestone


@router.get("/{project_id}/milestones", response_model=list[MilestoneOut])
async def list_milestones(
    project_id: uuid.UUID, _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await load_project(db, project_id)
    return [MilestoneOut.model_validate(m) for m in project.milestones]


@router.post("/{project_id}/milestones", response_model=MilestoneOut, status_code=201)
async def create_milestone(
    project_id: uuid.UUID, body: MilestoneIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    project = await load_project(db, project_id)
    position = max((m.position for m in project.milestones), default=-1) + 1
    milestone = ProjectMilestone(project_id=project.id, position=position, **body.model_dump())
    db.add(milestone)
    await db.flush()
    await audit(db, user_id=user.id, entity="project_milestone", entity_id=milestone.id,
                action="create", after={"project_id": str(project.id), "name": milestone.name,
                                        "amount": str(milestone.amount)})
    await db.commit()
    return MilestoneOut.model_validate(milestone)


@router.put("/{project_id}/milestones/{milestone_id}", response_model=MilestoneOut)
async def update_milestone(
    project_id: uuid.UUID, milestone_id: uuid.UUID, body: MilestoneIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    milestone = await _load_milestone(db, project_id, milestone_id)
    if milestone.status != MilestoneStatus.pending:
        raise InvalidStateError("Un hito ya facturado no se puede editar")
    before = {"name": milestone.name, "amount": str(milestone.amount)}
    for field, value in body.model_dump().items():
        setattr(milestone, field, value)
    await audit(db, user_id=user.id, entity="project_milestone", entity_id=milestone.id,
                action="update", before=before,
                after={"name": milestone.name, "amount": str(milestone.amount)})
    await db.commit()
    return MilestoneOut.model_validate(milestone)


@router.delete("/{project_id}/milestones/{milestone_id}", status_code=204)
async def delete_milestone(
    project_id: uuid.UUID, milestone_id: uuid.UUID,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    milestone = await _load_milestone(db, project_id, milestone_id)
    if milestone.status != MilestoneStatus.pending:
        raise InvalidStateError("Un hito ya facturado no se puede borrar")
    deleted_id, name = milestone.id, milestone.name
    await db.delete(milestone)
    await audit(db, user_id=user.id, entity="project_milestone", entity_id=deleted_id,
                action="delete", before={"name": name})
    await db.commit()


# --- Billing ---------------------------------------------------------------


@router.post("/{project_id}/billing/preview", response_model=BillingPreviewOut)
async def preview_billing(
    project_id: uuid.UUID, body: BillingSelectionIn,
    _: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    """What an invoice for these hours would look like. Writes nothing."""
    project = await load_project(db, project_id)
    entries = await _selected_entries(db, project, body)
    lines, unbillable = await _build_lines(db, project, entries, body.group_by)
    return BillingPreviewOut(
        lines=lines,
        subtotal=_round2(sum((line.amount for line in lines), Decimal("0"))),
        entry_count=len(entries) - len(unbillable),
        unbillable=unbillable,
    )


@router.post("/{project_id}/billing/invoice", response_model=InvoiceOut, status_code=201)
async def invoice_hours(
    project_id: uuid.UUID, body: BillingInvoiceIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    """Bill the selected hours as a draft invoice.

    The selection is recomputed server-side: the amounts the client saw in the
    preview are never trusted.
    """
    project = await load_project(db, project_id)
    contact = await _resolve_contact(db, project, body.contact_id)
    entries = await _selected_entries(db, project, body)
    if not entries:
        raise InvalidStateError("No hay horas aprobadas pendientes de facturar")

    lines, unbillable = await _build_lines(db, project, entries, body.group_by)
    if unbillable:
        raise InvalidStateError(
            f"{len(unbillable)} imputaciones no tienen tarifa; corrígelas o exclúyelas"
        )

    # The draft carries the default invoice series so it is ready to issue; the
    # number itself is only reserved by issue_invoice, as everywhere else.
    invoice = Invoice(
        kind=InvoiceKind.invoice, contact_id=contact.id, currency=project.currency,
        series_id=await default_series_id(db, SeriesDocType.invoice),
        project_id=project.id, notes=body.notes, created_by=user.id, lines=[],
    )
    tax_id = await _resolve_tax_id(db, contact, body.tax_id)
    await _apply_lines(db, invoice, [
        LineIn(description=line.description, qty=line.qty, unit_price=line.unit_price,
               service_id=body.service_id, tax_id=tax_id)
        for line in lines
    ])
    db.add(invoice)
    await db.flush()

    # Optimistic guard instead of SELECT ... FOR UPDATE: SQLite ignores row locks,
    # so a lock here would be untested fiction. A concurrent request stamps the
    # rows first, this UPDATE then matches fewer than expected and we bail out.
    billed_ids = [entry_id for line in lines for entry_id in line.entry_ids]
    result = await db.execute(
        update(TimeEntry)
        .where(
            TimeEntry.id.in_(billed_ids),
            TimeEntry.status == TimeEntryStatus.approved,
            TimeEntry.invoice_id.is_(None),
        )
        .values(status=TimeEntryStatus.invoiced, invoice_id=invoice.id, invoiced_at=utcnow())
    )
    if result.rowcount != len(billed_ids):
        await db.rollback()
        raise ConflictError("Alguna de esas horas acaba de facturarse; vuelve a intentarlo")

    await audit(db, user_id=user.id, entity="project", entity_id=project.id,
                action="invoice_hours", after={"invoice_id": str(invoice.id),
                                               "entries": len(billed_ids)})
    await audit(db, user_id=user.id, entity="invoice", entity_id=invoice.id, action="create",
                after={"project_id": str(project.id)})
    await db.commit()
    return await _load(db, invoice.id)


@router.post("/{project_id}/billing/milestone-invoice", response_model=InvoiceOut,
             status_code=201)
async def invoice_milestones(
    project_id: uuid.UUID, body: MilestoneInvoiceIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    """Bill fixed-price milestones: one draft invoice, one line per milestone."""
    project = await load_project(db, project_id)
    contact = await _resolve_contact(db, project, body.contact_id)
    if not body.milestone_ids:
        raise InvalidStateError("Elige al menos un hito")

    stmt = (
        select(ProjectMilestone)
        .where(
            ProjectMilestone.project_id == project.id,
            ProjectMilestone.id.in_(body.milestone_ids),
            ProjectMilestone.status == MilestoneStatus.pending,
        )
        .order_by(ProjectMilestone.position)
    )
    milestones = list((await db.execute(stmt)).scalars().all())
    if len(milestones) != len(set(body.milestone_ids)):
        raise ConflictError("Algún hito ya está facturado o no existe")

    # The draft carries the default invoice series so it is ready to issue; the
    # number itself is only reserved by issue_invoice, as everywhere else.
    invoice = Invoice(
        kind=InvoiceKind.invoice, contact_id=contact.id, currency=project.currency,
        series_id=await default_series_id(db, SeriesDocType.invoice),
        project_id=project.id, notes=body.notes, created_by=user.id, lines=[],
    )
    fallback_tax_id = await _resolve_tax_id(db, contact, None)
    await _apply_lines(db, invoice, [
        LineIn(description=f"{project.name} — {milestone.name}", qty=Decimal("1"),
               unit_price=Decimal(milestone.amount), service_id=milestone.service_id,
               tax_id=milestone.tax_id or fallback_tax_id)
        for milestone in milestones
    ])
    db.add(invoice)
    await db.flush()

    result = await db.execute(
        update(ProjectMilestone)
        .where(
            ProjectMilestone.id.in_([m.id for m in milestones]),
            ProjectMilestone.status == MilestoneStatus.pending,
            ProjectMilestone.invoice_id.is_(None),
        )
        .values(status=MilestoneStatus.invoiced, invoice_id=invoice.id, invoiced_at=utcnow())
    )
    if result.rowcount != len(milestones):
        await db.rollback()
        raise ConflictError("Alguno de esos hitos acaba de facturarse; vuelve a intentarlo")

    await audit(db, user_id=user.id, entity="project", entity_id=project.id,
                action="invoice_milestones", after={"invoice_id": str(invoice.id),
                                                    "milestones": len(milestones)})
    await db.commit()
    return await _load(db, invoice.id)
