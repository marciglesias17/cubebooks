"""Financial reports (P&L detail, balance sheet, trial balance). Built by agents.

All three endpoints derive figures from journal lines only (single aggregate
query each, date/month bucketing done in Python for SQLite/MySQL portability).
Tenancy is automatic via the tenant listener; amounts are Decimal end-to-end
and serialized as 2-decimal strings.
"""

from datetime import date
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user
from app.db.models.accounting import AccountKind, ChartAccount, JournalEntry, JournalLine
from app.db.models.users import User
from app.db.session import get_db
from app.modules.accounting.service import TWO_PLACES, ZERO, as_decimal

router = APIRouter(prefix="/analytics/finance", tags=["analytics"])

MONTH_LABELS = ["Ene", "Feb", "Mar", "Abr", "May", "Jun",
                "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]
QUARTER_LABELS = ["T1", "T2", "T3", "T4"]

# Holded-style PGC groups, in report order: (key, title)
PNL_GROUPS = [
    ("ingresos", "1. Importe neto de la cifra de negocios"),
    ("personal", "6. Gastos de personal"),
    ("servicios_exteriores", "7. Otros gastos de explotación (Servicios exteriores)"),
    ("otros", "Otros"),
    ("ingresos_financieros", "14. Ingresos financieros"),
    ("gastos_financieros", "15. Gastos financieros"),
    ("impuesto_beneficios", "17. Impuesto sobre beneficios"),
]
OPERATING_KEYS = ("ingresos", "personal", "servicios_exteriores", "otros")
FINANCIAL_KEYS = ("ingresos_financieros", "gastos_financieros")
TAX_KEYS = ("impuesto_beneficios",)

P_AND_L_KINDS = (AccountKind.income, AccountKind.expense)


def _fmt(value: Decimal) -> str:
    return str(value.quantize(TWO_PLACES))


def _pnl_group_key(code: str) -> str:
    """Map a PGC account code prefix to its P&L group."""
    if code.startswith("70"):
        return "ingresos"
    if code.startswith("64"):
        return "personal"
    if code.startswith(("60", "62")):  # purchases + external services (incl. 629)
        return "servicios_exteriores"
    if code.startswith("76"):
        return "ingresos_financieros"
    if code.startswith("66"):
        return "gastos_financieros"
    if code.startswith("63"):
        return "impuesto_beneficios"
    return "otros"


# --------------------------------------------------------------------- P&L


@router.get("/pnl")
async def pnl_detail(
    year: int,
    granularity: Literal["year", "quarter", "month"] = "month",
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Pérdidas y ganancias: PGC groups with per-account detail per period.

    Sign convention follows Holded: income positive, expenses negative
    (i.e. every cell is credit - debit of the P&L account).
    """
    if granularity == "year":
        columns = [str(year)]
    elif granularity == "quarter":
        columns = list(QUARTER_LABELS)
    else:
        columns = list(MONTH_LABELS)
    n_columns = len(columns)

    def column_index(day: date) -> int:
        if granularity == "year":
            return 0
        if granularity == "quarter":
            return (day.month - 1) // 3
        return day.month - 1

    rows = (await db.execute(
        select(
            JournalLine.account_code,
            JournalEntry.entry_date,
            func.coalesce(func.sum(JournalLine.debit), 0),
            func.coalesce(func.sum(JournalLine.credit), 0),
        )
        .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
        .where(JournalEntry.year == year)
        .group_by(JournalLine.account_code, JournalEntry.entry_date)
    )).all()

    accounts = {
        account.code: account
        for account in (await db.execute(
            select(ChartAccount).where(
                ChartAccount.code.in_({row[0] for row in rows}),
                ChartAccount.kind.in_(P_AND_L_KINDS),
            )
        )).scalars()
    } if rows else {}

    values_by_code: dict[str, list[Decimal]] = {}
    for code, entry_date, debit, credit in rows:
        if code not in accounts:
            continue  # balance-sheet accounts don't belong in the P&L
        per_column = values_by_code.setdefault(code, [ZERO] * n_columns)
        per_column[column_index(entry_date)] += as_decimal(credit) - as_decimal(debit)

    codes_by_group: dict[str, list[str]] = {}
    for code in sorted(values_by_code):
        codes_by_group.setdefault(_pnl_group_key(code), []).append(code)

    group_values: dict[str, list[Decimal]] = {key: [ZERO] * n_columns for key, _ in PNL_GROUPS}
    groups_out = []
    for key, title in PNL_GROUPS:
        codes = codes_by_group.get(key)
        if not codes:
            continue  # only groups with movement in the year
        totals = group_values[key]
        accounts_out = []
        for code in codes:
            values = values_by_code[code]
            for index, value in enumerate(values):
                totals[index] += value
            accounts_out.append({
                "code": code,
                "name": accounts[code].name,
                "values": [_fmt(value) for value in values],
                "total": _fmt(sum(values, ZERO)),
            })
        groups_out.append({
            "key": key,
            "title": title,
            "accounts": accounts_out,
            "values": [_fmt(value) for value in totals],
            "total": _fmt(sum(totals, ZERO)),
        })

    def combined(keys) -> list[Decimal]:
        out = [ZERO] * n_columns
        for key in keys:
            for index, value in enumerate(group_values[key]):
                out[index] += value
        return out

    operating = combined(OPERATING_KEYS)
    financial = combined(FINANCIAL_KEYS)
    pre_tax = [a + b for a, b in zip(operating, financial, strict=True)]
    tax = combined(TAX_KEYS)
    net = [a + b for a, b in zip(pre_tax, tax, strict=True)]

    def result_row(title: str, values: list[Decimal]) -> dict:
        return {"title": title, "values": [_fmt(v) for v in values],
                "total": _fmt(sum(values, ZERO))}

    return {
        "year": year,
        "granularity": granularity,
        "columns": columns,
        "groups": groups_out,
        "result_rows": [
            result_row("Resultado de explotación", operating),
            result_row("Resultado financiero", financial),
            result_row("Resultado antes de impuestos", pre_tax),
            result_row("Resultado del ejercicio", net),
        ],
    }


# ------------------------------------------------------------ balance sheet


@router.get("/balance")
async def balance_sheet(
    as_of: date | None = Query(None, alias="date"),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Balance de situación at a date (default today).

    Balances follow each account's natural side (asset: debit-credit;
    liability/equity: credit-debit). Income and expense movements are folded
    into patrimonio as "Resultado del ejercicio" (fiscal year of the date)
    plus "Resultados de ejercicios anteriores" for prior years, so
    activo == pasivo + patrimonio always holds without closing entries.
    """
    as_of = as_of or date.today()

    rows = (await db.execute(
        select(
            JournalLine.account_code,
            JournalEntry.year,
            func.coalesce(func.sum(JournalLine.debit), 0),
            func.coalesce(func.sum(JournalLine.credit), 0),
        )
        .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
        .where(JournalEntry.entry_date <= as_of)
        .group_by(JournalLine.account_code, JournalEntry.year)
    )).all()

    accounts = {
        account.code: account
        for account in (await db.execute(
            select(ChartAccount).where(ChartAccount.code.in_({row[0] for row in rows}))
        )).scalars()
    } if rows else {}

    balances: dict[str, Decimal] = {}
    current_result = ZERO
    prior_results = ZERO
    for code, entry_year, debit, credit in rows:
        account = accounts.get(code)
        if account is None:
            continue  # defensive: the journal service validates codes on write
        net_credit = as_decimal(credit) - as_decimal(debit)
        if account.kind in P_AND_L_KINDS:
            if entry_year == as_of.year:
                current_result += net_credit
            else:
                prior_results += net_credit
        elif account.kind == AccountKind.asset:
            balances[code] = balances.get(code, ZERO) - net_credit  # debit-positive
        else:  # liability / equity: credit-positive
            balances[code] = balances.get(code, ZERO) + net_credit

    def section_rows(kind: AccountKind) -> list[dict]:
        return [
            {"code": code, "name": accounts[code].name, "balance": _fmt(balance)}
            for code, balance in sorted(balances.items())
            if accounts[code].kind == kind and balance != ZERO
        ]

    activo_rows = section_rows(AccountKind.asset)
    pasivo_rows = section_rows(AccountKind.liability)
    patrimonio_rows = section_rows(AccountKind.equity)
    patrimonio_rows.append(
        {"code": None, "name": "Resultado del ejercicio", "balance": _fmt(current_result)}
    )
    if prior_results != ZERO:
        patrimonio_rows.append({
            "code": None, "name": "Resultados de ejercicios anteriores",
            "balance": _fmt(prior_results),
        })

    def section(rows_out: list[dict]) -> dict:
        total = sum((Decimal(row["balance"]) for row in rows_out), ZERO)
        return {"rows": rows_out, "total": _fmt(total)}

    return {
        "date": as_of.isoformat(),
        "activo": section(activo_rows),
        "pasivo": section(pasivo_rows),
        "patrimonio": section(patrimonio_rows),
    }


# ------------------------------------------------------------ trial balance


async def _sums_by_account(db: AsyncSession, *conditions) -> dict[str, tuple[Decimal, Decimal]]:
    """(debit, credit) sums per account code for journal entries matching conditions."""
    rows = (await db.execute(
        select(
            JournalLine.account_code,
            func.coalesce(func.sum(JournalLine.debit), 0),
            func.coalesce(func.sum(JournalLine.credit), 0),
        )
        .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
        .where(*conditions)
        .group_by(JournalLine.account_code)
    )).all()
    return {code: (as_decimal(debit), as_decimal(credit)) for code, debit, credit in rows}


@router.get("/trial-balance")
async def trial_balance(
    date_from: date | None = None,
    date_to: date | None = None,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Sumas y saldos for a date range.

    Movements before date_from are collapsed into an opening balance added to
    the sums on the account's net side, so totals always keep
    debit_sum == credit_sum. Rows include accounts with movement in the range
    or with a non-zero opening balance.
    """
    period_conditions = []
    if date_from is not None:
        period_conditions.append(JournalEntry.entry_date >= date_from)
    if date_to is not None:
        period_conditions.append(JournalEntry.entry_date <= date_to)
    period = await _sums_by_account(db, *period_conditions)

    opening: dict[str, tuple[Decimal, Decimal]] = {}
    if date_from is not None:
        opening = await _sums_by_account(db, JournalEntry.entry_date < date_from)

    codes = set(period) | set(opening)
    names = dict((await db.execute(
        select(ChartAccount.code, ChartAccount.name).where(ChartAccount.code.in_(codes))
    )).all()) if codes else {}

    rows_out = []
    totals = {"debit_sum": ZERO, "credit_sum": ZERO,
              "debit_balance": ZERO, "credit_balance": ZERO}
    for code in sorted(codes):
        period_debit, period_credit = period.get(code, (ZERO, ZERO))
        opening_debit, opening_credit = opening.get(code, (ZERO, ZERO))
        opening_net = opening_debit - opening_credit
        if period_debit == ZERO and period_credit == ZERO and opening_net == ZERO:
            continue  # no movement in range and no opening balance
        debit_sum = period_debit + (opening_net if opening_net > ZERO else ZERO)
        credit_sum = period_credit + (-opening_net if opening_net < ZERO else ZERO)
        balance = debit_sum - credit_sum
        debit_balance = balance if balance > ZERO else ZERO
        credit_balance = -balance if balance < ZERO else ZERO
        totals["debit_sum"] += debit_sum
        totals["credit_sum"] += credit_sum
        totals["debit_balance"] += debit_balance
        totals["credit_balance"] += credit_balance
        rows_out.append({
            "code": code,
            "name": names.get(code),
            "debit_sum": _fmt(debit_sum),
            "credit_sum": _fmt(credit_sum),
            "debit_balance": _fmt(debit_balance),
            "credit_balance": _fmt(credit_balance),
        })

    return {
        "date_from": date_from.isoformat() if date_from else None,
        "date_to": date_to.isoformat() if date_to else None,
        "rows": rows_out,
        "totals": {key: _fmt(value) for key, value in totals.items()},
    }
