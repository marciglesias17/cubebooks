"""Payroll domain logic: payslip math and the aggregate journal posting.

Confirming a run posts one aggregate entry (recipe in app/db/models/payroll.py):
  D 64000000 gross total + D 64200000 employer CASS total
  C 47510000 IRPF withheld, C 47600000 CASS payable (employee + employer),
  C 46500000 net payable.
Unconfirming goes through the accounting mirror-reversal service, so posted
entries are never mutated.
"""

import calendar
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.accounting import JournalEntry, JournalSource
from app.db.models.payroll import Employee, PayrollRun, Payslip

# Well-known PGC-style account codes used by the payroll posting
WAGES_ACCOUNT = "64000000"           # Sueldos y salarios
EMPLOYER_CASS_ACCOUNT = "64200000"   # Seguridad Social (CASS) a cargo de la empresa
IRPF_WITHHELD_ACCOUNT = "47510000"   # Retenciones IRPF acreedoras
CASS_PAYABLE_ACCOUNT = "47600000"    # CASS acreedora
NET_PAYABLE_ACCOUNT = "46500000"     # Remuneraciones pendientes de pago

TWO_PLACES = Decimal("0.01")
ZERO = Decimal("0")
HUNDRED = Decimal("100")


def round2(value: Decimal) -> Decimal:
    """Two-decimal money rounding, half-up (same convention as invoicing)."""
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def compute_amounts(
    gross: Decimal,
    irpf_pct: Decimal,
    cass_employee_pct: Decimal,
    cass_employer_pct: Decimal,
) -> dict[str, Decimal]:
    """Payslip amounts from a gross salary and the contract percentages.

    The net pays out gross minus the employee-side deductions; the employer
    CASS share is a company cost and never touches the net."""
    gross = round2(gross)
    irpf_amount = round2(gross * irpf_pct / HUNDRED)
    cass_employee = round2(gross * cass_employee_pct / HUNDRED)
    cass_employer = round2(gross * cass_employer_pct / HUNDRED)
    return {
        "gross": gross,
        "irpf_amount": irpf_amount,
        "cass_employee": cass_employee,
        "cass_employer": cass_employer,
        "net": gross - irpf_amount - cass_employee,
    }


def payslip_for(employee: Employee) -> Payslip:
    """Draft payslip snapshotting the employee's current contract numbers."""
    return Payslip(employee_id=employee.id, **compute_amounts(
        employee.gross_monthly,
        employee.irpf_pct,
        employee.cass_employee_pct,
        employee.cass_employer_pct,
    ))


def run_totals(payslips: list[Payslip]) -> dict[str, Decimal]:
    """Aggregate a run's payslips (all values quantized to cents)."""

    def total(field: str) -> Decimal:
        return round2(sum((getattr(slip, field) or ZERO for slip in payslips), ZERO))

    totals = {
        "gross_total": total("gross"),
        "irpf_total": total("irpf_amount"),
        "cass_employee_total": total("cass_employee"),
        "cass_employer_total": total("cass_employer"),
        "net_total": total("net"),
    }
    totals["cass_total"] = totals["cass_employee_total"] + totals["cass_employer_total"]
    return totals


async def post_run_entry(db: AsyncSession, run: PayrollRun) -> JournalEntry:
    """Post the aggregate payroll entry, dated on the last day of the month.

    Zero-amount legs are skipped (e.g. no IRPF withheld); the entry always
    balances because net = gross - irpf - employee CASS per payslip."""
    # Lazy import to avoid module cycles
    from app.modules.accounting import service as accounting

    totals = run_totals(run.payslips)
    debits = (
        (WAGES_ACCOUNT, totals["gross_total"]),
        (EMPLOYER_CASS_ACCOUNT, totals["cass_employer_total"]),
    )
    credits = (
        (IRPF_WITHHELD_ACCOUNT, totals["irpf_total"]),
        (CASS_PAYABLE_ACCOUNT, totals["cass_total"]),
        (NET_PAYABLE_ACCOUNT, totals["net_total"]),
    )
    lines = [
        {"account_code": code, "debit": amount, "credit": ZERO}
        for code, amount in debits if amount != ZERO
    ] + [
        {"account_code": code, "debit": ZERO, "credit": amount}
        for code, amount in credits if amount != ZERO
    ]

    last_day = calendar.monthrange(run.year, run.month)[1]
    return await accounting.create_entry(
        db,
        entry_date=date(run.year, run.month, last_day),
        description=f"Nóminas {run.month:02d}/{run.year}",
        source=JournalSource.manual,
        source_id=run.id,
        lines=lines,
    )


async def reverse_run_entries(db: AsyncSession, run: PayrollRun) -> int:
    """Mirror-reverse every live journal entry posted for the run."""
    # Lazy import to avoid module cycles
    from app.modules.accounting import service as accounting

    return await accounting.reverse_entries_for_source(db, JournalSource.manual, run.id)
