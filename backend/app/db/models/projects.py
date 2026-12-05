"""Projects: kanban tasks, milestones, member rates and time tracking.

Two billing routes share these tables: approved time entries turn into invoice
lines (hours x rate) and fixed-price milestones invoice as a single line each.
Both mark their source rows as invoiced and keep the invoice id, so deleting or
voiding the draft releases them again (see projects/service.release_invoice_links).

Rate and cost are snapshotted onto the time entry and frozen on approval: a later
payroll raise must never rewrite what was already billed or reported, the same
principle as InvoiceLine.tax_rate_snapshot.
"""

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import GUID, Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.tenancy import TenantMixin


class ProjectStatus(enum.StrEnum):
    active = "active"
    on_hold = "on_hold"
    completed = "completed"
    archived = "archived"


class ProjectBillingMode(enum.StrEnum):
    hourly = "hourly"            # billed as hours x rate
    fixed_price = "fixed_price"  # billed through milestones
    non_billable = "non_billable"


class MilestoneStatus(enum.StrEnum):
    pending = "pending"
    invoiced = "invoiced"


class TimeEntryStatus(enum.StrEnum):
    running = "running"    # timer started, not stopped yet
    draft = "draft"
    approved = "approved"  # rate/cost frozen, billable
    invoiced = "invoiced"


class Project(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "projects"
    __table_args__ = (
        UniqueConstraint("organization_id", "code", name="uq_projects_code"),
        Index("ix_projects_contact", "contact_id"),
    )

    code: Mapped[str | None] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    # NULL for internal projects (no customer to bill)
    contact_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("contacts.id"))

    status: Mapped[ProjectStatus] = mapped_column(
        Enum(ProjectStatus, native_enum=False, length=12),
        default=ProjectStatus.active, nullable=False,
    )
    # The mode drives the default billing flow but never blocks the other one:
    # a fixed-price project may still bill extra hours.
    billing_mode: Mapped[ProjectBillingMode] = mapped_column(
        Enum(ProjectBillingMode, native_enum=False, length=14),
        default=ProjectBillingMode.hourly, nullable=False,
    )
    currency: Mapped[str] = mapped_column(String(3), default="EUR", nullable=False)
    hourly_rate: Mapped[Decimal | None] = mapped_column(Numeric(15, 4))
    budget_amount: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
    budget_hours: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))

    start_date: Mapped[date | None] = mapped_column()
    due_date: Mapped[date | None] = mapped_column()
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)
    notes: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))

    stages: Mapped[list[ProjectStage]] = relationship(
        back_populates="project", cascade="all, delete-orphan",
        order_by="ProjectStage.position",
    )
    tasks: Mapped[list[ProjectTask]] = relationship(
        back_populates="project", cascade="all, delete-orphan",
        order_by="ProjectTask.position",
    )
    members: Mapped[list[ProjectMember]] = relationship(
        back_populates="project", cascade="all, delete-orphan",
    )
    milestones: Mapped[list[ProjectMilestone]] = relationship(
        back_populates="project", cascade="all, delete-orphan",
        order_by="ProjectMilestone.position",
    )


class ProjectStage(TenantMixin, UUIDPrimaryKeyMixin, Base):
    """Kanban column. The stage IS the task state: there is no parallel status
    enum to keep in sync."""

    __tablename__ = "project_stages"

    project_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("projects.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Moving a task here stamps its completed_at; moving it out clears it.
    is_done: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    project: Mapped[Project] = relationship(back_populates="stages")


class ProjectTask(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "project_tasks"
    __table_args__ = (Index("ix_project_tasks_stage", "project_id", "stage_id"),)

    project_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("projects.id"), nullable=False
    )
    stage_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("project_stages.id"))
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    assignee_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("employees.id")
    )
    estimate_hours: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    due_date: Mapped[date | None] = mapped_column()
    billable: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    hourly_rate: Mapped[Decimal | None] = mapped_column(Numeric(15, 4))  # rate override
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)

    project: Mapped[Project] = relationship(back_populates="tasks")


class ProjectMember(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "project_members"
    __table_args__ = (
        UniqueConstraint("project_id", "employee_id", name="uq_project_member"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("projects.id"), nullable=False
    )
    employee_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("employees.id"), nullable=False
    )
    role: Mapped[str | None] = mapped_column(String(100))
    hourly_rate: Mapped[Decimal | None] = mapped_column(Numeric(15, 4))  # billing rate here
    hourly_cost: Mapped[Decimal | None] = mapped_column(Numeric(15, 4))  # cost override

    project: Mapped[Project] = relationship(back_populates="members")


class ProjectMilestone(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "project_milestones"

    project_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("projects.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    amount: Mapped[Decimal] = mapped_column(Numeric(15, 2), default=Decimal("0"), nullable=False)
    due_date: Mapped[date | None] = mapped_column()
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Line defaults for the generated invoice line
    service_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("services.id"))
    tax_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("taxes.id"))

    status: Mapped[MilestoneStatus] = mapped_column(
        Enum(MilestoneStatus, native_enum=False, length=10),
        default=MilestoneStatus.pending, nullable=False,
    )
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("invoices.id"))
    invoiced_at: Mapped[datetime | None] = mapped_column(DateTime)

    project: Mapped[Project] = relationship(back_populates="milestones")


class TimeEntry(TenantMixin, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One logged chunk of work, and also the running timer.

    A timer is just an entry with status=running and started_at set; stopping it
    computes the minutes and drops it to draft. An abandoned timer therefore
    stays visible instead of silently vanishing. "One running timer per
    employee" is enforced in the service layer, because a partial unique index
    is not portable between SQLite and MySQL.
    """

    __tablename__ = "time_entries"
    __table_args__ = (
        Index("ix_time_entries_project_date", "project_id", "entry_date"),
        Index("ix_time_entries_employee_date", "employee_id", "entry_date"),
        Index("ix_time_entries_invoice", "invoice_id"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("projects.id"), nullable=False
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("project_tasks.id"))
    employee_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("employees.id"), nullable=False
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))

    entry_date: Mapped[date] = mapped_column(nullable=False)
    # Whole minutes, never floats; the API exposes hours as Decimal(minutes)/60
    minutes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    billable: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    status: Mapped[TimeEntryStatus] = mapped_column(
        Enum(TimeEntryStatus, native_enum=False, length=10),
        default=TimeEntryStatus.draft, nullable=False,
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime)  # set while running

    # Price typed by hand on this entry. Kept apart from the snapshot below so
    # editing the entry later (from the weekly grid, say) cannot silently wipe
    # it: with no override the snapshot keeps tracking the task/member/project
    # hierarchy, with one it always wins.
    manual_hourly_rate: Mapped[Decimal | None] = mapped_column(Numeric(15, 4))

    # Resolved on every save while draft, frozen on approval
    hourly_rate: Mapped[Decimal | None] = mapped_column(Numeric(15, 4))
    hourly_cost: Mapped[Decimal | None] = mapped_column(Numeric(15, 4))

    invoice_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("invoices.id"))
    invoiced_at: Mapped[datetime | None] = mapped_column(DateTime)
