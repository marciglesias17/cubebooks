"""Project domain helpers shared by the router, the billing engine and reports."""

import uuid
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import NotFoundError
from app.core.settings_service import ProjectsSettings, get_setting
from app.db.base import utcnow
from app.db.models.payroll import Employee
from app.db.models.projects import (
    Project,
    ProjectMember,
    ProjectStage,
    ProjectTask,
)

FOUR_PLACES = Decimal("0.0001")


def _round4(value: Decimal) -> Decimal:
    return value.quantize(FOUR_PLACES, rounding=ROUND_HALF_UP)

# Seeded on every new project so the kanban is usable straight away. The last
# one carries is_done, which is what stamps a task's completed_at.
DEFAULT_STAGES: tuple[tuple[str, bool], ...] = (
    ("Pendiente", False),
    ("En curso", False),
    ("Hecho", True),
)


async def load_project(db: AsyncSession, project_id: uuid.UUID) -> Project:
    """Fetch a project with its collections. Cross-organization ids resolve to
    None through the tenancy listener and surface as 404."""
    stmt = (
        select(Project)
        .where(Project.id == project_id)
        .options(
            selectinload(Project.stages),
            selectinload(Project.members),
            selectinload(Project.milestones),
        )
    )
    project = (await db.execute(stmt)).scalar_one_or_none()
    if project is None:
        raise NotFoundError("Project not found")
    return project


def seed_default_stages(project: Project) -> None:
    project.stages = [
        ProjectStage(name=name, position=position, is_done=is_done)
        for position, (name, is_done) in enumerate(DEFAULT_STAGES)
    ]


async def load_task(db: AsyncSession, project_id: uuid.UUID, task_id: uuid.UUID) -> ProjectTask:
    task = await db.get(ProjectTask, task_id)
    if task is None or task.project_id != project_id:
        raise NotFoundError("Task not found")
    return task


async def load_stage(db: AsyncSession, project_id: uuid.UUID, stage_id: uuid.UUID) -> ProjectStage:
    stage = await db.get(ProjectStage, stage_id)
    if stage is None or stage.project_id != project_id:
        raise NotFoundError("Stage not found")
    return stage


def apply_stage_completion(task: ProjectTask, stage: ProjectStage | None) -> None:
    """The stage IS the state: landing on a done column stamps completed_at,
    leaving it clears it again."""
    if stage is not None and stage.is_done:
        if task.completed_at is None:
            task.completed_at = utcnow()
    else:
        task.completed_at = None


async def next_task_position(db: AsyncSession, project_id: uuid.UUID,
                             stage_id: uuid.UUID | None) -> int:
    stmt = select(ProjectTask.position).where(
        ProjectTask.project_id == project_id, ProjectTask.stage_id == stage_id
    )
    positions = list((await db.execute(stmt)).scalars().all())
    return max(positions) + 1 if positions else 0


async def _member(
    db: AsyncSession, project_id: uuid.UUID, employee_id: uuid.UUID
) -> ProjectMember | None:
    stmt = select(ProjectMember).where(
        ProjectMember.project_id == project_id, ProjectMember.employee_id == employee_id
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def resolve_rate(
    db: AsyncSession, project: Project, task: ProjectTask | None, employee_id: uuid.UUID
) -> tuple[Decimal | None, str]:
    """Billing rate for one hour of this person on this work, most specific
    first: the task overrides the person, who overrides the project. Returns the
    source too, so the billing preview can explain where the number came from.
    """
    if task is not None and task.hourly_rate is not None:
        return _round4(Decimal(task.hourly_rate)), "task"
    member = await _member(db, project.id, employee_id)
    if member is not None and member.hourly_rate is not None:
        return _round4(Decimal(member.hourly_rate)), "member"
    if project.hourly_rate is not None:
        return _round4(Decimal(project.hourly_rate)), "project"
    return None, "unresolved"


async def employee_hourly_cost(
    db: AsyncSession, project_id: uuid.UUID, employee_id: uuid.UUID
) -> Decimal | None:
    """What one hour of this person costs the company, most specific first:
    the project override, then the employee override, then derived from payroll
    (gross plus employer CASS, spread over the configured annual hours)."""
    member = await _member(db, project_id, employee_id)
    if member is not None and member.hourly_cost is not None:
        return _round4(Decimal(member.hourly_cost))
    employee = await db.get(Employee, employee_id)
    if employee is None:
        return None
    if employee.hourly_cost is not None:
        return _round4(Decimal(employee.hourly_cost))
    if not employee.gross_monthly:
        return None
    settings = await get_setting(db, "projects")
    assert isinstance(settings, ProjectsSettings)
    employer = Decimal("1") + Decimal(employee.cass_employer_pct) / 100
    annual = Decimal(employee.gross_monthly) * 12 * employer
    return _round4(annual / Decimal(settings.annual_hours))


async def release_invoice_links(db: AsyncSession, invoice_id: uuid.UUID) -> None:
    """Hand the hours and milestones of a scrapped invoice back to billing.

    Called from the invoicing module when a draft is deleted or an issued
    invoice is voided. A credit note deliberately does NOT release anything: the
    work was billed, and the correction is an accounting matter.
    """
    from app.db.models.projects import MilestoneStatus, ProjectMilestone, TimeEntry, TimeEntryStatus

    await db.execute(
        TimeEntry.__table__.update()
        .where(TimeEntry.invoice_id == invoice_id)
        .values(status=TimeEntryStatus.approved, invoice_id=None, invoiced_at=None)
    )
    await db.execute(
        ProjectMilestone.__table__.update()
        .where(ProjectMilestone.invoice_id == invoice_id)
        .values(status=MilestoneStatus.pending, invoice_id=None, invoiced_at=None)
    )
