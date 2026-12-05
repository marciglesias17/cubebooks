"""Treasury computations: money formatting, monthly cashflow bucketing and
payment label resolution.

Month math is done in Python on plain (booking_date, amount) rows so it
behaves identically on SQLite (dev/tests) and MySQL (production), avoiding
DB-specific date functions.
"""

import uuid
from collections.abc import Iterable, Sequence
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.expenses import Expense
from app.db.models.invoicing import Invoice
from app.db.models.recon import Reconciliation, ReconTargetType

TWO_PLACES = Decimal("0.01")

# Widest gap between the two legs of the same internal transfer. Deliberately
# looser than the reconciliation engine's own window (3 days): here a false pair
# only nets two equal amounts out of a chart, it settles nothing.
TRANSFER_WINDOW_DAYS = 4


def internal_transfer_ids(rows) -> set:
    """Ids of movements that are the two legs of an internal transfer between
    the org's own accounts: an outflow paired with an inflow of the same amount
    in a *different* account within a few days. Such pairs net to zero, so
    counting them would inflate both cash-in and cash-out (the money never left
    the user's hands). rows: iterable of (id, account_id, booking_date, amount).
    """
    from collections import defaultdict

    inflows: dict[Decimal, list] = defaultdict(list)
    outflows = []
    for tid, account_id, booking_date, amount in rows:
        value = Decimal(str(amount))
        if value > 0:
            inflows[value].append((tid, account_id, booking_date))
        elif value < 0:
            outflows.append((tid, account_id, booking_date, -value))
    # Deterministic pairing: oldest outflow first, nearest eligible inflow.
    outflows.sort(key=lambda r: (r[2], str(r[0])))
    used: set = set()
    transfer_ids: set = set()
    for tid, account_id, booking_date, amount in outflows:
        best_id = None
        best_gap = TRANSFER_WINDOW_DAYS + 1
        for in_id, in_account, in_date in inflows.get(amount, ()):
            if in_id in used or in_account == account_id:
                continue
            gap = abs((in_date - booking_date).days)
            if gap <= TRANSFER_WINDOW_DAYS and gap < best_gap:
                best_id, best_gap = in_id, gap
        if best_id is not None:
            used.add(best_id)
            transfer_ids.add(tid)
            transfer_ids.add(best_id)
    return transfer_ids


async def excluded_transfer_ids(db: AsyncSession, rows) -> set:
    """Every movement that is internal cash shuffling rather than real flow.

    Union of both criteria so a report is right before anything is reconciled
    AND stays right for accepted pairs the heuristic's date window would miss.
    `rows` should cover a little more than the reported period, so a pair whose
    legs straddle the period boundary still pairs up."""
    return internal_transfer_ids(rows) | await reconciled_transfer_ids(db)


async def reconciled_transfer_ids(db: AsyncSession) -> set:
    """Movements explicitly settled as one leg of a PAIRED own-account transfer.

    Authoritative where the heuristic is not: an accepted pair counts however
    far apart the legs were booked. Single-sided marks (target_id NULL) are left
    out — the counterpart account is not tracked here, so that money really did
    leave and must keep showing as flow."""
    return set((await db.execute(
        select(Reconciliation.bank_transaction_id).where(
            Reconciliation.target_type == ReconTargetType.transfer,
            Reconciliation.target_id.is_not(None),
        )
    )).scalars().all())


def as_decimal(value) -> Decimal:
    """Coerce DB scalars (Decimal on MySQL, float on SQLite) to Decimal."""
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value if value is not None else 0))


def money(value) -> str:
    """API money convention: two-decimal string."""
    return str(as_decimal(value).quantize(TWO_PLACES))


def month_start(anchor: date, offset: int = 0) -> date:
    """First day of the month `offset` months away from `anchor`'s month."""
    index = anchor.year * 12 + anchor.month - 1 + offset
    return date(index // 12, index % 12 + 1, 1)


def build_cashflow(
    rows: Iterable[tuple[date, Decimal]], months: int, today: date,
    opening_balance: Decimal | None = None,
) -> list[dict]:
    """Bucket signed transaction amounts into the last `months` calendar
    months (including the current one) and carry a cumulative balance.

    `opening_balance` is what the accounts held before any imported movement;
    it seeds the running balance so month ends match the bank."""
    starts = [month_start(today, offset) for offset in range(-(months - 1), 1)]
    window_start = starts[0]
    window_end = month_start(today, 1)  # first day after the current month

    inflow = {start: Decimal("0") for start in starts}
    outflow = {start: Decimal("0") for start in starts}
    opening = as_decimal(opening_balance) if opening_balance is not None else Decimal("0")
    for booking_date, amount in rows:
        amount = as_decimal(amount)
        if booking_date < window_start:
            opening += amount
        elif booking_date < window_end:
            bucket = booking_date.replace(day=1)
            if amount >= 0:
                inflow[bucket] += amount
            else:
                outflow[bucket] -= amount
        # Rows dated after the current month are ignored entirely.

    result: list[dict] = []
    running = opening
    for start in starts:
        net = inflow[start] - outflow[start]
        running += net
        result.append({
            "month": f"{start.year:04d}-{start.month:02d}",
            "inflow": money(inflow[start]),
            "outflow": money(outflow[start]),
            "net": money(net),
            "balance_end": money(running),
        })
    return result


async def payment_label_map(
    db: AsyncSession, links: Sequence[Reconciliation]
) -> dict[tuple[ReconTargetType, uuid.UUID], str | None]:
    """Batch-resolve document labels for reconciliation targets."""
    invoice_ids = {
        link.target_id for link in links
        if link.target_type == ReconTargetType.invoice and link.target_id is not None
    }
    expense_ids = {
        link.target_id for link in links
        if link.target_type == ReconTargetType.expense and link.target_id is not None
    }
    labels: dict[tuple[ReconTargetType, uuid.UUID], str | None] = {}
    if invoice_ids:
        rows = await db.execute(
            select(Invoice.id, Invoice.full_number).where(Invoice.id.in_(invoice_ids))
        )
        for invoice_id, full_number in rows:
            labels[(ReconTargetType.invoice, invoice_id)] = full_number
    if expense_ids:
        rows = await db.execute(
            select(Expense.id, Expense.internal_number, Expense.supplier_invoice_number)
            .where(Expense.id.in_(expense_ids))
        )
        for expense_id, internal_number, supplier_number in rows:
            labels[(ReconTargetType.expense, expense_id)] = internal_number or supplier_number
    return labels


def resolve_label(
    link: Reconciliation,
    labels: dict[tuple[ReconTargetType, uuid.UUID], str | None],
) -> str | None:
    if link.target_type == ReconTargetType.writeoff:
        return link.writeoff_kind.value if link.writeoff_kind else "writeoff"
    if link.target_type == ReconTargetType.transfer:
        return "transfer"
    if link.target_id is None:
        return None
    return labels.get((link.target_type, link.target_id))
