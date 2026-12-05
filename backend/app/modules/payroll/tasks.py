"""Recurring payroll generation (worker cron).

Once per day the cron checks the panel-configured settings of every
organization: if automatic generation is enabled and today is on/after the
configured day of month, it creates the current month's draft run (one payslip
per active employee) unless it already exists. Optionally the run is confirmed
(posted to the journal) right away — off by default so a human reviews first.

Runs without a request, so nothing sets the tenant ContextVar: the task lists
every organization and processes each one inside tenant_context(org_id).
"""

from datetime import date

import structlog
from sqlalchemy import select

from app.core.settings_service import get_setting
from app.db.base import utcnow
from app.db.models.orgs import Organization
from app.db.models.payroll import Employee, PayrollRun, PayrollRunStatus
from app.db.session import async_session
from app.db.tenancy import tenant_context
from app.modules.payroll import service

log = structlog.get_logger()


async def process_monthly_payroll() -> str:
    """Idempotent: at most one run per (organization, year, month); reruns are
    no-ops. Per-org outcome messages are joined into a single return string."""
    today = date.today()
    async with async_session() as db:
        # Organization is not tenant-scoped: a plain select lists every org.
        org_ids = (await db.execute(select(Organization.id))).scalars().all()
    if not org_ids:
        return "payroll: no organizations"

    messages = []
    for org_id in org_ids:
        with tenant_context(org_id):
            messages.append(await _process_organization(today))
    return "payroll: " + "; ".join(messages)


async def _process_organization(today: date) -> str:
    """Generate the month's run for the organization in the active tenant
    context; every query here is auto-scoped by the tenancy listener."""
    async with async_session() as db:
        settings = await get_setting(db, "payroll")
        if not settings.auto_generate:
            return "auto-generation disabled"
        if today.day < settings.day_of_month:
            return f"waiting for day {settings.day_of_month}"

        existing = (await db.execute(
            select(PayrollRun.id).where(
                PayrollRun.year == today.year, PayrollRun.month == today.month
            )
        )).scalar_one_or_none()
        if existing is not None:
            return f"run {today.month:02d}/{today.year} already exists"

        employees = (await db.execute(
            select(Employee).where(Employee.active.is_(True)).order_by(Employee.name)
        )).scalars().all()
        if not employees:
            return "no active employees"

        run = PayrollRun(
            year=today.year, month=today.month, created_by=None,
            notes="Generada automáticamente",
            payslips=[service.payslip_for(employee) for employee in employees],
        )
        db.add(run)
        await db.flush()

        confirmed = False
        if settings.auto_confirm:
            await service.post_run_entry(db, run)
            run.status = PayrollRunStatus.confirmed
            run.confirmed_at = utcnow()
            confirmed = True

        await db.commit()
        log.info("payroll.auto_generated", organization_id=str(run.organization_id),
                 year=run.year, month=run.month,
                 payslips=len(run.payslips), confirmed=confirmed)
        return (
            f"generated {today.month:02d}/{today.year} "
            f"({len(run.payslips)} payslips{', confirmed' if confirmed else ', draft'})"
        )
