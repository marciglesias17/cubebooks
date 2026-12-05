"""Accounting endpoints: chart of accounts, journal, account ledger and
trial balance. Amounts are Decimal end-to-end (serialized as strings)."""

import uuid
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.audit import audit
from app.core.deps import get_current_user, require_business_org, require_role
from app.core.errors import ConflictError, NotFoundError
from app.db.models.accounting import (
    AccountKind,
    ChartAccount,
    JournalEntry,
    JournalLine,
    JournalSource,
)
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.modules.accounting import service
from app.modules.accounting.service import TWO_PLACES, as_decimal

router = APIRouter(prefix="/accounting", tags=["accounting"],
                   dependencies=[Depends(require_business_org)])

accountant = require_role(UserRole.accountant)
admin = require_role(UserRole.admin)

# Debit-positive kinds; the rest (liability/equity/income) are credit-positive
_DEBIT_POSITIVE = (AccountKind.asset, AccountKind.expense)


def _q2(value) -> Decimal:
    return as_decimal(value).quantize(TWO_PLACES)


def _signed(debit: Decimal, credit: Decimal, kind: AccountKind) -> Decimal:
    """Movement signed by the account's natural balance side."""
    if kind in _DEBIT_POSITIVE:
        return debit - credit
    return credit - debit


# ---------------------------------------------------------------- accounts


class AccountIn(BaseModel):
    code: str
    name: str
    kind: AccountKind
    is_active: bool = True


class AccountOut(AccountIn):
    id: uuid.UUID
    model_config = {"from_attributes": True}


@router.get("/accounts", response_model=list[AccountOut])
async def list_accounts(_: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    stmt = select(ChartAccount).order_by(ChartAccount.code)
    return (await db.execute(stmt)).scalars().all()


async def _assert_code_free(db: AsyncSession, code: str, exclude_id: uuid.UUID | None = None) -> None:
    stmt = select(ChartAccount.id).where(ChartAccount.code == code)
    if exclude_id is not None:
        stmt = stmt.where(ChartAccount.id != exclude_id)
    if (await db.execute(stmt)).scalar_one_or_none() is not None:
        raise ConflictError(f"Account code {code} already exists")


@router.post("/accounts", response_model=AccountOut, status_code=201)
async def create_account(
    body: AccountIn, user: User = Depends(admin), db: AsyncSession = Depends(get_db)
):
    await _assert_code_free(db, body.code)
    account = ChartAccount(**body.model_dump())
    db.add(account)
    await db.flush()
    await audit(db, user_id=user.id, entity="chart_account", entity_id=account.id,
                action="create", after={"code": account.code, "name": account.name})
    await db.commit()
    return account


@router.put("/accounts/{account_id}", response_model=AccountOut)
async def update_account(
    account_id: uuid.UUID, body: AccountIn,
    user: User = Depends(admin), db: AsyncSession = Depends(get_db),
):
    account = await db.get(ChartAccount, account_id)
    if account is None:
        raise NotFoundError("Account not found")
    await _assert_code_free(db, body.code, exclude_id=account.id)
    before = {"code": account.code, "name": account.name,
              "kind": account.kind.value, "is_active": account.is_active}
    account.code = body.code
    account.name = body.name
    account.kind = body.kind
    account.is_active = body.is_active
    await audit(db, user_id=user.id, entity="chart_account", entity_id=account.id,
                action="update", before=before, after=body.model_dump(mode="json"))
    await db.commit()
    return account


# ----------------------------------------------------------------- journal


class JournalLineOut(BaseModel):
    account_code: str
    account_name: str | None
    debit: Decimal
    credit: Decimal
    description: str | None
    contact_id: uuid.UUID | None


class JournalEntryOut(BaseModel):
    id: uuid.UUID
    year: int
    entry_number: int
    entry_date: date
    description: str
    source: JournalSource
    reverses_entry_id: uuid.UUID | None
    lines: list[JournalLineOut]


class JournalPageOut(BaseModel):
    items: list[JournalEntryOut]
    total: int


async def _account_names(db: AsyncSession, codes: set[str]) -> dict[str, str]:
    if not codes:
        return {}
    rows = (await db.execute(
        select(ChartAccount.code, ChartAccount.name).where(ChartAccount.code.in_(codes))
    )).all()
    return dict(rows)


def _entry_out(entry: JournalEntry, names: dict[str, str]) -> JournalEntryOut:
    return JournalEntryOut(
        id=entry.id,
        year=entry.year,
        entry_number=entry.entry_number,
        entry_date=entry.entry_date,
        description=entry.description,
        source=entry.source,
        reverses_entry_id=entry.reverses_entry_id,
        lines=[
            JournalLineOut(
                account_code=line.account_code,
                account_name=names.get(line.account_code),
                debit=_q2(line.debit),
                credit=_q2(line.credit),
                description=line.description,
                contact_id=line.contact_id,
            )
            for line in entry.lines
        ],
    )


@router.get("/journal", response_model=JournalPageOut)
async def list_journal(
    date_from: date | None = None,
    date_to: date | None = None,
    source: JournalSource | None = None,
    q: str | None = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conditions = []
    if date_from is not None:
        conditions.append(JournalEntry.entry_date >= date_from)
    if date_to is not None:
        conditions.append(JournalEntry.entry_date <= date_to)
    if source is not None:
        conditions.append(JournalEntry.source == source)
    if q:
        conditions.append(JournalEntry.description.ilike(f"%{q}%"))

    total = (await db.execute(
        select(func.count()).select_from(JournalEntry).where(*conditions)
    )).scalar() or 0

    entries = (await db.execute(
        select(JournalEntry)
        .options(selectinload(JournalEntry.lines))
        .where(*conditions)
        .order_by(JournalEntry.entry_date.desc(), JournalEntry.entry_number.desc())
        .limit(limit)
        .offset(offset)
    )).scalars().all()

    names = await _account_names(
        db, {line.account_code for entry in entries for line in entry.lines}
    )
    return JournalPageOut(items=[_entry_out(e, names) for e in entries], total=int(total))


class ManualLineIn(BaseModel):
    account_code: str
    debit: Decimal = Decimal("0")
    credit: Decimal = Decimal("0")
    description: str | None = None


class ManualEntryIn(BaseModel):
    entry_date: date
    description: str
    lines: list[ManualLineIn]


@router.post("/journal", response_model=JournalEntryOut, status_code=201)
async def create_manual_entry(
    body: ManualEntryIn, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    entry = await service.create_entry(
        db,
        entry_date=body.entry_date,
        description=body.description,
        source=JournalSource.manual,
        lines=[line.model_dump() for line in body.lines],
    )
    await audit(db, user_id=user.id, entity="journal_entry", entity_id=entry.id, action="create",
                after={"year": entry.year, "entry_number": entry.entry_number})
    await db.commit()
    names = await _account_names(db, {line.account_code for line in entry.lines})
    return _entry_out(entry, names)


# ------------------------------------------------------------------ ledger


class AccountBriefOut(BaseModel):
    code: str
    name: str
    kind: AccountKind


class LedgerItemOut(BaseModel):
    entry_date: date
    entry_number: int
    description: str | None
    debit: Decimal
    credit: Decimal
    balance: Decimal


class LedgerOut(BaseModel):
    account: AccountBriefOut
    opening_balance: Decimal
    items: list[LedgerItemOut]
    sum_debit: Decimal
    sum_credit: Decimal
    closing_balance: Decimal


@router.get("/ledger", response_model=LedgerOut)
async def account_ledger(
    account_code: str,
    date_from: date | None = None,
    date_to: date | None = None,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Account statement with running balance. Movements before date_from are
    collapsed into the opening balance."""
    account = (await db.execute(
        select(ChartAccount).where(ChartAccount.code == account_code)
    )).scalar_one_or_none()
    if account is None:
        raise NotFoundError("Account not found")

    rows = (await db.execute(
        select(JournalLine, JournalEntry)
        .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
        .where(JournalLine.account_code == account_code)
        .order_by(JournalEntry.entry_date, JournalEntry.entry_number, JournalLine.position)
    )).all()

    opening = Decimal("0")
    balance = Decimal("0")
    sum_debit = Decimal("0")
    sum_credit = Decimal("0")
    items: list[LedgerItemOut] = []
    for line, entry in rows:
        debit, credit = as_decimal(line.debit), as_decimal(line.credit)
        movement = _signed(debit, credit, account.kind)
        if date_from is not None and entry.entry_date < date_from:
            opening += movement
            balance += movement
            continue
        if date_to is not None and entry.entry_date > date_to:
            continue
        balance += movement
        sum_debit += debit
        sum_credit += credit
        items.append(LedgerItemOut(
            entry_date=entry.entry_date,
            entry_number=entry.entry_number,
            description=line.description or entry.description,
            debit=_q2(debit),
            credit=_q2(credit),
            balance=_q2(balance),
        ))
    return LedgerOut(
        account=AccountBriefOut(code=account.code, name=account.name, kind=account.kind),
        opening_balance=_q2(opening),
        items=items,
        sum_debit=_q2(sum_debit),
        sum_credit=_q2(sum_credit),
        closing_balance=_q2(balance),
    )


# ----------------------------------------------------------- trial balance


class TrialBalanceRowOut(BaseModel):
    code: str
    name: str | None
    kind: AccountKind | None
    debit_total: Decimal
    credit_total: Decimal
    balance: Decimal


class TrialBalanceOut(BaseModel):
    rows: list[TrialBalanceRowOut]
    sum_debit: Decimal
    sum_credit: Decimal


@router.get("/trial-balance", response_model=TrialBalanceOut)
async def trial_balance(
    year: int, _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Per-account debit/credit totals for a fiscal year (accounts with
    movement only). A balanced journal yields sum_debit == sum_credit."""
    aggregates = (await db.execute(
        select(
            JournalLine.account_code,
            func.coalesce(func.sum(JournalLine.debit), 0).label("debit_total"),
            func.coalesce(func.sum(JournalLine.credit), 0).label("credit_total"),
        )
        .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
        .where(JournalEntry.year == year)
        .group_by(JournalLine.account_code)
        .order_by(JournalLine.account_code)
    )).all()

    accounts = {
        account.code: account
        for account in (await db.execute(
            select(ChartAccount).where(
                ChartAccount.code.in_({row.account_code for row in aggregates})
            )
        )).scalars()
    } if aggregates else {}

    rows: list[TrialBalanceRowOut] = []
    sum_debit = Decimal("0")
    sum_credit = Decimal("0")
    for aggregate in aggregates:
        debit = as_decimal(aggregate.debit_total)
        credit = as_decimal(aggregate.credit_total)
        account = accounts.get(aggregate.account_code)
        kind = account.kind if account else None
        balance = _signed(debit, credit, kind) if kind is not None else debit - credit
        sum_debit += debit
        sum_credit += credit
        rows.append(TrialBalanceRowOut(
            code=aggregate.account_code,
            name=account.name if account else None,
            kind=kind,
            debit_total=_q2(debit),
            credit_total=_q2(credit),
            balance=_q2(balance),
        ))
    return TrialBalanceOut(rows=rows, sum_debit=_q2(sum_debit), sum_credit=_q2(sum_credit))
