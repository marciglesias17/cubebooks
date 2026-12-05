"""Treasury module: account balances summary, monthly cashflow and the
payments ledger (every bank movement with its reconciliation links)."""

import uuid
from datetime import date
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user
from app.db.models.banking import BankAccount, BankTransaction, TxStatus
from app.db.models.recon import Reconciliation
from app.db.models.users import User
from app.db.session import get_db
from app.modules.treasury import service

router = APIRouter(prefix="/treasury", tags=["treasury"])

# Statuses still waiting for reconciliation work
_OPEN_TX_STATUSES = (TxStatus.unmatched, TxStatus.suggested)


@router.get("/summary")
async def treasury_summary(
    _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Per-account balance (opening balance + non-deleted transactions, all
    statuses) and pending-reconciliation counts. The computed balance is also
    persisted into BankAccount.current_balance so other consumers (dashboard)
    stay in sync — a derived-cache refresh, not a business mutation, hence no
    audit entry.

    The opening balance covers what the account held before the imported history
    starts; without it the figure is short by a constant amount forever."""
    accounts = (
        await db.execute(select(BankAccount).order_by(BankAccount.name))
    ).scalars().all()
    aggregate = (await db.execute(
        select(
            BankTransaction.bank_account_id,
            func.coalesce(func.sum(BankTransaction.amount), 0).label("balance"),
            func.sum(
                case((BankTransaction.status.in_(_OPEN_TX_STATUSES), 1), else_=0)
            ).label("unmatched"),
        )
        .where(BankTransaction.deleted_at.is_(None))
        .group_by(BankTransaction.bank_account_id)
    )).all()
    balances = {row.bank_account_id: service.as_decimal(row.balance) for row in aggregate}
    unmatched = {row.bank_account_id: int(row.unmatched or 0) for row in aggregate}

    total_eur = Decimal("0")
    items = []
    for account in accounts:
        balance = (
            service.as_decimal(account.opening_balance)
            + balances.get(account.id, Decimal("0"))
        ).quantize(service.TWO_PLACES)
        account.current_balance = balance
        # Accounts in other currencies are excluded from the EUR total
        # (no FX conversion at this level).
        if account.currency == "EUR":
            total_eur += balance
        items.append({
            "id": str(account.id),
            "name": account.name,
            "kind": account.kind.value,
            "currency": account.currency,
            "iban": account.iban,
            "ledger_account_code": account.ledger_account_code,
            "balance": str(balance),
            "opening_balance": service.money(account.opening_balance),
            "opening_balance_date": (
                account.opening_balance_date.isoformat()
                if account.opening_balance_date else None
            ),
            "unmatched_count": unmatched.get(account.id, 0),
        })
    await db.commit()
    return {"total_balance_eur": service.money(total_eur), "accounts": items}


@router.get("/cashflow")
async def treasury_cashflow(
    months: int = Query(12, ge=1, le=120),
    year: int | None = Query(None, ge=2000, le=2100),
    account_id: uuid.UUID | None = None,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Inflow/outflow/net per calendar month for the last `months` months
    (including the current one) plus the cumulative balance at month end.
    Bucketing happens in Python so it is portable across SQLite/MySQL.

    Moving money between own accounts is not treasury flow: both legs of an
    internal transfer are dropped org-wide so they stop inflating inflow AND
    outflow by the same amount (net and closing balance were always right, the
    gross columns were not). This is the same netting /reports/spending already
    applies, via the same helper, so the two screens cannot disagree."""
    stmt = select(
        BankTransaction.id,
        BankTransaction.bank_account_id,
        BankTransaction.booking_date,
        BankTransaction.amount,
    ).where(BankTransaction.deleted_at.is_(None))
    if account_id is not None:
        stmt = stmt.where(BankTransaction.bank_account_id == account_id)
    rows = (await db.execute(stmt)).all()

    # Only org-wide: filtered to a single account a transfer IS a real movement
    # of that account's cash, and only one leg lives here — dropping it would
    # leave the running balance short by the transferred amount.
    if account_id is None:
        # Union of two criteria. The heuristic pairs opposite amounts across
        # accounts and needs no setup, so a freshly imported statement is right
        # immediately; the reconciliation links then catch accepted pairs booked
        # further apart than the heuristic's window.
        excluded = await service.excluded_transfer_ids(db, rows)
        rows = [row for row in rows if row.id not in excluded]

    flows = [(row.booking_date, row.amount) for row in rows]

    # The running balance starts from what the accounts already held before the
    # imported history, or every month closes short by that amount.
    opening_stmt = select(func.coalesce(func.sum(BankAccount.opening_balance), 0))
    if account_id is not None:
        opening_stmt = opening_stmt.where(BankAccount.id == account_id)
    opening = service.as_decimal((await db.execute(opening_stmt)).scalar())
    # A specific year renders its 12 calendar months; cumulative balance still
    # includes everything up to each month (carry-in from earlier years).
    if year is not None:
        return {"months": service.build_cashflow(flows, 12, date(year, 12, 31), opening)}
    return {"months": service.build_cashflow(flows, months, date.today(), opening)}


# Public reconciliation states of the payments ledger -> the raw TxStatus values
# behind each one. Both matched flavours collapse into a single "matched".
_PAYMENT_STATES: dict[str, tuple[TxStatus, ...]] = {
    "matched": (TxStatus.matched_auto, TxStatus.matched_manual),
    "suggested": (TxStatus.suggested,),
    "unmatched": (TxStatus.unmatched,),
    "excluded": (TxStatus.excluded,),
}
_STATE_BY_TX_STATUS = {
    raw: state for state, raws in _PAYMENT_STATES.items() for raw in raws
}


@router.get("/payments")
async def treasury_payments(
    date_from: date | None = None,
    date_to: date | None = None,
    direction: Literal["in", "out"] | None = None,
    status: Literal["matched", "suggested", "unmatched", "excluded"] | None = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Payments ledger: every non-deleted bank movement, newest first.

    A movement with reconciliation links yields one row per link (amount = the
    amount applied to that document); a movement without links yields a single
    row with its own absolute amount and no document. `status` is the
    movement's reconciliation state (matched / suggested / unmatched /
    excluded). Excluded movements are real money too, so they are listed and
    can be filtered like any other state."""
    conditions = [BankTransaction.deleted_at.is_(None)]
    if date_from is not None:
        conditions.append(BankTransaction.booking_date >= date_from)
    if date_to is not None:
        conditions.append(BankTransaction.booking_date <= date_to)
    if direction == "in":
        conditions.append(BankTransaction.amount > 0)
    elif direction == "out":
        conditions.append(BankTransaction.amount < 0)
    if status is not None:
        conditions.append(BankTransaction.status.in_(_PAYMENT_STATES[status]))

    link_join = Reconciliation.bank_transaction_id == BankTransaction.id

    total = (await db.execute(
        select(func.count())
        .select_from(BankTransaction)
        .outerjoin(Reconciliation, link_join)
        .where(*conditions)
    )).scalar() or 0

    rows = (await db.execute(
        select(BankTransaction, Reconciliation)
        .outerjoin(Reconciliation, link_join)
        .where(*conditions)
        # Ids break the ties (several movements on one day, several links on one
        # movement) so pages never repeat or skip a row.
        .order_by(
            BankTransaction.booking_date.desc(),
            BankTransaction.id.desc(),
            Reconciliation.created_at.desc(),
            Reconciliation.id.desc(),
        )
        .limit(limit)
        .offset(offset)
    )).all()

    labels = await service.payment_label_map(
        db, [link for _, link in rows if link is not None]
    )
    account_ids = {tx.bank_account_id for tx, _ in rows}
    account_names: dict[uuid.UUID, str] = {}
    if account_ids:
        account_names = dict((await db.execute(
            select(BankAccount.id, BankAccount.name)
            .where(BankAccount.id.in_(account_ids))
        )).all())

    items = [
        {
            # Link id for reconciled rows, movement id otherwise: unique per row
            "id": str(link.id if link is not None else tx.id),
            "transaction_id": str(tx.id),
            "date": tx.booking_date.isoformat(),
            "amount": service.money(
                link.amount_applied if link is not None else abs(tx.amount)
            ),
            "currency": tx.currency,
            "direction": "in" if tx.amount > 0 else "out",
            "status": _STATE_BY_TX_STATUS[tx.status],
            "tx_status": tx.status.value,
            "target_type": link.target_type.value if link is not None else None,
            "target_label": (
                service.resolve_label(link, labels) if link is not None else None
            ),
            "counterparty": tx.counterparty_name,
            "description": tx.description,
            "bank_account_id": str(tx.bank_account_id),
            "account_name": account_names.get(tx.bank_account_id),
            "matched_by": link.matched_by.value if link is not None else None,
            "explanation": link.explanation if link is not None else None,
        }
        for tx, link in rows
    ]
    return {"items": items, "total": int(total)}
