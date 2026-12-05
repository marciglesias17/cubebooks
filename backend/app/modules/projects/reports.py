"""Project profitability: what a project earned against what it cost.

Margins are computed from documents and snapshots, never from the ledger: there
is no project dimension on JournalLine, and adding one would mean rewriting the
accounting core. Revenue is the invoiced base (IGI excluded, it is not income);
cost is logged hours at their snapshotted cost plus the expenses charged here.

Following reports/finance.py: one aggregate select per source, merged in Python
for SQLite/MySQL portability, Decimals serialized as 2-decimal strings.
"""

import uuid
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import require_business_org, require_role
from app.core.errors import NotFoundError
from app.db.models.contacts import Contact
from app.db.models.expenses import Expense
from app.db.models.invoicing import Invoice, InvoiceKind, InvoiceStatus
from app.db.models.projects import Project, ProjectStatus, TimeEntry, TimeEntryStatus
from app.db.models.users import User, UserRole
from app.db.session import get_db

router = APIRouter(prefix="/projects", tags=["projects"],
                   dependencies=[Depends(require_business_org)])

accountant = require_role(UserRole.accountant)

TWO_PLACES = Decimal("0.01")
ZERO = Decimal("0")

# Issued documents that really represent revenue. Drafts are reported apart and
# voided ones never count.
_REVENUE_STATUSES = (
    InvoiceStatus.issued, InvoiceStatus.sent, InvoiceStatus.partially_paid,
    InvoiceStatus.paid, InvoiceStatus.overdue,
)


def _fmt(value: Decimal) -> str:
    return str(value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP))


def _pct(part: Decimal, whole: Decimal) -> str | None:
    """Margin percentage over revenue. None when there is no revenue: a
    percentage of nothing would read as 0 % and hide that it is undefined."""
    if whole == ZERO:
        return None
    return str((part / whole * 100).quantize(TWO_PLACES, rounding=ROUND_HALF_UP))


async def _revenue(db: AsyncSession, project_id: uuid.UUID | None) -> dict:
    """Invoiced base and the part still sitting in drafts. Credit notes subtract."""
    stmt = select(
        Invoice.project_id, Invoice.kind, Invoice.status, func.sum(Invoice.subtotal)
    ).where(Invoice.project_id.is_not(None)).group_by(
        Invoice.project_id, Invoice.kind, Invoice.status
    )
    if project_id is not None:
        stmt = stmt.where(Invoice.project_id == project_id)

    invoiced: dict[uuid.UUID, Decimal] = {}
    drafts: dict[uuid.UUID, Decimal] = {}
    for pid, kind, status, total in (await db.execute(stmt)).all():
        amount = Decimal(total or 0)
        if kind == InvoiceKind.credit_note:
            amount = -amount
        if status in _REVENUE_STATUSES:
            invoiced[pid] = invoiced.get(pid, ZERO) + amount
        elif status == InvoiceStatus.draft:
            drafts[pid] = drafts.get(pid, ZERO) + amount
    return {"invoiced": invoiced, "drafts": drafts}


async def _labour(db: AsyncSession, project_id: uuid.UUID | None) -> dict:
    """Hours and their cost. Cost comes from the snapshot on each entry, so a
    later payroll change never rewrites a closed project's margin. Entries with
    no cost resolved are counted separately instead of silently adding zero."""
    stmt = select(
        TimeEntry.project_id, TimeEntry.minutes, TimeEntry.hourly_cost,
        TimeEntry.billable, TimeEntry.status,
    )
    if project_id is not None:
        stmt = stmt.where(TimeEntry.project_id == project_id)

    result: dict[uuid.UUID, dict] = {}
    for pid, minutes, cost, billable, status in (await db.execute(stmt)).all():
        bucket = result.setdefault(pid, {
            "cost": ZERO, "minutes": 0, "billable_minutes": 0,
            "approved_minutes": 0, "invoiced_minutes": 0, "minutes_without_cost": 0,
        })
        hours = Decimal(minutes) / 60
        bucket["minutes"] += minutes
        if billable:
            bucket["billable_minutes"] += minutes
        if status == TimeEntryStatus.approved:
            bucket["approved_minutes"] += minutes
        elif status == TimeEntryStatus.invoiced:
            bucket["invoiced_minutes"] += minutes
        if cost is None:
            bucket["minutes_without_cost"] += minutes
        else:
            bucket["cost"] += hours * Decimal(cost)
    return result


async def _direct_costs(db: AsyncSession, project_id: uuid.UUID | None) -> dict:
    """Purchases charged to the project. The base, not the total: IGI on
    purchases is deductible, so counting it would overstate the cost."""
    stmt = (
        select(Expense.project_id, func.sum(Expense.subtotal))
        .where(Expense.project_id.is_not(None))
        .group_by(Expense.project_id)
    )
    if project_id is not None:
        stmt = stmt.where(Expense.project_id == project_id)
    return {pid: Decimal(total or 0) for pid, total in (await db.execute(stmt)).all()}


def _hours(minutes: int) -> str:
    return str((Decimal(minutes) / 60).quantize(TWO_PLACES, rounding=ROUND_HALF_UP))


def _summary(project: Project, revenue: dict, labour: dict, expenses: Decimal) -> dict:
    invoiced = revenue.get("invoiced", ZERO)
    draft = revenue.get("drafts", ZERO)
    labour_cost = labour.get("cost", ZERO)
    total_cost = labour_cost + expenses
    margin = invoiced - total_cost

    budget_amount = Decimal(project.budget_amount) if project.budget_amount else None
    budget_hours = Decimal(project.budget_hours) if project.budget_hours else None
    logged_minutes = labour.get("minutes", 0)

    return {
        "project_id": str(project.id),
        "name": project.name,
        "code": project.code,
        "currency": project.currency,
        "status": project.status.value,
        "revenue": {
            "invoiced": _fmt(invoiced),
            "draft_pending": _fmt(draft),
        },
        "costs": {
            "labour": _fmt(labour_cost),
            "expenses": _fmt(expenses),
            "total": _fmt(total_cost),
        },
        "margin": _fmt(margin),
        "margin_pct": _pct(margin, invoiced),
        "hours": {
            "logged": _hours(logged_minutes),
            "billable": _hours(labour.get("billable_minutes", 0)),
            "approved": _hours(labour.get("approved_minutes", 0)),
            "invoiced": _hours(labour.get("invoiced_minutes", 0)),
            "budget": str(budget_hours) if budget_hours is not None else None,
            # Surfaced rather than hidden: these hours add nothing to the cost
            # figure, and a margin that quietly ignores them would be a lie.
            "without_cost": _hours(labour.get("minutes_without_cost", 0)),
        },
        "budget": {
            "amount": _fmt(budget_amount) if budget_amount is not None else None,
            "consumed_pct": _pct(invoiced, budget_amount) if budget_amount else None,
            "hours_consumed_pct": (
                _pct(Decimal(logged_minutes) / 60, budget_hours) if budget_hours else None
            ),
        },
    }


@router.get("/{project_id}/profitability")
async def project_profitability(
    project_id: uuid.UUID, _: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    project = await db.get(Project, project_id)
    if project is None:
        raise NotFoundError("Project not found")

    revenue = await _revenue(db, project_id)
    labour = await _labour(db, project_id)
    expenses = await _direct_costs(db, project_id)
    return _summary(
        project,
        {"invoiced": revenue["invoiced"].get(project_id, ZERO),
         "drafts": revenue["drafts"].get(project_id, ZERO)},
        labour.get(project_id, {}),
        expenses.get(project_id, ZERO),
    )


@router.get("/reports/overview")
async def projects_overview(
    status: ProjectStatus | None = None,
    date_from: date | None = None,   # accepted for symmetry with other reports
    date_to: date | None = None,
    _: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """One row per project plus a totals row, so you can see at a glance which
    work is actually paying for itself."""
    stmt = select(Project, Contact.legal_name).outerjoin(
        Contact, Contact.id == Project.contact_id
    ).order_by(Project.created_at.desc())
    if status is not None:
        stmt = stmt.where(Project.status == status)
    else:
        stmt = stmt.where(Project.status != ProjectStatus.archived)
    rows = (await db.execute(stmt)).all()

    revenue = await _revenue(db, None)
    labour = await _labour(db, None)
    expenses = await _direct_costs(db, None)

    items = []
    # Accumulate the values each row actually shows, not the raw ones. Labour
    # cost carries sub-cent precision (hours x a 4-decimal rate), so summing the
    # unrounded figures would leave the totals row a few cents off the column
    # above it — which reads as a bug even though both numbers are "right".
    totals = {"invoiced": ZERO, "labour": ZERO, "expenses": ZERO, "minutes": 0}
    for project, contact_name in rows:
        summary = _summary(
            project,
            {"invoiced": revenue["invoiced"].get(project.id, ZERO),
             "drafts": revenue["drafts"].get(project.id, ZERO)},
            labour.get(project.id, {}),
            expenses.get(project.id, ZERO),
        )
        summary["contact_name"] = contact_name
        items.append(summary)
        totals["invoiced"] += Decimal(summary["revenue"]["invoiced"])
        totals["labour"] += Decimal(summary["costs"]["labour"])
        totals["expenses"] += Decimal(summary["costs"]["expenses"])
        totals["minutes"] += labour.get(project.id, {}).get("minutes", 0)

    total_cost = totals["labour"] + totals["expenses"]
    margin = totals["invoiced"] - total_cost
    return {
        "items": items,
        "totals": {
            "invoiced": _fmt(totals["invoiced"]),
            "labour": _fmt(totals["labour"]),
            "expenses": _fmt(totals["expenses"]),
            "cost": _fmt(total_cost),
            "margin": _fmt(margin),
            "margin_pct": _pct(margin, totals["invoiced"]),
            "hours": _hours(totals["minutes"]),
        },
    }
