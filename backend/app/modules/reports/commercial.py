"""Commercial and bank analytics (sales, purchases, bank flows). Built by agents."""

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user
from app.db.models.banking import BankAccount, BankTransaction
from app.db.models.catalog import Category
from app.db.models.contacts import Contact
from app.db.models.expenses import Expense
from app.db.models.invoicing import Invoice, InvoiceKind, InvoiceStatus
from app.db.models.users import User
from app.db.session import get_db

router = APIRouter(prefix="/analytics/commercial", tags=["analytics"])

TWO_PLACES = Decimal("0.01")
ZERO = Decimal("0")

# Documents that never count towards sales figures
EXCLUDED_INVOICE_STATUSES = (InvoiceStatus.draft, InvoiceStatus.voided)


def _money(value) -> str:
    return str(Decimal(str(value or 0)).quantize(TWO_PLACES))


def _month_key(day: date) -> str:
    return day.strftime("%Y-%m")


def _months_payload(buckets: dict[str, dict[str, Decimal]]) -> list[dict]:
    """Serialize {month: {field: Decimal}} buckets sorted chronologically."""
    return [
        {"month": month, **{field: _money(value) for field, value in sums.items()}}
        for month, sums in sorted(buckets.items())
    ]


@router.get("/sales")
async def sales_analytics(
    date_from: date | None = None,
    date_to: date | None = None,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Sales grouped by customer and by month over issued documents.

    Drafts and voided documents are excluded; credit notes subtract from the
    rectified amounts (net revenue), while the `invoices` counter only counts
    kind=invoice documents.
    """
    conditions = [
        Invoice.kind.in_((InvoiceKind.invoice, InvoiceKind.credit_note)),
        Invoice.status.notin_(EXCLUDED_INVOICE_STATUSES),
    ]
    if date_from is not None:
        conditions.append(Invoice.issue_date >= date_from)
    if date_to is not None:
        conditions.append(Invoice.issue_date <= date_to)

    rows = (await db.execute(
        select(
            Invoice.contact_id, Contact.legal_name, Invoice.kind,
            Invoice.issue_date, Invoice.subtotal, Invoice.total,
        )
        .join(Contact, Contact.id == Invoice.contact_id)
        .where(*conditions)
    )).all()

    customers: dict = {}
    months: dict[str, dict[str, Decimal]] = {}
    for contact_id, name, kind, issue_date, subtotal, total in rows:
        sign = Decimal("-1") if kind == InvoiceKind.credit_note else Decimal("1")
        subtotal = sign * Decimal(str(subtotal))
        total = sign * Decimal(str(total))

        entry = customers.setdefault(
            contact_id, {"name": name, "invoices": 0, "subtotal": ZERO, "total": ZERO}
        )
        if kind == InvoiceKind.invoice:
            entry["invoices"] += 1
        entry["subtotal"] += subtotal
        entry["total"] += total

        if issue_date is not None:
            bucket = months.setdefault(_month_key(issue_date), {"subtotal": ZERO, "total": ZERO})
            bucket["subtotal"] += subtotal
            bucket["total"] += total

    by_customer = [
        {
            "contact_id": str(contact_id),
            "name": entry["name"],
            "invoices": entry["invoices"],
            "subtotal": _money(entry["subtotal"]),
            "total": _money(entry["total"]),
        }
        for contact_id, entry in customers.items()
    ]
    by_customer.sort(key=lambda row: Decimal(row["total"]), reverse=True)

    return {"by_customer": by_customer, "by_month": _months_payload(months)}


@router.get("/purchases")
async def purchases_analytics(
    date_from: date | None = None,
    date_to: date | None = None,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Purchases grouped by supplier, category and month over expenses.

    Merchant-only expenses (no supplier contact) group under the merchant
    name; uncategorized expenses bucket under category_id/name null.
    """
    conditions = []
    if date_from is not None:
        conditions.append(Expense.issue_date >= date_from)
    if date_to is not None:
        conditions.append(Expense.issue_date <= date_to)

    rows = (await db.execute(
        select(
            Expense.contact_id, Contact.legal_name, Expense.merchant,
            Expense.category_id, Category.name,
            Expense.issue_date, Expense.subtotal, Expense.total,
        )
        .outerjoin(Contact, Contact.id == Expense.contact_id)
        .outerjoin(Category, Category.id == Expense.category_id)
        .where(*conditions)
    )).all()

    suppliers: dict = {}
    categories: dict = {}
    months: dict[str, dict[str, Decimal]] = {}
    for contact_id, legal_name, merchant, category_id, category_name, issue_date, subtotal, total in rows:
        subtotal = Decimal(str(subtotal))
        total = Decimal(str(total))

        # Contact-backed expenses group by contact; the rest by merchant name
        supplier_key = contact_id if contact_id is not None else (None, merchant)
        supplier = suppliers.setdefault(supplier_key, {
            "contact_id": str(contact_id) if contact_id else None,
            "name": legal_name if contact_id else merchant,
            "count": 0, "subtotal": ZERO, "total": ZERO,
        })
        supplier["count"] += 1
        supplier["subtotal"] += subtotal
        supplier["total"] += total

        category = categories.setdefault(category_id, {
            "category_id": str(category_id) if category_id else None,
            "name": category_name, "total": ZERO,
        })
        category["total"] += total

        if issue_date is not None:
            bucket = months.setdefault(_month_key(issue_date), {"subtotal": ZERO, "total": ZERO})
            bucket["subtotal"] += subtotal
            bucket["total"] += total

    by_supplier = [
        {**entry, "subtotal": _money(entry["subtotal"]), "total": _money(entry["total"])}
        for entry in suppliers.values()
    ]
    by_supplier.sort(key=lambda row: Decimal(row["total"]), reverse=True)

    by_category = [
        {**entry, "total": _money(entry["total"])} for entry in categories.values()
    ]
    by_category.sort(key=lambda row: Decimal(row["total"]), reverse=True)

    return {
        "by_supplier": by_supplier,
        "by_category": by_category,
        "by_month": _months_payload(months),
    }


@router.get("/bank-flows")
async def bank_flows(
    date_from: date | None = None,
    date_to: date | None = None,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Money in/out/net per bank account per month (Holded's "Entradas y
    salidas de banco"). Soft-deleted transactions are excluded; month
    bucketing happens in Python for SQLite/MySQL portability.
    """
    accounts = (await db.execute(
        select(BankAccount).order_by(BankAccount.name)
    )).scalars().all()

    conditions = [BankTransaction.deleted_at.is_(None)]
    if date_from is not None:
        conditions.append(BankTransaction.booking_date >= date_from)
    if date_to is not None:
        conditions.append(BankTransaction.booking_date <= date_to)

    rows = (await db.execute(
        select(
            BankTransaction.bank_account_id,
            BankTransaction.booking_date,
            BankTransaction.amount,
        ).where(*conditions)
    )).all()

    flows: dict = {}
    for account_id, booking_date, amount in rows:
        buckets = flows.setdefault(account_id, {})
        bucket = buckets.setdefault(_month_key(booking_date), {"in": ZERO, "out": ZERO})
        value = Decimal(str(amount))
        if value > 0:
            bucket["in"] += value
        else:
            bucket["out"] += -value

    payload = []
    for account in accounts:
        buckets = flows.get(account.id, {})
        months = [
            {
                "month": month,
                "in": _money(sums["in"]),
                "out": _money(sums["out"]),
                "net": _money(sums["in"] - sums["out"]),
            }
            for month, sums in sorted(buckets.items())
        ]
        total_in = sum((sums["in"] for sums in buckets.values()), ZERO)
        total_out = sum((sums["out"] for sums in buckets.values()), ZERO)
        payload.append({
            "account_id": str(account.id),
            "name": account.name,
            "currency": account.currency,
            "months": months,
            "totals": {
                "in": _money(total_in),
                "out": _money(total_out),
                "net": _money(total_in - total_out),
            },
        })

    return {"accounts": payload}
