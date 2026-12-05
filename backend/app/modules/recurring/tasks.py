"""Worker entry for materializing due recurring invoices (called by cron).

Runs without a request, so nothing sets the tenant ContextVar: the task lists
every organization and processes each one inside tenant_context(org_id), which
scopes all reads and stamps organization_id on every insert.

Owns its own DB sessions (one per template) so a single broken template can
never poison the whole batch: its failure is recorded as a failed run, the
schedule advances past the period and processing continues with the rest.
"""

import uuid
from datetime import date

import structlog
from sqlalchemy import or_, select

from app.db.base import utcnow
from app.db.models.orgs import Organization
from app.db.models.recurring import RecurringInvoice, RecurringRun, RecurringRunStatus
from app.db.session import async_session
from app.db.tenancy import tenant_context
from app.modules.recurring import service

log = structlog.get_logger()


async def process_due_recurring_invoices() -> str:
    """Materialize every due period of every active template, per organization.

    Catch-up safe: after downtime, each missed period gets its own invoice
    (one run per period) until next_run_date points past today. Idempotent:
    periods that already have a RecurringRun are skipped."""
    today = date.today()
    async with async_session() as db:
        # Organization is not tenant-scoped: a plain select lists every org.
        org_ids = (await db.execute(select(Organization.id))).scalars().all()

    created = skipped = failed = 0
    for org_id in org_ids:
        with tenant_context(org_id):
            org_created, org_skipped, org_failed = await _process_organization(today)
        created += org_created
        skipped += org_skipped
        failed += org_failed
    return f"recurring: {created} created, {skipped} skipped, {failed} failed"


async def _process_organization(today: date) -> tuple[int, int, int]:
    """Materialize the due templates of the organization in the active tenant
    context; returns (created, skipped, failed). Every query here is
    auto-scoped by the tenancy listener."""
    async with async_session() as db:
        due_ids = (
            await db.execute(
                select(RecurringInvoice.id).where(
                    RecurringInvoice.active.is_(True),
                    RecurringInvoice.next_run_date <= today,
                    or_(RecurringInvoice.end_date.is_(None), RecurringInvoice.end_date >= today),
                )
            )
        ).scalars().all()

    created = skipped = failed = 0
    for template_id in due_ids:
        try:
            async with async_session() as db:
                template = await db.get(RecurringInvoice, template_id)
                if template is None:
                    continue
                while template.next_run_date <= today and (
                    template.end_date is None or template.next_run_date <= template.end_date
                ):
                    _run, was_created = await service.run_once(db, template)
                    # Commit per period so a later failure keeps earlier runs
                    await db.commit()
                    if was_created:
                        created += 1
                    else:
                        skipped += 1
        except Exception as exc:
            failed += 1
            # A lost billing period is silent otherwise: the failed run only
            # shows inside the template's history dialog.
            log.exception(
                "recurring.materialize_failed", template_id=str(template_id), error=str(exc)
            )
            await _record_failure(template_id, str(exc))
    return created, skipped, failed


async def _record_failure(template_id: uuid.UUID, error: str) -> None:
    """Record a failed run for the period that blew up and advance past it,
    so the next cron pass does not retry (and re-fail) the same period forever."""
    try:
        async with async_session() as db:
            template = await db.get(RecurringInvoice, template_id)
            if template is None:
                return
            run_date = template.next_run_date
            db.add(
                RecurringRun(
                    recurring_invoice_id=template.id,
                    run_date=run_date,
                    status=RecurringRunStatus.failed,
                    error=error[:2000],
                )
            )
            template.last_run_at = utcnow()
            template.next_run_date = service.advance_date(
                run_date, template.frequency, template.interval
            )
            await db.commit()
    except Exception:
        # Best-effort bookkeeping: if even the failure record cannot be
        # written (e.g. a concurrent run already claimed the period via the
        # unique constraint), there is nothing more useful to do here — but it
        # must not vanish, since it leaves the schedule un-advanced.
        log.exception("recurring.record_failure_failed", template_id=str(template_id))
