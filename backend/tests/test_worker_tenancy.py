"""Worker/cron tenancy: tasks iterate organizations and keep data isolated.

Direct-session tests (no HTTP): a second organization is created and seeded
next to the bootstrap one, then the payroll and recurring crons run once and
must produce per-organization results without any cross-org leakage. The
default organization context comes from conftest; org B is entered explicitly
with tenant_context().
"""

import uuid
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.core.settings_service import put_setting
from app.db.models.catalog import NumberSeries, SeriesDocType, Tax
from app.db.models.contacts import Contact, ContactKind
from app.db.models.invoicing import Invoice
from app.db.models.orgs import Organization
from app.db.models.payroll import Employee, PayrollRun, PayrollRunStatus, Payslip
from app.db.models.recurring import RecurringInvoice, RecurringRun, RecurringRunStatus
from app.db.session import async_session
from app.db.tenancy import current_org, tenant_context
from app.modules.payroll.tasks import process_monthly_payroll
from app.modules.recurring.service import add_months
from app.modules.recurring.tasks import process_due_recurring_invoices
from app.seeds import seed_organization

ORG_B_NAME = "Tenancy Test Org B"
TODAY = date.today()


async def _get_or_create_org_b() -> uuid.UUID:
    """Second organization plus its per-org seeds (idempotent across tests)."""
    async with async_session() as db:
        org = (await db.execute(
            select(Organization).where(Organization.name == ORG_B_NAME)
        )).scalars().first()
        if org is None:
            org = Organization(name=ORG_B_NAME)
            db.add(org)
            await db.commit()
        org_id = org.id
    with tenant_context(org_id):
        async with async_session() as db:
            await seed_organization(db)
            await db.commit()
    return org_id


async def _set_payroll_settings(org_id: uuid.UUID, **overrides) -> None:
    body = {"auto_generate": True, "day_of_month": 1, "auto_confirm": False}
    body.update(overrides)
    with tenant_context(org_id):
        async with async_session() as db:
            await put_setting(db, None, "payroll", body)
            await db.commit()


async def _ensure_employee(org_id: uuid.UUID, name: str) -> uuid.UUID:
    with tenant_context(org_id):
        async with async_session() as db:
            employee = (await db.execute(
                select(Employee).where(Employee.name == name)
            )).scalars().first()
            if employee is None:
                employee = Employee(
                    name=name, gross_monthly=Decimal("2000"), irpf_pct=Decimal("5")
                )
                db.add(employee)
                await db.commit()
            return employee.id


async def _clear_current_month_runs(org_id: uuid.UUID) -> None:
    """Drop this month's (draft) run so the cron starts from a clean slate;
    earlier test modules may already have auto-generated it for org A."""
    with tenant_context(org_id):
        async with async_session() as db:
            runs = (await db.execute(
                select(PayrollRun)
                .options(selectinload(PayrollRun.payslips))
                .where(PayrollRun.year == TODAY.year, PayrollRun.month == TODAY.month)
            )).scalars().all()
            for run in runs:
                await db.delete(run)
            await db.commit()


@pytest.fixture()
async def payroll_orgs(client, admin):
    org_a = current_org()
    assert org_a is not None
    org_b = await _get_or_create_org_b()

    employees = {}
    for org_id, name in ((org_a, "Empleado Tenancy A"), (org_b, "Empleado Tenancy B")):
        await _set_payroll_settings(org_id)
        employees[org_id] = await _ensure_employee(org_id, name)
    yield org_a, org_b, employees
    # Leave auto-generation disabled so other tests are unaffected
    for org_id in (org_a, org_b):
        await _set_payroll_settings(org_id, auto_generate=False, day_of_month=25)


async def test_payroll_creates_one_run_per_org_without_leakage(payroll_orgs):
    org_a, org_b, employees = payroll_orgs
    await _clear_current_month_runs(org_a)
    await _clear_current_month_runs(org_b)

    result = await process_monthly_payroll()
    assert "generated" in result, result

    active_by_org = {}
    for org_id in (org_a, org_b):
        with tenant_context(org_id):
            async with async_session() as db:
                active_by_org[org_id] = set((await db.execute(
                    select(Employee.id).where(Employee.active.is_(True))
                )).scalars().all())

                runs = (await db.execute(
                    select(PayrollRun).where(
                        PayrollRun.year == TODAY.year, PayrollRun.month == TODAY.month
                    )
                )).scalars().all()
                assert len(runs) == 1  # exactly one draft run visible per org
                run = runs[0]
                assert run.status == PayrollRunStatus.draft
                assert run.organization_id == org_id

                payslip_employees = set((await db.execute(
                    select(Payslip.employee_id).where(Payslip.payroll_run_id == run.id)
                )).scalars().all())
                # The run covers exactly this org's active employees
                assert payslip_employees == active_by_org[org_id]
                assert employees[org_id] in payslip_employees

    # Employee sets are disjoint, so the equality above proves no leakage
    assert active_by_org[org_a].isdisjoint(active_by_org[org_b])

    # Second pass is a per-org no-op (unique per organization/year/month)
    rerun = await process_monthly_payroll()
    assert "already exists" in rerun, rerun
    assert "generated" not in rerun, rerun


async def test_recurring_invoice_lands_in_its_org_only(client, admin):
    org_a = current_org()
    assert org_a is not None
    org_b = await _get_or_create_org_b()

    # Template in org B only, built directly from org B's seeded catalog
    with tenant_context(org_b):
        async with async_session() as db:
            tax = (await db.execute(
                select(Tax).where(Tax.is_default.is_(True))
            )).scalars().first()
            series = (await db.execute(
                select(NumberSeries).where(
                    NumberSeries.doc_type == SeriesDocType.invoice,
                    NumberSeries.is_default.is_(True),
                )
            )).scalars().first()
            assert tax is not None and series is not None  # org B was seeded

            contact = Contact(kind=ContactKind.customer, legal_name="Cliente Tenancy B SL")
            db.add(contact)
            await db.flush()
            template = RecurringInvoice(
                name="Cuota tenancy B",
                contact_id=contact.id,
                series_id=series.id,
                next_run_date=TODAY,
                template_lines=[{
                    "description": "Servicio B", "qty": "1", "unit_price": "100",
                    "tax_id": str(tax.id),
                }],
            )
            db.add(template)
            await db.commit()
            template_id = template.id

    result = await process_due_recurring_invoices()
    assert result.startswith("recurring: "), result
    assert int(result.split()[1]) >= 1  # at least the org B template ran

    # Org B sees its run and the issued invoice, stamped with org B
    with tenant_context(org_b):
        async with async_session() as db:
            runs = (await db.execute(
                select(RecurringRun).where(
                    RecurringRun.recurring_invoice_id == template_id
                )
            )).scalars().all()
            assert len(runs) == 1
            assert runs[0].status == RecurringRunStatus.issued
            invoice_id = runs[0].invoice_id
            assert invoice_id is not None
            invoice = (await db.execute(
                select(Invoice).where(Invoice.id == invoice_id)
            )).scalars().first()
            assert invoice is not None
            assert invoice.organization_id == org_b

    # Org A sees nothing of it: template, run and invoice are all filtered out
    with tenant_context(org_a):
        async with async_session() as db:
            assert (await db.execute(
                select(RecurringInvoice).where(RecurringInvoice.id == template_id)
            )).scalars().first() is None
            assert (await db.execute(
                select(RecurringRun).where(
                    RecurringRun.recurring_invoice_id == template_id
                )
            )).scalars().first() is None
            assert (await db.execute(
                select(Invoice).where(Invoice.id == invoice_id)
            )).scalars().first() is None


async def test_recurring_without_series_uses_the_org_default(client, admin):
    """Regression for the 2026-08 incident: a template stored with series_id=NULL
    reached issue_invoice, which raised "A number series is required to issue";
    the cron then recorded a failed run and advanced next_run_date, silently
    losing that month's invoice. materialize() now falls back to the
    organization's default invoice series, so the period is billed.

    Runs in org B: materializing consumes a number, and org A's default series
    is the one test_smoke.py asserts exact numbers on."""
    org_b = await _get_or_create_org_b()

    with tenant_context(org_b):
        async with async_session() as db:
            tax = (await db.execute(
                select(Tax).where(Tax.is_default.is_(True))
            )).scalars().first()
            default_series = (await db.execute(
                select(NumberSeries).where(
                    NumberSeries.doc_type == SeriesDocType.invoice,
                    NumberSeries.is_default.is_(True),
                )
            )).scalars().first()
            assert tax is not None and default_series is not None
            default_series_id = default_series.id

            contact = Contact(kind=ContactKind.customer, legal_name="Cliente Sin Serie B SL")
            db.add(contact)
            await db.flush()
            template = RecurringInvoice(
                name="Cuota sin serie",
                contact_id=contact.id,
                series_id=None,  # the defect: no series, auto_issue defaults to True
                next_run_date=TODAY,
                template_lines=[{
                    "description": "Servicio sin serie", "qty": "1", "unit_price": "100",
                    "tax_id": str(tax.id),
                }],
            )
            db.add(template)
            await db.commit()
            template_id = template.id

    await process_due_recurring_invoices()

    with tenant_context(org_b):
        async with async_session() as db:
            runs = (await db.execute(
                select(RecurringRun).where(RecurringRun.recurring_invoice_id == template_id)
            )).scalars().all()
            assert len(runs) == 1
            run = runs[0]
            # Was RecurringRunStatus.failed with "A number series is required"
            assert run.status == RecurringRunStatus.issued, run.error
            assert run.error is None
            assert run.invoice_id is not None

            invoice = (await db.execute(
                select(Invoice).where(Invoice.id == run.invoice_id)
            )).scalars().first()
            assert invoice is not None
            assert invoice.series_id == default_series_id
            assert invoice.full_number  # a number was actually assigned

            # The period was billed, not skipped: the schedule advanced past it
            # exactly once, and the template kept its NULL series (the fallback
            # is resolved per run, it does not mutate the template).
            template = await db.get(RecurringInvoice, template_id)
            assert template.next_run_date == add_months(TODAY, 1)
            assert template.series_id is None
