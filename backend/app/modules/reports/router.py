"""Dashboard summary and accountant-facing reports/exports."""

import csv
import io
import re
import uuid
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user
from app.core.spreadsheet import neutralize_cell as _safe
from app.db.models.banking import BankAccount, BankTransaction, TxStatus
from app.db.models.catalog import Category
from app.db.models.contacts import Contact
from app.db.models.expenses import Expense, ExpenseDocStatus, ExpenseDocument, ExpenseStatus
from app.db.models.invoicing import Invoice, InvoiceKind, InvoiceStatus
from app.db.models.users import User
from app.db.session import get_db
from app.modules.banking.merchants import normalize_merchant
from app.modules.treasury import service as treasury_service
from app.modules.treasury.service import internal_transfer_ids

router = APIRouter(prefix="/reports", tags=["reports"])

OPEN_STATUSES = (
    InvoiceStatus.issued, InvoiceStatus.sent,
    InvoiceStatus.partially_paid, InvoiceStatus.overdue,
)

TWO_PLACES = Decimal("0.01")


def _money(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(TWO_PLACES)


def _add_months(day: date, delta: int) -> date:
    """First day of the month `delta` months away from `day`."""
    month_index = day.year * 12 + (day.month - 1) + delta
    return date(month_index // 12, month_index % 12 + 1, 1)


# Counterparty text that marks a movement as an account transfer, not spending.
_TRANSFER_HINT = re.compile(r"transfer|traspas|transferenc", re.IGNORECASE)


def _same_merchant(a: str, b: str) -> bool:
    """True when two merchant keys denote the same merchant, tolerating bank
    truncation ('CRISTINA FONT IMMOBILIARI' vs '…IMMOBILIARIA')."""
    short, long = sorted((a, b), key=len)
    return short == long or (len(short) >= 6 and long.startswith(short))


def _consolidate_subscriptions(rows: list[dict]) -> list[dict]:
    """Collapse duplicate lines into one per merchant. Two (merchant, amount)
    groups merge when they are the same merchant AND either the same amount (a
    bank-truncated name variant) or their months do not overlap (a price change
    over time — e.g. a rent increase). Different amounts in overlapping months
    stay separate: those are concurrent subscriptions (e.g. two insurance
    policies). The surviving line shows the most recent price and the union of
    active months."""
    buckets: list[dict] = []
    for r in sorted(rows, key=lambda r: -len(r["months"])):
        target = None
        for b in buckets:
            if _same_merchant(r["merchant"], b["merchant"]) and (
                r["amount"] == b["amount"] or r["months"].isdisjoint(b["months"])
            ):
                target = b
                break
        if target is None:
            buckets.append({
                "merchant": r["merchant"], "amount": r["amount"],
                "months": set(r["months"]), "last_date": r["last_date"],
            })
            continue
        target["months"] |= r["months"]
        if r["last_date"] > target["last_date"]:
            target["last_date"] = r["last_date"]
            target["amount"] = r["amount"]  # show the current price
            if len(r["merchant"]) > len(target["merchant"]):
                target["merchant"] = r["merchant"]
    buckets.sort(key=lambda b: (-len(b["months"]), b["merchant"]))
    return [
        {
            "counterparty_name": b["merchant"],
            "amount": str((-b["amount"]).quantize(TWO_PLACES)),
            "occurrences": len(b["months"]),
            "last_date": b["last_date"].isoformat(),
        }
        for b in buckets
    ]


# Spending reports and the treasury cashflow must agree on what counts as
# real money in/out, so both net internal transfers out through the same
# helper. It lives in the treasury service; kept under the old private name
# here because that is what this module's callers and tests use.
_internal_transfer_ids = internal_transfer_ids


@router.get("/dashboard")
async def dashboard(_: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    today = date.today()
    month_start = today.replace(day=1)

    async def scalar(stmt):
        return (await db.execute(stmt)).scalar() or 0

    receivable = await scalar(
        select(func.coalesce(func.sum(Invoice.total), 0)).where(
            Invoice.kind == InvoiceKind.invoice, Invoice.status.in_(OPEN_STATUSES)
        )
    )
    payable = await scalar(
        select(func.coalesce(func.sum(Expense.total), 0)).where(
            Expense.status == ExpenseStatus.pending
        )
    )
    month_income = await scalar(
        select(func.coalesce(func.sum(Invoice.total), 0)).where(
            Invoice.kind == InvoiceKind.invoice,
            Invoice.status.in_(OPEN_STATUSES + (InvoiceStatus.paid,)),
            Invoice.issue_date >= month_start,
        )
    )
    month_expenses = await scalar(
        select(func.coalesce(func.sum(Expense.total), 0)).where(Expense.issue_date >= month_start)
    )
    pending_review = await scalar(
        select(func.count()).select_from(ExpenseDocument).where(
            ExpenseDocument.status == ExpenseDocStatus.pending_review
        )
    )
    unmatched = await scalar(
        select(func.count()).select_from(BankTransaction).where(
            BankTransaction.deleted_at.is_(None),
            BankTransaction.status.in_((TxStatus.unmatched, TxStatus.suggested)),
        )
    )
    accounts = (await db.execute(select(BankAccount))).scalars().all()

    return {
        "receivable_total": str(receivable),
        "payable_total": str(payable),
        "month_income": str(month_income),
        "month_expenses": str(month_expenses),
        "pending_review_count": int(pending_review),
        "unmatched_transactions": int(unmatched),
        "accounts": [
            {"id": str(a.id), "name": a.name, "currency": a.currency, "balance": str(a.current_balance)}
            for a in accounts
        ],
    }


def _bucket_series(rows, start: date, end: date) -> tuple[str, list[dict]]:
    """Money in/out over [start, end] at a granularity that keeps the chart
    readable: days for a month or less, weeks up to about six months, months
    beyond. Empty buckets are emitted as zeros so gaps stay visible.
    rows: iterable of (booking_date, amount), transfers already removed."""
    span = (end - start).days + 1
    if span <= 31:
        granularity = "day"
    elif span <= 186:
        granularity = "week"
    else:
        granularity = "month"

    def key_of(day: date) -> date:
        if granularity == "day":
            return day
        if granularity == "week":
            return day - timedelta(days=day.weekday())  # ISO week starts Monday
        return day.replace(day=1)

    buckets: dict[date, dict[str, Decimal]] = {}
    cursor = key_of(start)
    while cursor <= end:
        buckets[cursor] = {"in": Decimal("0"), "out": Decimal("0")}
        if granularity == "day":
            cursor += timedelta(days=1)
        elif granularity == "week":
            cursor += timedelta(days=7)
        else:
            cursor = _add_months(cursor, 1)

    for booking_date, amount in rows:
        bucket = buckets.get(key_of(booking_date))
        if bucket is None:  # defensive: a row outside [start, end]
            continue
        value = Decimal(str(amount))
        if value > 0:
            bucket["in"] += value
        else:
            bucket["out"] += -value

    series = [
        {"bucket": day.isoformat(), "in": str(sums["in"].quantize(TWO_PLACES)),
         "out": str(sums["out"].quantize(TWO_PLACES))}
        for day, sums in sorted(buckets.items())
    ]
    return granularity, series


@router.get("/spending")
async def spending(
    date_from: date | None = None,
    date_to: date | None = None,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Spending analytics over the ACTIVE organization's bank movements.

    Personal-mode centrepiece, but works for any organization kind:
    - by_category: debits grouped by movement category (uncategorized bucketed
      under category_name null), positive totals, date-filtered.
    - series/granularity/totals: money in/out over the FILTERED period, bucketed
      by day, week or month depending on how long that period is.
    - monthly: money in/out per month for the last 12 months, always relative to
      today and independent of the date filter. Kept alongside `series` on
      purpose: the dashboard has no date filter and wants a fixed 12-month view.
    - subscriptions: recurring debits — same counterparty and amount seen in
      at least two distinct months within the filtered set.

    Transfers between the organization's own accounts are excluded from all of
    them: that money never left, and a single 10k transfer otherwise dwarfs a
    personal report's real spending.
    """
    debit_conditions = [BankTransaction.deleted_at.is_(None), BankTransaction.amount < 0]
    if date_from is not None:
        debit_conditions.append(BankTransaction.booking_date >= date_from)
    if date_to is not None:
        debit_conditions.append(BankTransaction.booking_date <= date_to)

    # ---- Own-account transfers, excluded from everything below ----
    # Detection runs on a window widened by the pairing tolerance so a pair
    # whose legs sit on either side of the filter boundary is still recognised.
    pad = timedelta(days=treasury_service.TRANSFER_WINDOW_DAYS)
    detect_conditions = [BankTransaction.deleted_at.is_(None)]
    if date_from is not None:
        detect_conditions.append(BankTransaction.booking_date >= date_from - pad)
    if date_to is not None:
        detect_conditions.append(BankTransaction.booking_date <= date_to + pad)
    detect_rows = (await db.execute(
        select(
            BankTransaction.id,
            BankTransaction.bank_account_id,
            BankTransaction.booking_date,
            BankTransaction.amount,
        ).where(*detect_conditions)
    )).all()
    transfer_ids = await treasury_service.excluded_transfer_ids(db, detect_rows)

    # ---- Debits by category ----
    # Grouped in Python rather than SQL: the per-row transfer exclusion would
    # otherwise need the whole id set inlined into the query.
    category_names = dict(
        (await db.execute(select(Category.id, Category.name))).all()
    )
    debit_rows = (await db.execute(
        select(
            BankTransaction.id,
            BankTransaction.category_id,
            BankTransaction.amount,
        ).where(*debit_conditions)
    )).all()
    category_totals: dict[uuid.UUID | None, Decimal] = defaultdict(Decimal)
    for tid, category_id, amount in debit_rows:
        if tid in transfer_ids:
            continue
        category_totals[category_id] += Decimal(str(amount))
    by_category = [
        {
            "category_id": str(category_id) if category_id else None,
            "category_name": category_names.get(category_id),
            "total": str(-_money(total)),  # debits are negative: report positive spending
        }
        for category_id, total in category_totals.items()
    ]
    by_category.sort(key=lambda row: Decimal(row["total"]), reverse=True)

    # ---- Monthly in/out, last 12 months (aggregated in Python: portable
    # month bucketing across SQLite and MySQL) ----
    today = date.today()
    window_start = _add_months(today, -11)
    monthly_buckets: dict[str, dict[str, Decimal]] = {
        _add_months(today, offset).strftime("%Y-%m"): {"in": Decimal("0"), "out": Decimal("0")}
        for offset in range(-11, 1)
    }
    monthly_rows = (await db.execute(
        select(
            BankTransaction.id,
            BankTransaction.bank_account_id,
            BankTransaction.booking_date,
            BankTransaction.amount,
        ).where(
            BankTransaction.deleted_at.is_(None),
            BankTransaction.booking_date >= window_start,
            BankTransaction.booking_date < _add_months(today, 1),
        )
    )).all()
    # Money moved between the org's own accounts is not real cash in/out.
    # Detected over its own 12-month rows: this window is independent of the
    # filter, so the padded set computed above does not necessarily cover it.
    monthly_transfer_ids = await treasury_service.excluded_transfer_ids(db, monthly_rows)
    for tid, _account_id, booking_date, amount in monthly_rows:
        if tid in monthly_transfer_ids:
            continue
        bucket = monthly_buckets[booking_date.strftime("%Y-%m")]
        value = Decimal(str(amount))
        if value > 0:
            bucket["in"] += value
        else:
            bucket["out"] += -value
    monthly = [
        {"month": month, "in": str(sums["in"].quantize(TWO_PLACES)),
         "out": str(sums["out"].quantize(TWO_PLACES))}
        for month, sums in monthly_buckets.items()
    ]

    # ---- In/out over the FILTERED period, at an adaptive granularity ----
    series_end = date_to or today
    series_start = date_from or _add_months(series_end, -11).replace(day=1)
    if series_start > series_end:
        series_start = series_end
    series_rows = [
        (row.booking_date, row.amount)
        for row in detect_rows
        if row.id not in transfer_ids and series_start <= row.booking_date <= series_end
    ]
    granularity, series = _bucket_series(series_rows, series_start, series_end)
    totals = {
        "in": str(_money(sum((a for _d, a in series_rows if a > 0), Decimal("0")))),
        "out": str(-_money(sum((a for _d, a in series_rows if a < 0), Decimal("0")))),
    }

    # ---- Subscriptions: same merchant + amount in >= 2 distinct months ----
    # Group by a *normalized* merchant, not the raw counterparty: banks append a
    # per-transaction reference to card descriptors ("VISA Spotify P28BBDEA98/")
    # so the raw string differs every month and exact-string grouping never fires
    # for Netflix/Spotify/etc. normalize_merchant strips scheme prefix, ref token
    # and location suffix so those movements collapse to one key.
    sub_rows = (await db.execute(
        select(
            BankTransaction.counterparty_name,
            BankTransaction.amount,
            BankTransaction.booking_date,
        ).where(*debit_conditions, BankTransaction.counterparty_name.is_not(None))
    )).all()
    # Measure each merchant's overall frequency first: a real subscription bills
    # about once a month. A merchant charged several times a month (food delivery
    # or shops like Glovo) is recurring *spending*, not a subscription,
    # even when one order amount happens to repeat across months — exclude it.
    parsed: list[tuple[str, Decimal, date]] = []
    merchant_months: dict[str, set] = defaultdict(set)
    merchant_count: dict[str, int] = defaultdict(int)
    for counterparty, amount, booking_date in sub_rows:
        # A transfer to your own/another account ("Transferència-…") is not a
        # subscription even when it recurs for the same amount.
        if _TRANSFER_HINT.search(counterparty or ""):
            continue
        merchant = normalize_merchant(counterparty)
        if merchant is None:
            continue
        parsed.append((merchant, Decimal(str(amount)), booking_date))
        merchant_months[merchant].add((booking_date.year, booking_date.month))
        merchant_count[merchant] += 1

    groups: dict[tuple[str, Decimal], dict] = {}
    for merchant, amount, booking_date in parsed:
        if merchant_count[merchant] > len(merchant_months[merchant]) * 1.5:
            continue  # too many charges per month -> spending, not a subscription
        key = (merchant, amount)
        group = groups.setdefault(
            key, {"months": set(), "occurrences": 0, "last_date": booking_date}
        )
        group["months"].add((booking_date.year, booking_date.month))
        group["occurrences"] += 1
        group["last_date"] = max(group["last_date"], booking_date)
    raw_subs = [
        {"merchant": merchant, "amount": amount,
         "months": group["months"], "last_date": group["last_date"]}
        for (merchant, amount), group in groups.items()
        if len(group["months"]) >= 2
    ]
    subscriptions = _consolidate_subscriptions(raw_subs)

    return {
        "by_category": by_category,
        "series": series,
        "granularity": granularity,
        "period": {"from": series_start.isoformat(), "to": series_end.isoformat()},
        "totals": totals,
        "monthly": monthly,
        "subscriptions": subscriptions,
    }


@router.get("/tax-summary")
async def tax_summary(
    year: int = Query(ge=2000, le=2100), quarter: int | None = Query(default=None, ge=1, le=4),
    _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """IGI charged (sales) vs IGI borne (purchases) for a period — the report
    the gestor needs each quarter."""
    if quarter:
        start = date(year, 3 * (quarter - 1) + 1, 1)
        end = date(year + 1, 1, 1) if quarter == 4 else date(year, 3 * quarter + 1, 1)
    else:
        start, end = date(year, 1, 1), date(year + 1, 1, 1)

    charged = (await db.execute(
        select(func.coalesce(func.sum(Invoice.tax_total), 0)).where(
            Invoice.kind == InvoiceKind.invoice,
            Invoice.status != InvoiceStatus.draft,
            Invoice.status != InvoiceStatus.voided,
            Invoice.issue_date >= start, Invoice.issue_date < end,
        )
    )).scalar() or 0
    borne = (await db.execute(
        select(func.coalesce(func.sum(Expense.tax_total), 0)).where(
            Expense.issue_date >= start, Expense.issue_date < end
        )
    )).scalar() or 0
    return {
        "period": {"from": str(start), "to": str(end)},
        "tax_charged": str(charged),
        "tax_borne": str(borne),
        "net": str(charged - borne),
    }


@router.get("/pnl")
async def profit_and_loss(
    year: int = Query(ge=2000, le=2100),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Simple cash-basis P&L by expense category."""
    start, end = date(year, 1, 1), date(year + 1, 1, 1)
    income = (await db.execute(
        select(func.coalesce(func.sum(Invoice.subtotal), 0)).where(
            Invoice.kind == InvoiceKind.invoice,
            Invoice.status.notin_((InvoiceStatus.draft, InvoiceStatus.voided)),
            Invoice.issue_date >= start, Invoice.issue_date < end,
        )
    )).scalar() or 0
    by_category = (await db.execute(
        select(Category.name, func.coalesce(func.sum(Expense.subtotal), 0))
        .join(Expense, Expense.category_id == Category.id)
        .where(Expense.issue_date >= start, Expense.issue_date < end)
        .group_by(Category.name)
        .order_by(func.sum(Expense.subtotal).desc())
    )).all()
    uncategorized = (await db.execute(
        select(func.coalesce(func.sum(Expense.subtotal), 0)).where(
            Expense.category_id.is_(None), Expense.issue_date >= start, Expense.issue_date < end
        )
    )).scalar() or 0
    total_expenses = sum((row[1] for row in by_category), uncategorized)
    return {
        "year": year,
        "income": str(income),
        "expenses_by_category": [{"category": name, "total": str(total)} for name, total in by_category]
        + ([{"category": "(sin categoría)", "total": str(uncategorized)}] if uncategorized else []),
        "total_expenses": str(total_expenses),
        "result": str(income - total_expenses),
    }


@router.get("/export/invoices.csv")
async def export_invoices_csv(
    year: int = Query(ge=2000, le=2100),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Issued-invoices book as CSV (for the gestor)."""
    start, end = date(year, 1, 1), date(year + 1, 1, 1)
    rows = (await db.execute(
        select(Invoice, Contact.legal_name, Contact.tax_id)
        .join(Contact, Contact.id == Invoice.contact_id)
        .where(
            Invoice.status.notin_((InvoiceStatus.draft, InvoiceStatus.voided)),
            Invoice.issue_date >= start, Invoice.issue_date < end,
        )
        .order_by(Invoice.issue_date, Invoice.full_number)
    )).all()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["numero", "fecha", "cliente", "nrt", "tipo", "base", "impuesto", "total", "estado"])
    for invoice, name, tax_id in rows:
        writer.writerow([_safe(c) for c in [
            invoice.full_number, invoice.issue_date, name, tax_id or "",
            invoice.kind.value, invoice.subtotal, invoice.tax_total, invoice.total,
            invoice.status.value,
        ]])
    return Response(
        buffer.getvalue(), media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=facturas-{year}.csv"},
    )


@router.get("/export/expenses.csv")
async def export_expenses_csv(
    year: int = Query(ge=2000, le=2100),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    start, end = date(year, 1, 1), date(year + 1, 1, 1)
    rows = (await db.execute(
        select(Expense, Contact.legal_name, Contact.tax_id, Category.name)
        .join(Contact, Contact.id == Expense.contact_id)
        .outerjoin(Category, Category.id == Expense.category_id)
        .where(Expense.issue_date >= start, Expense.issue_date < end)
        .order_by(Expense.issue_date)
    )).all()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["fecha", "proveedor", "nrt", "num_factura", "categoria", "base", "impuesto",
                     "total", "estado"])
    for expense, name, tax_id, category in rows:
        writer.writerow([_safe(c) for c in [
            expense.issue_date, name, tax_id or "", expense.supplier_invoice_number or "",
            category or "", expense.subtotal, expense.tax_total, expense.total,
            expense.status.value,
        ]])
    return Response(
        buffer.getvalue(), media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=gastos-{year}.csv"},
    )
