"""Projects: CRUD, kanban stages and tasks, and the team assigned to each one.

Time tracking, billing and profitability live in sibling modules and hang off
these same tables.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit
from app.core.deps import get_current_user, require_business_org, require_role
from app.core.errors import ConflictError, InvalidStateError, NotFoundError
from app.db.base import utcnow
from app.db.models.contacts import Contact
from app.db.models.invoicing import Invoice
from app.db.models.payroll import Employee
from app.db.models.projects import (
    Project,
    ProjectBillingMode,
    ProjectMember,
    ProjectStage,
    ProjectStatus,
    ProjectTask,
    TimeEntry,
)
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.modules.projects.service import (
    apply_stage_completion,
    load_project,
    load_stage,
    load_task,
    next_task_position,
    seed_default_stages,
)

router = APIRouter(prefix="/projects", tags=["projects"],
                   dependencies=[Depends(require_business_org)])

accountant = require_role(UserRole.accountant)


class ProjectIn(BaseModel):
    code: str | None = None
    name: str
    description: str | None = None
    contact_id: uuid.UUID | None = None
    status: ProjectStatus = ProjectStatus.active
    billing_mode: ProjectBillingMode = ProjectBillingMode.hourly
    currency: str = "EUR"
    hourly_rate: Decimal | None = Field(default=None, ge=0)
    budget_amount: Decimal | None = Field(default=None, ge=0)
    budget_hours: Decimal | None = Field(default=None, ge=0)
    start_date: date | None = None
    due_date: date | None = None
    notes: str | None = None


class ProjectOut(ProjectIn):
    id: uuid.UUID
    completed_at: datetime | None = None
    model_config = {"from_attributes": True}


class ProjectListItemOut(ProjectOut):
    contact_name: str | None = None
    hours_logged: Decimal = Decimal("0")
    open_tasks: int = 0


class StageIn(BaseModel):
    name: str
    is_done: bool = False


class StageOut(StageIn):
    id: uuid.UUID
    position: int
    model_config = {"from_attributes": True}


class StageReorderIn(BaseModel):
    stage_ids: list[uuid.UUID]


class TaskIn(BaseModel):
    name: str
    description: str | None = None
    stage_id: uuid.UUID | None = None
    assignee_employee_id: uuid.UUID | None = None
    estimate_hours: Decimal | None = Field(default=None, ge=0)
    due_date: date | None = None
    billable: bool = True
    hourly_rate: Decimal | None = Field(default=None, ge=0)


class TaskOut(TaskIn):
    id: uuid.UUID
    position: int
    completed_at: datetime | None = None
    model_config = {"from_attributes": True}


class TaskMoveIn(BaseModel):
    stage_id: uuid.UUID | None = None
    position: int = Field(default=0, ge=0)


class MemberIn(BaseModel):
    employee_id: uuid.UUID
    role: str | None = None
    hourly_rate: Decimal | None = Field(default=None, ge=0)
    hourly_cost: Decimal | None = Field(default=None, ge=0)


class MemberOut(MemberIn):
    id: uuid.UUID
    employee_name: str | None = None
    model_config = {"from_attributes": True}


class ProjectDetailOut(ProjectOut):
    contact_name: str | None = None
    stages: list[StageOut] = []
    members: list[MemberOut] = []


async def _assert_code_free(
    db: AsyncSession, code: str | None, exclude_id: uuid.UUID | None = None
) -> None:
    if not code:
        return
    stmt = select(Project.id).where(Project.code == code)
    if exclude_id is not None:
        stmt = stmt.where(Project.id != exclude_id)
    if (await db.execute(stmt)).scalar_one_or_none() is not None:
        raise ConflictError(f"Ya existe un proyecto con el código '{code}'")


async def _assert_contact_exists(db: AsyncSession, contact_id: uuid.UUID | None) -> None:
    if contact_id is None:
        return
    # Cross-organization ids resolve to None through the tenancy listener
    if await db.get(Contact, contact_id) is None:
        raise NotFoundError("Contact not found")


async def _contact_name(db: AsyncSession, contact_id: uuid.UUID | None) -> str | None:
    if contact_id is None:
        return None
    contact = await db.get(Contact, contact_id)
    return contact.legal_name if contact else None


async def _member_out(db: AsyncSession, member: ProjectMember) -> MemberOut:
    employee = await db.get(Employee, member.employee_id)
    return MemberOut(
        id=member.id, employee_id=member.employee_id, role=member.role,
        hourly_rate=member.hourly_rate, hourly_cost=member.hourly_cost,
        employee_name=employee.name if employee else None,
    )


async def _detail(db: AsyncSession, project: Project) -> ProjectDetailOut:
    out = ProjectDetailOut.model_validate(project)
    out.contact_name = await _contact_name(db, project.contact_id)
    out.stages = [StageOut.model_validate(stage) for stage in project.stages]
    out.members = [await _member_out(db, member) for member in project.members]
    return out


@router.get("", response_model=list[ProjectListItemOut])
async def list_projects(
    q: str | None = Query(default=None, description="search in name / code"),
    status: ProjectStatus | None = None,
    contact_id: uuid.UUID | None = None,
    include_archived: bool = False,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    stmt = (
        select(Project, Contact.legal_name)
        .outerjoin(Contact, Contact.id == Project.contact_id)
        .order_by(Project.created_at.desc())
    )
    if status is not None:
        stmt = stmt.where(Project.status == status)
    elif not include_archived:
        stmt = stmt.where(Project.status != ProjectStatus.archived)
    if contact_id is not None:
        stmt = stmt.where(Project.contact_id == contact_id)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Project.name.ilike(like), Project.code.ilike(like)))
    rows = (await db.execute(stmt)).all()

    # Two aggregates instead of a per-row query: the list is small but this is
    # the page that grows with the account.
    minutes_by_project = dict(
        (await db.execute(
            select(TimeEntry.project_id, func.sum(TimeEntry.minutes))
            .group_by(TimeEntry.project_id)
        )).all()
    )
    open_by_project = dict(
        (await db.execute(
            select(ProjectTask.project_id, func.count(ProjectTask.id))
            .where(ProjectTask.completed_at.is_(None))
            .group_by(ProjectTask.project_id)
        )).all()
    )

    items: list[ProjectListItemOut] = []
    for project, contact_name in rows:
        item = ProjectListItemOut.model_validate(project)
        item.contact_name = contact_name
        minutes = minutes_by_project.get(project.id) or 0
        item.hours_logged = (Decimal(minutes) / 60).quantize(Decimal("0.01"))
        item.open_tasks = open_by_project.get(project.id) or 0
        items.append(item)
    return items


@router.post("", response_model=ProjectDetailOut, status_code=201)
async def create_project(
    body: ProjectIn, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    await _assert_code_free(db, body.code)
    await _assert_contact_exists(db, body.contact_id)
    project = Project(**body.model_dump(), created_by=user.id)
    seed_default_stages(project)
    db.add(project)
    await db.flush()
    await audit(db, user_id=user.id, entity="project", entity_id=project.id, action="create",
                after={"name": project.name, "code": project.code})
    await db.commit()
    return await _detail(db, await load_project(db, project.id))


@router.get("/{project_id}", response_model=ProjectDetailOut)
async def get_project(
    project_id: uuid.UUID, _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _detail(db, await load_project(db, project_id))


@router.put("/{project_id}", response_model=ProjectDetailOut)
async def update_project(
    project_id: uuid.UUID, body: ProjectIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    project = await load_project(db, project_id)
    await _assert_code_free(db, body.code, exclude_id=project.id)
    await _assert_contact_exists(db, body.contact_id)
    before = {"name": project.name, "status": project.status.value,
              "hourly_rate": str(project.hourly_rate)}
    for field, value in body.model_dump().items():
        setattr(project, field, value)
    if project.status == ProjectStatus.completed and project.completed_at is None:
        project.completed_at = utcnow()
    elif project.status != ProjectStatus.completed:
        project.completed_at = None
    await audit(db, user_id=user.id, entity="project", entity_id=project.id, action="update",
                before=before, after={"name": project.name, "status": project.status.value,
                                      "hourly_rate": str(project.hourly_rate)})
    await db.commit()
    return await _detail(db, await load_project(db, project.id))


@router.post("/{project_id}/archive", response_model=ProjectDetailOut)
async def archive_project(
    project_id: uuid.UUID, user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    project = await load_project(db, project_id)
    project.status = ProjectStatus.archived
    await audit(db, user_id=user.id, entity="project", entity_id=project.id, action="archive")
    await db.commit()
    return await _detail(db, await load_project(db, project.id))


@router.post("/{project_id}/reactivate", response_model=ProjectDetailOut)
async def reactivate_project(
    project_id: uuid.UUID, user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    project = await load_project(db, project_id)
    project.status = ProjectStatus.active
    project.completed_at = None
    await audit(db, user_id=user.id, entity="project", entity_id=project.id, action="reactivate")
    await db.commit()
    return await _detail(db, await load_project(db, project.id))


@router.delete("/{project_id}", status_code=204)
async def delete_project(
    project_id: uuid.UUID, user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Only projects that left no accounting trace can disappear. Anything with
    billed hours or an invoice attached must be archived instead, or the
    documents would point at a project that no longer exists."""
    project = await load_project(db, project_id)
    billed = (await db.execute(
        select(func.count(TimeEntry.id))
        .where(TimeEntry.project_id == project.id, TimeEntry.invoice_id.is_not(None))
    )).scalar_one()
    invoiced = (await db.execute(
        select(func.count(Invoice.id)).where(Invoice.project_id == project.id)
    )).scalar_one()
    if billed or invoiced:
        raise InvalidStateError(
            "El proyecto ya tiene facturación asociada; archívalo en lugar de borrarlo"
        )
    name, deleted_id = project.name, project.id
    await db.execute(TimeEntry.__table__.delete().where(TimeEntry.project_id == project.id))
    await db.delete(project)
    await audit(db, user_id=user.id, entity="project", entity_id=deleted_id, action="delete",
                before={"name": name})
    await db.commit()


# --- Kanban stages ---------------------------------------------------------


@router.get("/{project_id}/stages", response_model=list[StageOut])
async def list_stages(
    project_id: uuid.UUID, _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await load_project(db, project_id)
    return [StageOut.model_validate(stage) for stage in project.stages]


@router.post("/{project_id}/stages", response_model=StageOut, status_code=201)
async def create_stage(
    project_id: uuid.UUID, body: StageIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    project = await load_project(db, project_id)
    position = max((stage.position for stage in project.stages), default=-1) + 1
    stage = ProjectStage(project_id=project.id, name=body.name,
                         is_done=body.is_done, position=position)
    db.add(stage)
    await db.flush()
    await audit(db, user_id=user.id, entity="project_stage", entity_id=stage.id,
                action="create", after={"project_id": str(project.id), "name": stage.name})
    await db.commit()
    return StageOut.model_validate(stage)


@router.put("/{project_id}/stages/{stage_id}", response_model=StageOut)
async def update_stage(
    project_id: uuid.UUID, stage_id: uuid.UUID, body: StageIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    stage = await load_stage(db, project_id, stage_id)
    before = {"name": stage.name, "is_done": stage.is_done}
    stage.name = body.name
    stage.is_done = body.is_done
    # Flipping is_done changes what "done" means for every task sitting here
    tasks = (await db.execute(
        select(ProjectTask).where(ProjectTask.stage_id == stage.id)
    )).scalars().all()
    for task in tasks:
        apply_stage_completion(task, stage)
    await audit(db, user_id=user.id, entity="project_stage", entity_id=stage.id,
                action="update", before=before, after={"name": stage.name, "is_done": stage.is_done})
    await db.commit()
    return StageOut.model_validate(stage)


@router.post("/{project_id}/stages/reorder", response_model=list[StageOut])
async def reorder_stages(
    project_id: uuid.UUID, body: StageReorderIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    project = await load_project(db, project_id)
    by_id = {stage.id: stage for stage in project.stages}
    if set(body.stage_ids) != set(by_id):
        raise InvalidStateError("El reorden debe incluir todas las columnas del proyecto")
    for position, stage_id in enumerate(body.stage_ids):
        by_id[stage_id].position = position
    await audit(db, user_id=user.id, entity="project", entity_id=project.id,
                action="reorder_stages")
    await db.commit()
    return [StageOut.model_validate(by_id[stage_id]) for stage_id in body.stage_ids]


@router.delete("/{project_id}/stages/{stage_id}", status_code=204)
async def delete_stage(
    project_id: uuid.UUID, stage_id: uuid.UUID,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    stage = await load_stage(db, project_id, stage_id)
    tasks = (await db.execute(
        select(func.count(ProjectTask.id)).where(ProjectTask.stage_id == stage.id)
    )).scalar_one()
    if tasks:
        raise ConflictError("La columna tiene tareas; muévelas antes de borrarla")
    await db.delete(stage)
    await audit(db, user_id=user.id, entity="project_stage", entity_id=stage.id,
                action="delete", before={"name": stage.name})
    await db.commit()


# --- Tasks -----------------------------------------------------------------


@router.get("/{project_id}/tasks", response_model=list[TaskOut])
async def list_tasks(
    project_id: uuid.UUID, stage_id: uuid.UUID | None = None,
    _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    await load_project(db, project_id)
    stmt = (
        select(ProjectTask)
        .where(ProjectTask.project_id == project_id)
        .order_by(ProjectTask.position)
    )
    if stage_id is not None:
        stmt = stmt.where(ProjectTask.stage_id == stage_id)
    return [TaskOut.model_validate(task) for task in (await db.execute(stmt)).scalars().all()]


@router.post("/{project_id}/tasks", response_model=TaskOut, status_code=201)
async def create_task(
    project_id: uuid.UUID, body: TaskIn,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    project = await load_project(db, project_id)
    stage = None
    if body.stage_id is not None:
        stage = await load_stage(db, project.id, body.stage_id)
    elif project.stages:
        stage = project.stages[0]
    if body.assignee_employee_id is not None and await db.get(
        Employee, body.assignee_employee_id
    ) is None:
        raise NotFoundError("Employee not found")

    task = ProjectTask(
        **{**body.model_dump(), "stage_id": stage.id if stage else None},
        project_id=project.id,
        position=await next_task_position(db, project.id, stage.id if stage else None),
    )
    apply_stage_completion(task, stage)
    db.add(task)
    await db.flush()
    await audit(db, user_id=user.id, entity="project_task", entity_id=task.id,
                action="create", after={"project_id": str(project.id), "name": task.name})
    await db.commit()
    return TaskOut.model_validate(task)


@router.put("/{project_id}/tasks/{task_id}", response_model=TaskOut)
async def update_task(
    project_id: uuid.UUID, task_id: uuid.UUID, body: TaskIn,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    task = await load_task(db, project_id, task_id)
    stage = None
    if body.stage_id is not None:
        stage = await load_stage(db, project_id, body.stage_id)
    if body.assignee_employee_id is not None and await db.get(
        Employee, body.assignee_employee_id
    ) is None:
        raise NotFoundError("Employee not found")
    before = {"name": task.name, "stage_id": str(task.stage_id)}
    for field, value in body.model_dump().items():
        setattr(task, field, value)
    apply_stage_completion(task, stage)
    await audit(db, user_id=user.id, entity="project_task", entity_id=task.id,
                action="update", before=before,
                after={"name": task.name, "stage_id": str(task.stage_id)})
    await db.commit()
    return TaskOut.model_validate(task)


@router.post("/{project_id}/tasks/{task_id}/move", response_model=TaskOut)
async def move_task(
    project_id: uuid.UUID, task_id: uuid.UUID, body: TaskMoveIn,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """Drag-and-drop landing point: the target stage decides both the task state
    and whether it counts as completed."""
    task = await load_task(db, project_id, task_id)
    stage = None
    if body.stage_id is not None:
        stage = await load_stage(db, project_id, body.stage_id)
    before = {"stage_id": str(task.stage_id), "position": task.position}
    task.stage_id = stage.id if stage else None
    task.position = body.position
    apply_stage_completion(task, stage)
    await audit(db, user_id=user.id, entity="project_task", entity_id=task.id,
                action="move", before=before,
                after={"stage_id": str(task.stage_id), "position": task.position})
    await db.commit()
    return TaskOut.model_validate(task)


@router.delete("/{project_id}/tasks/{task_id}", status_code=204)
async def delete_task(
    project_id: uuid.UUID, task_id: uuid.UUID,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    """Logged hours survive the task they were charged to: they keep the project
    and simply lose the task reference."""
    task = await load_task(db, project_id, task_id)
    await db.execute(
        TimeEntry.__table__.update()
        .where(TimeEntry.task_id == task.id)
        .values(task_id=None)
    )
    await db.delete(task)
    await audit(db, user_id=user.id, entity="project_task", entity_id=task.id,
                action="delete", before={"name": task.name})
    await db.commit()


# --- Team ------------------------------------------------------------------


@router.get("/{project_id}/members", response_model=list[MemberOut])
async def list_members(
    project_id: uuid.UUID, _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await load_project(db, project_id)
    return [await _member_out(db, member) for member in project.members]


@router.post("/{project_id}/members", response_model=MemberOut, status_code=201)
async def add_member(
    project_id: uuid.UUID, body: MemberIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    project = await load_project(db, project_id)
    if await db.get(Employee, body.employee_id) is None:
        raise NotFoundError("Employee not found")
    if any(member.employee_id == body.employee_id for member in project.members):
        raise ConflictError("El empleado ya forma parte del proyecto")
    member = ProjectMember(project_id=project.id, **body.model_dump())
    db.add(member)
    await db.flush()
    await audit(db, user_id=user.id, entity="project_member", entity_id=member.id,
                action="create", after={"project_id": str(project.id),
                                        "employee_id": str(member.employee_id)})
    await db.commit()
    return await _member_out(db, member)


@router.put("/{project_id}/members/{member_id}", response_model=MemberOut)
async def update_member(
    project_id: uuid.UUID, member_id: uuid.UUID, body: MemberIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    member = await db.get(ProjectMember, member_id)
    if member is None or member.project_id != project_id:
        raise NotFoundError("Member not found")
    if await db.get(Employee, body.employee_id) is None:
        raise NotFoundError("Employee not found")
    before = {"hourly_rate": str(member.hourly_rate), "hourly_cost": str(member.hourly_cost)}
    for field, value in body.model_dump().items():
        setattr(member, field, value)
    await audit(db, user_id=user.id, entity="project_member", entity_id=member.id,
                action="update", before=before,
                after={"hourly_rate": str(member.hourly_rate),
                       "hourly_cost": str(member.hourly_cost)})
    await db.commit()
    return await _member_out(db, member)


@router.delete("/{project_id}/members/{member_id}", status_code=204)
async def remove_member(
    project_id: uuid.UUID, member_id: uuid.UUID,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    member = await db.get(ProjectMember, member_id)
    if member is None or member.project_id != project_id:
        raise NotFoundError("Member not found")
    await db.delete(member)
    await audit(db, user_id=user.id, entity="project_member", entity_id=member.id,
                action="delete", before={"employee_id": str(member.employee_id)})
    await db.commit()
