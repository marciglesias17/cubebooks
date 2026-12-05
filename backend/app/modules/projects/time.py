"""Time tracking: logged hours, the running timer, and approval.

An entry carries snapshots of the billing rate and the hourly cost. They are
re-resolved on every save while the entry is still draft and frozen on approval,
so a later raise never rewrites what was already billed or reported.
"""

import uuid
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit
from app.core.deps import get_current_user, require_business_org, require_role
from app.core.errors import (
    ConflictError,
    InvalidStateError,
    NotFoundError,
    PermissionDeniedError,
)
from app.db.base import utcnow
from app.db.models.payroll import Employee
from app.db.models.projects import (
    Project,
    ProjectTask,
    TimeEntry,
    TimeEntryStatus,
)
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.modules.projects.service import (
    employee_hourly_cost,
    load_project,
    load_task,
    resolve_rate,
)

router = APIRouter(prefix="/projects", tags=["projects"],
                   dependencies=[Depends(require_business_org)])

accountant = require_role(UserRole.accountant)

# Statuses whose snapshots are still allowed to move
_MUTABLE = (TimeEntryStatus.running, TimeEntryStatus.draft)


class TimeEntryIn(BaseModel):
    project_id: uuid.UUID
    task_id: uuid.UUID | None = None
    employee_id: uuid.UUID | None = None  # defaults to the caller's own employee
    entry_date: date
    hours: Decimal = Field(ge=0)
    description: str | None = None
    billable: bool = True
    # One-off price for this entry. Omit the field to leave whatever the entry
    # already had; send null to go back to the task/member/project hierarchy.
    hourly_rate: Decimal | None = Field(default=None, ge=0)


class TimeEntryOut(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    project_name: str | None = None
    task_id: uuid.UUID | None = None
    task_name: str | None = None
    employee_id: uuid.UUID
    employee_name: str | None = None
    entry_date: date
    minutes: int
    hours: Decimal
    description: str | None = None
    billable: bool
    status: TimeEntryStatus
    started_at: datetime | None = None
    hourly_rate: Decimal | None = None
    manual_hourly_rate: Decimal | None = None
    rate_source: str = "project"
    hourly_cost: Decimal | None = None
    invoice_id: uuid.UUID | None = None


class TimerStartIn(BaseModel):
    project_id: uuid.UUID
    task_id: uuid.UUID | None = None
    description: str | None = None


class ApproveIn(BaseModel):
    entry_ids: list[uuid.UUID]


class MyEmployeeOut(BaseModel):
    employee_id: uuid.UUID | None = None
    employee_name: str | None = None


def _minutes_from_hours(hours: Decimal) -> int:
    """Whole minutes: the column is an integer so 0.1 h can never drift."""
    return int((Decimal(hours) * 60).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _hours(minutes: int) -> Decimal:
    return (Decimal(minutes) / 60).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


async def _my_employee(db: AsyncSession, user: User) -> Employee | None:
    stmt = select(Employee).where(Employee.user_id == user.id)
    return (await db.execute(stmt)).scalars().first()


def _is_bookkeeper(user: User) -> bool:
    """`org_role` is stamped on the user by `get_current_user`, which does not
    run when a handler is called in-process (the MCP path). Missing means the
    caller could not be placed in the organization, so fail closed."""
    return getattr(user, "org_role", None) in (UserRole.accountant, UserRole.admin)


async def _resolve_employee(
    db: AsyncSession, user: User, employee_id: uuid.UUID | None
) -> Employee:
    """Whose hours these are. Anyone logs their own; charging time to somebody
    else is a bookkeeping act and needs the accountant role."""
    mine = await _my_employee(db, user)
    if employee_id is None or (mine is not None and employee_id == mine.id):
        if mine is None:
            raise InvalidStateError(
                "Tu usuario no está enlazado a ningún empleado; enlázalo en su ficha"
            )
        return mine
    if not _is_bookkeeper(user):
        raise PermissionDeniedError("Solo puedes imputar horas a tu propio empleado")
    employee = await db.get(Employee, employee_id)
    if employee is None:
        raise NotFoundError("Employee not found")
    return employee


async def _out(db: AsyncSession, entry: TimeEntry) -> TimeEntryOut:
    project = await db.get(Project, entry.project_id)
    employee = await db.get(Employee, entry.employee_id)
    task = await db.get(ProjectTask, entry.task_id) if entry.task_id else None
    return TimeEntryOut(
        id=entry.id, project_id=entry.project_id,
        project_name=project.name if project else None,
        task_id=entry.task_id, task_name=task.name if task else None,
        employee_id=entry.employee_id,
        employee_name=employee.name if employee else None,
        entry_date=entry.entry_date, minutes=entry.minutes, hours=_hours(entry.minutes),
        description=entry.description, billable=entry.billable, status=entry.status,
        started_at=entry.started_at, hourly_rate=entry.hourly_rate,
        manual_hourly_rate=entry.manual_hourly_rate,
        rate_source="manual" if entry.manual_hourly_rate is not None else "inherited",
        hourly_cost=entry.hourly_cost, invoice_id=entry.invoice_id,
    )


async def _refresh_snapshots(db: AsyncSession, entry: TimeEntry) -> None:
    """Re-resolve rate and cost. Only ever called while the entry is mutable.

    A price typed on the entry beats the hierarchy; without one the snapshot
    keeps following the task, the member and the project.
    """
    project = await load_project(db, entry.project_id)
    task = await db.get(ProjectTask, entry.task_id) if entry.task_id else None
    if entry.manual_hourly_rate is not None:
        entry.hourly_rate = entry.manual_hourly_rate
    else:
        rate, _source = await resolve_rate(db, project, task, entry.employee_id)
        entry.hourly_rate = rate
    entry.hourly_cost = await employee_hourly_cost(db, project.id, entry.employee_id)


async def _load_entry(db: AsyncSession, entry_id: uuid.UUID) -> TimeEntry:
    entry = await db.get(TimeEntry, entry_id)
    if entry is None:
        raise NotFoundError("Time entry not found")
    return entry


async def _assert_may_edit(db: AsyncSession, user: User, entry: TimeEntry) -> None:
    """Invoiced hours are frozen for everyone; approved ones only bend for a
    bookkeeper; drafts belong to whoever they were logged for."""
    if entry.status == TimeEntryStatus.invoiced:
        raise InvalidStateError("Las horas ya facturadas no se pueden modificar")
    if _is_bookkeeper(user):
        return
    if entry.status == TimeEntryStatus.approved:
        raise PermissionDeniedError("Las horas aprobadas solo las edita un contable")
    mine = await _my_employee(db, user)
    if mine is None or mine.id != entry.employee_id:
        raise PermissionDeniedError("Solo puedes editar tus propias horas")


# --- Listing ---------------------------------------------------------------


@router.get("/time/me", response_model=MyEmployeeOut)
async def my_employee(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Which employee the logged-in user is, so the timesheet can default to it."""
    employee = await _my_employee(db, user)
    return MyEmployeeOut(
        employee_id=employee.id if employee else None,
        employee_name=employee.name if employee else None,
    )


@router.get("/time/entries", response_model=list[TimeEntryOut])
async def list_time_entries(
    date_from: date | None = None,
    date_to: date | None = None,
    project_id: uuid.UUID | None = None,
    employee_id: uuid.UUID | None = None,
    status: TimeEntryStatus | None = None,
    billable: bool | None = None,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Cross-project listing that backs both the weekly grid and the project's
    hours tab."""
    stmt = select(TimeEntry).order_by(TimeEntry.entry_date.desc(), TimeEntry.created_at.desc())
    if date_from is not None:
        stmt = stmt.where(TimeEntry.entry_date >= date_from)
    if date_to is not None:
        stmt = stmt.where(TimeEntry.entry_date <= date_to)
    if project_id is not None:
        stmt = stmt.where(TimeEntry.project_id == project_id)
    if employee_id is not None:
        stmt = stmt.where(TimeEntry.employee_id == employee_id)
    if status is not None:
        stmt = stmt.where(TimeEntry.status == status)
    if billable is not None:
        stmt = stmt.where(TimeEntry.billable == billable)
    entries = (await db.execute(stmt)).scalars().all()
    return [await _out(db, entry) for entry in entries]


# --- CRUD ------------------------------------------------------------------


@router.post("/time/entries", response_model=TimeEntryOut, status_code=201)
async def create_time_entry(
    body: TimeEntryIn, user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await load_project(db, body.project_id)
    employee = await _resolve_employee(db, user, body.employee_id)
    if body.task_id is not None:
        await load_task(db, project.id, body.task_id)

    entry = TimeEntry(
        project_id=project.id, task_id=body.task_id, employee_id=employee.id,
        created_by=user.id, entry_date=body.entry_date,
        minutes=_minutes_from_hours(body.hours), description=body.description,
        billable=body.billable, status=TimeEntryStatus.draft,
        manual_hourly_rate=body.hourly_rate,
    )
    await _refresh_snapshots(db, entry)
    db.add(entry)
    await db.flush()
    await audit(db, user_id=user.id, entity="time_entry", entity_id=entry.id, action="create",
                after={"project_id": str(project.id), "minutes": entry.minutes})
    await db.commit()
    return await _out(db, entry)


@router.put("/time/entries/{entry_id}", response_model=TimeEntryOut)
async def update_time_entry(
    entry_id: uuid.UUID, body: TimeEntryIn,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    entry = await _load_entry(db, entry_id)
    await _assert_may_edit(db, user, entry)
    project = await load_project(db, body.project_id)
    employee = await _resolve_employee(db, user, body.employee_id or entry.employee_id)
    if body.task_id is not None:
        await load_task(db, project.id, body.task_id)

    before = {"minutes": entry.minutes, "entry_date": str(entry.entry_date)}
    entry.project_id = project.id
    entry.task_id = body.task_id
    entry.employee_id = employee.id
    entry.entry_date = body.entry_date
    entry.minutes = _minutes_from_hours(body.hours)
    entry.description = body.description
    entry.billable = body.billable
    # Only a request that actually carries the field touches the override, so a
    # partial save (the weekly grid sends no price) cannot wipe a typed-in rate.
    if "hourly_rate" in body.model_fields_set:
        entry.manual_hourly_rate = body.hourly_rate
    # Approved entries keep their frozen snapshots even when edited
    if entry.status in _MUTABLE:
        await _refresh_snapshots(db, entry)
    await audit(db, user_id=user.id, entity="time_entry", entity_id=entry.id, action="update",
                before=before, after={"minutes": entry.minutes,
                                      "entry_date": str(entry.entry_date)})
    await db.commit()
    return await _out(db, entry)


@router.delete("/time/entries/{entry_id}", status_code=204)
async def delete_time_entry(
    entry_id: uuid.UUID, user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    entry = await _load_entry(db, entry_id)
    await _assert_may_edit(db, user, entry)
    deleted_id, minutes = entry.id, entry.minutes
    await db.delete(entry)
    await audit(db, user_id=user.id, entity="time_entry", entity_id=deleted_id,
                action="delete", before={"minutes": minutes})
    await db.commit()


@router.post("/time/entries/approve", response_model=list[TimeEntryOut])
async def approve_time_entries(
    body: ApproveIn, user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    """Freeze rate and cost and make the hours billable. The guard is optimistic
    (a plain UPDATE ... WHERE status='draft'), because SQLite ignores FOR UPDATE
    and the tests would never catch a lock that is not really there."""
    if not body.entry_ids:
        raise InvalidStateError("No hay horas que aprobar")
    stmt = select(TimeEntry).where(
        TimeEntry.id.in_(body.entry_ids), TimeEntry.status == TimeEntryStatus.draft
    )
    entries = list((await db.execute(stmt)).scalars().all())
    if len(entries) != len(set(body.entry_ids)):
        raise ConflictError("Alguna de las horas ya no está en borrador")

    for entry in entries:
        await _refresh_snapshots(db, entry)
        entry.status = TimeEntryStatus.approved
    await audit(db, user_id=user.id, entity="time_entry", entity_id=None, action="approve",
                after={"count": len(entries)})
    await db.commit()
    return [await _out(db, entry) for entry in entries]


# --- Timer -----------------------------------------------------------------


async def _running_entry(db: AsyncSession, employee_id: uuid.UUID) -> TimeEntry | None:
    stmt = select(TimeEntry).where(
        TimeEntry.employee_id == employee_id, TimeEntry.status == TimeEntryStatus.running
    )
    return (await db.execute(stmt)).scalars().first()


@router.get("/timer/current", response_model=TimeEntryOut | None)
async def current_timer(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    employee = await _my_employee(db, user)
    if employee is None:
        return None
    entry = await _running_entry(db, employee.id)
    return await _out(db, entry) if entry else None


@router.post("/timer/start", response_model=TimeEntryOut, status_code=201)
async def start_timer(
    body: TimerStartIn, user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """A running timer is a time entry with status=running, so an abandoned one
    stays visible instead of vanishing. One per employee."""
    project = await load_project(db, body.project_id)
    employee = await _resolve_employee(db, user, None)
    if await _running_entry(db, employee.id) is not None:
        raise ConflictError("Ya tienes un temporizador en marcha")
    if body.task_id is not None:
        await load_task(db, project.id, body.task_id)

    now = utcnow()
    entry = TimeEntry(
        project_id=project.id, task_id=body.task_id, employee_id=employee.id,
        created_by=user.id, entry_date=now.date(), minutes=0,
        description=body.description, billable=True,
        status=TimeEntryStatus.running, started_at=now,
    )
    await _refresh_snapshots(db, entry)
    db.add(entry)
    await db.flush()
    await audit(db, user_id=user.id, entity="time_entry", entity_id=entry.id,
                action="timer_start", after={"project_id": str(project.id)})
    await db.commit()
    return await _out(db, entry)


@router.post("/timer/stop", response_model=TimeEntryOut)
async def stop_timer(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    employee = await _resolve_employee(db, user, None)
    entry = await _running_entry(db, employee.id)
    if entry is None:
        raise InvalidStateError("No hay ningún temporizador en marcha")
    elapsed = utcnow() - (entry.started_at or utcnow())
    # Anything under a minute still counts as one: a zero-minute entry looks
    # like a bug to whoever reviews the timesheet.
    entry.minutes = max(1, round(elapsed.total_seconds() / 60))
    entry.status = TimeEntryStatus.draft
    entry.started_at = None
    await audit(db, user_id=user.id, entity="time_entry", entity_id=entry.id,
                action="timer_stop", after={"minutes": entry.minutes})
    await db.commit()
    return await _out(db, entry)


# Kept out of the generic update path: a plain UPDATE would have to guess
# whether the caller meant to move an already-invoiced entry.
@router.get("/{project_id}/time-entries", response_model=list[TimeEntryOut])
async def list_project_time_entries(
    project_id: uuid.UUID,
    date_from: date | None = None,
    date_to: date | None = None,
    status: TimeEntryStatus | None = None,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await load_project(db, project_id)
    stmt = (
        select(TimeEntry)
        .where(TimeEntry.project_id == project_id)
        .order_by(TimeEntry.entry_date.desc(), TimeEntry.created_at.desc())
    )
    if date_from is not None:
        stmt = stmt.where(TimeEntry.entry_date >= date_from)
    if date_to is not None:
        stmt = stmt.where(TimeEntry.entry_date <= date_to)
    if status is not None:
        stmt = stmt.where(TimeEntry.status == status)
    return [await _out(db, entry) for entry in (await db.execute(stmt)).scalars().all()]
