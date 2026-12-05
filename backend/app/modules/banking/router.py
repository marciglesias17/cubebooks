import uuid
from datetime import date
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from pydantic import BaseModel, field_validator
from sqlalchemy import case, func, or_, select
from sqlalchemy import delete as sa_delete
from sqlalchemy import update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit
from app.core.deps import get_current_user, require_role
from app.core.errors import NotFoundError
from app.db.base import utcnow
from app.db.models.banking import (
    BankAccount,
    BankAccountKind,
    BankTransaction,
    CategoryRule,
    ImportBatch,
    ImportProfile,
    TxStatus,
)
from app.db.models.catalog import Category
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.modules.banking import categorize, importer

router = APIRouter(prefix="/banking", tags=["banking"])

accountant = require_role(UserRole.accountant)


# ---- Accounts ----


class AccountIn(BaseModel):
    name: str
    kind: BankAccountKind = BankAccountKind.bank
    currency: str = "EUR"
    iban: str | None = None
    default_import_profile_id: uuid.UUID | None = None
    ledger_account_code: str = "57200000"
    # What the account held before the imported history begins; the derived
    # balance is short by exactly this until it is set.
    opening_balance: Decimal = Decimal("0")
    opening_balance_date: date | None = None

    @field_validator("ledger_account_code", mode="before")
    @classmethod
    def _default_ledger_account(cls, value):
        # The form sends null/"" when the accounting-account field is left
        # blank; fall back to the default bank ledger account.
        return value or "57200000"


class AccountOut(AccountIn):
    id: uuid.UUID
    current_balance: Decimal
    model_config = {"from_attributes": True}


@router.get("/accounts", response_model=list[AccountOut])
async def list_accounts(_: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return (await db.execute(select(BankAccount).order_by(BankAccount.name))).scalars().all()


@router.post("/accounts", response_model=AccountOut, status_code=201)
async def create_account(
    body: AccountIn, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    row = BankAccount(**body.model_dump())
    db.add(row)
    await db.flush()
    await audit(db, user_id=user.id, entity="bank_account", entity_id=row.id, action="create",
                after={"name": row.name})
    await db.commit()
    return row


@router.put("/accounts/{account_id}", response_model=AccountOut)
async def update_account(
    account_id: uuid.UUID, body: AccountIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    row = await db.get(BankAccount, account_id)
    if row is None:
        raise NotFoundError("Account not found")
    # Partial update: only overwrite fields the caller actually sent, so a form
    # that edits just name/IBAN never resets kind, ledger account or import
    # profile back to their defaults.
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(row, field, value)
    await db.commit()
    return row


# ---- Import profiles ----


class ProfileIn(BaseModel):
    name: str
    bank_label: str | None = None
    column_mapping: dict
    date_format: str = "%Y-%m-%d"
    decimal_separator: str = "."
    delimiter: str = ","
    encoding: str = "utf-8"
    skip_rows: int = 0


class ProfileOut(ProfileIn):
    id: uuid.UUID
    is_builtin_seed: bool
    model_config = {"from_attributes": True}


@router.get("/profiles", response_model=list[ProfileOut])
async def list_profiles(_: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return (await db.execute(select(ImportProfile).order_by(ImportProfile.name))).scalars().all()


@router.post("/profiles", response_model=ProfileOut, status_code=201)
async def create_profile(
    body: ProfileIn, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    importer.validate_mapping(body.column_mapping)
    row = ImportProfile(**body.model_dump())
    db.add(row)
    await db.flush()
    await audit(db, user_id=user.id, entity="import_profile", entity_id=row.id, action="create",
                after={"name": row.name})
    await db.commit()
    return row


@router.put("/profiles/{profile_id}", response_model=ProfileOut)
async def update_profile(
    profile_id: uuid.UUID, body: ProfileIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    row = await db.get(ImportProfile, profile_id)
    if row is None:
        raise NotFoundError("Profile not found")
    importer.validate_mapping(body.column_mapping)
    for field, value in body.model_dump().items():
        setattr(row, field, value)
    await db.commit()
    return row


# ---- Import flow: preview (dry-run) then confirm ----


class BatchOut(BaseModel):
    id: uuid.UUID
    filename: str
    rows_total: int
    rows_imported: int
    rows_duplicated: int
    # Our figure vs the one the statement declares; None when it has no balance
    # column. Only the import response carries it, never the batch listing.
    balance_check: dict | None = None
    model_config = {"from_attributes": True}


@router.post("/accounts/{account_id}/import/preview", response_model=importer.ImportPreview)
async def preview_import(
    account_id: uuid.UUID,
    profile_id: uuid.UUID,
    file: UploadFile,
    _: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Dry-run: parse with the profile and show sample + errors, import nothing."""
    profile = await db.get(ImportProfile, profile_id)
    if profile is None:
        raise NotFoundError("Profile not found")
    content = await file.read()
    if len(content) > 20 * 1024 * 1024:
        raise HTTPException(413, "Statement file exceeds 20 MB")
    rows, errors = importer.parse_csv(profile, content)
    return importer.ImportPreview(
        rows_total=len(rows) + len(errors),
        rows_valid=len(rows),
        errors=errors[:50],
        sample=[row.model_dump(exclude={"raw"}, mode="json") for row in rows[:10]],
    )


@router.post("/accounts/{account_id}/import", response_model=BatchOut)
async def run_import(
    account_id: uuid.UUID,
    profile_id: uuid.UUID,
    file: UploadFile,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    account = await db.get(BankAccount, account_id)
    if account is None:
        raise NotFoundError("Account not found")
    profile = await db.get(ImportProfile, profile_id)
    if profile is None:
        raise NotFoundError("Profile not found")
    content = await file.read()
    if len(content) > 20 * 1024 * 1024:
        raise HTTPException(413, "Statement file exceeds 20 MB")
    rows, _errors = importer.parse_csv(profile, content)
    batch = await importer.import_rows(
        db, account, profile, rows, file.filename or "import.csv", content, user.id
    )
    await audit(db, user_id=user.id, entity="import_batch", entity_id=batch.id, action="import",
                after={"imported": batch.rows_imported, "duplicated": batch.rows_duplicated})
    await db.commit()
    balance_check = await importer.check_statement_balance(
        db, account, rows, profile.decimal_separator
    )
    # Same post-import automation as the wizard path (no-op for business orgs).
    await importer.enqueue_post_import(account.id)
    return BatchOut.model_validate(batch, from_attributes=True).model_copy(
        update={"balance_check": balance_check}
    )


@router.get("/accounts/{account_id}/batches", response_model=list[BatchOut])
async def list_batches(
    account_id: uuid.UUID, _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    stmt = select(ImportBatch).where(ImportBatch.bank_account_id == account_id).order_by(
        ImportBatch.created_at.desc()
    )
    return (await db.execute(stmt)).scalars().all()


# ---- Transactions ----


class TxOut(BaseModel):
    id: uuid.UUID
    bank_account_id: uuid.UUID
    booking_date: date
    amount: Decimal
    currency: str
    fee: Decimal | None
    counterparty_name: str | None
    counterparty_iban: str | None
    description: str | None
    structured_ref: str | None
    status: TxStatus
    suggestions: list | None
    category_id: uuid.UUID | None = None
    category_name: str | None = None
    model_config = {"from_attributes": True}


class TxSumOut(BaseModel):
    """Totals of the whole filtered set in one currency."""

    currency: str
    count: int
    inflow: Decimal
    outflow: Decimal  # negative
    net: Decimal


class TxPageOut(BaseModel):
    items: list[TxOut]
    total: int
    # One entry per currency: amounts in different currencies never add up.
    sums: list[TxSumOut] = []


@router.get("/transactions", response_model=TxPageOut)
async def list_transactions(
    account_id: uuid.UUID | None = None,
    status: TxStatus | None = None,
    category_id: uuid.UUID | None = None,
    uncategorized: bool = False,
    q: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    direction: Literal["in", "out"] | None = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Filtered transaction listing; total counts the whole filtered set."""
    conditions = [BankTransaction.deleted_at.is_(None)]
    if account_id is not None:
        conditions.append(BankTransaction.bank_account_id == account_id)
    if status is not None:
        conditions.append(BankTransaction.status == status)
    if category_id is not None:
        conditions.append(BankTransaction.category_id == category_id)
    if uncategorized:
        conditions.append(BankTransaction.category_id.is_(None))
    if q:
        pattern = f"%{q}%"
        conditions.append(or_(
            BankTransaction.description.ilike(pattern),
            BankTransaction.counterparty_name.ilike(pattern),
            BankTransaction.structured_ref.ilike(pattern),
        ))
    if date_from is not None:
        conditions.append(BankTransaction.booking_date >= date_from)
    if date_to is not None:
        conditions.append(BankTransaction.booking_date <= date_to)

    if direction == "in":
        conditions.append(BankTransaction.amount > 0)
    elif direction == "out":
        conditions.append(BankTransaction.amount < 0)

    total = (await db.execute(
        select(func.count()).select_from(BankTransaction).where(*conditions)
    )).scalar() or 0
    inflow = func.sum(case((BankTransaction.amount > 0, BankTransaction.amount), else_=0))
    outflow = func.sum(case((BankTransaction.amount < 0, BankTransaction.amount), else_=0))
    sums = [
        TxSumOut(
            currency=currency,
            count=int(count),
            inflow=total_in,
            outflow=total_out,
            net=total_in + total_out,
        )
        for currency, count, total_in, total_out in ((
            currency,
            count,
            Decimal(str(raw_in or 0)).quantize(Decimal("0.01")),
            Decimal(str(raw_out or 0)).quantize(Decimal("0.01")),
        ) for currency, count, raw_in, raw_out in (await db.execute(
            select(BankTransaction.currency, func.count(), inflow, outflow)
            .where(*conditions)
            .group_by(BankTransaction.currency)
            .order_by(BankTransaction.currency)
        )).all())
    ]
    rows = (await db.execute(
        select(BankTransaction, Category.name)
        .outerjoin(Category, Category.id == BankTransaction.category_id)
        .where(*conditions)
        # id breaks ties so pages stay stable within a day
        .order_by(BankTransaction.booking_date.desc(), BankTransaction.id.desc())
        .limit(limit)
        .offset(offset)
    )).all()
    items = []
    for tx, category_name in rows:
        item = TxOut.model_validate(tx)
        item.category_name = category_name
        items.append(item)
    return TxPageOut(items=items, total=int(total), sums=sums)


class TxCategorizeIn(BaseModel):
    """Personal-mode categorization of a movement. `{"category_id": null}`
    clears the category."""

    category_id: uuid.UUID | None = None


@router.patch("/transactions/{tx_id}", response_model=TxOut)
async def categorize_transaction(
    tx_id: uuid.UUID, body: TxCategorizeIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    tx = await db.get(BankTransaction, tx_id)
    if tx is None or tx.deleted_at is not None:
        raise NotFoundError("Transaction not found")
    category = None
    if body.category_id is not None:
        # Tenant-filtered get: a category from another organization is unfindable
        category = await db.get(Category, body.category_id)
        if category is None:
            raise NotFoundError("Category not found")
    tx.category_id = body.category_id
    await audit(db, user_id=user.id, entity="bank_transaction", entity_id=tx.id,
                action="categorize",
                after={"category_id": str(body.category_id) if body.category_id else None})
    await db.commit()
    out = TxOut.model_validate(tx)
    out.category_name = category.name if category else None
    return out


@router.delete("/transactions/{tx_id}")
async def soft_delete_transaction(
    tx_id: uuid.UUID, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    """Soft delete: the row keeps its dedupe hash so re-imports stay clean."""
    tx = await db.get(BankTransaction, tx_id)
    if tx is None:
        raise NotFoundError("Transaction not found")
    tx.deleted_at = utcnow()
    await audit(db, user_id=user.id, entity="bank_transaction", entity_id=tx.id, action="soft_delete")
    await db.commit()
    return {"ok": True}


class AutoCategorizeIn(BaseModel):
    account_id: uuid.UUID | None = None
    use_ai: bool = True
    ai_limit: int = 300  # cap AI per call; caller repeats while remaining > 0


class AutoCategorizeOut(BaseModel):
    # `categorized_rules` keeps its original meaning — every deterministic
    # (non-AI) categorization — so clients on the pre-org-rules response shape
    # still see the full count; `categorized_org_rules` is the learned-rules
    # subset of it.
    categorized_org_rules: int
    categorized_rules: int
    categorized_ai: int
    remaining: int
    ai_error: str | None = None


@router.post("/transactions/auto-categorize", response_model=AutoCategorizeOut)
async def auto_categorize(
    body: AutoCategorizeIn,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Hybrid categorization of uncategorized movements: the free merchant
    dictionary first, then Claude for the remainder (capped per call). AI failures
    (no key / budget exhausted) are reported without losing the rule matches.

    Shares its implementation with the post-import worker job, so the manual
    button and the automatic pass categorize identically."""
    result = await categorize.run_auto_categorize(
        db, account_id=body.account_id, use_ai=body.use_ai, ai_limit=body.ai_limit
    )
    await audit(db, user_id=user.id, entity="bank_transaction", entity_id=user.id,
                action="auto_categorize",
                after={"org_rules": result.org_rules, "rules": result.rules, "ai": result.ai})
    await db.commit()
    return AutoCategorizeOut(
        categorized_org_rules=result.org_rules,
        categorized_rules=result.org_rules + result.rules,
        categorized_ai=result.ai,
        remaining=result.remaining,
        ai_error=result.ai_error,
    )


# ---- Learned categorization rules ----


async def _matching_txs(db: AsyncSession, pattern: str) -> list[BankTransaction]:
    """Non-deleted movements the pattern matches (any categorization state),
    using the categorizer's own normalized per-field matching — so the preview
    counts and the retroactive apply see exactly the set a future auto-categorize
    pass would. (Matching in SQL would diverge: LIKE keeps wildcards and accents.)
    The select is tenant-filtered by the ORM listener, so the rows are org-safe."""
    txs = (await db.execute(
        select(BankTransaction).where(BankTransaction.deleted_at.is_(None))
    )).scalars().all()
    return [
        tx for tx in txs
        if categorize.pattern_matches(pattern, tx.counterparty_name, tx.description)
    ]


class RuleIn(BaseModel):
    pattern: str
    category_id: uuid.UUID
    apply_existing: bool = False
    # Also overwrite matching movements that already carry a DIFFERENT category
    # (fixing earlier AI/manual mistakes). Opt-in: the default never touches a
    # categorized movement.
    apply_categorized: bool = False

    @field_validator("pattern")
    @classmethod
    def normalize_pattern(cls, v: str) -> str:
        normalized = categorize.normalize_pattern(v)
        if len(normalized) < 3:
            raise ValueError("Pattern must be at least 3 characters")
        return normalized


class RuleOut(BaseModel):
    id: uuid.UUID
    pattern: str
    category_id: uuid.UUID
    category_name: str | None = None
    enabled: bool
    hits: int
    model_config = {"from_attributes": True}


class RuleCreateOut(RuleOut):
    applied_existing: int = 0       # uncategorized movements just categorized
    applied_recategorized: int = 0  # movements moved from another category


@router.get("/rules", response_model=list[RuleOut])
async def list_rules(
    _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    rows = (await db.execute(
        select(CategoryRule, Category.name)
        .join(Category, Category.id == CategoryRule.category_id)
        .order_by(CategoryRule.created_at.desc())
    )).all()
    out = []
    for rule, category_name in rows:
        item = RuleOut.model_validate(rule)
        item.category_name = category_name
        out.append(item)
    return out


@router.get("/rules/preview")
async def preview_rule(
    pattern: str,
    category_id: uuid.UUID | None = None,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """What a pattern would catch, shown in the confirm dialog before the rule
    is created: `matches` counts uncategorized movements; `recategorizable`
    counts those already carrying a category other than `category_id` (the
    rule's target), i.e. what the opt-in recategorize would overwrite."""
    normalized = categorize.normalize_pattern(pattern)
    if len(normalized) < 3:
        return {"matches": 0, "recategorizable": 0}
    matching = await _matching_txs(db, normalized)
    return {
        "matches": sum(1 for tx in matching if tx.category_id is None),
        "recategorizable": sum(
            1 for tx in matching
            if tx.category_id is not None and tx.category_id != category_id
        ),
    }


@router.post("/rules", response_model=RuleCreateOut, status_code=201)
async def create_rule(
    body: RuleIn, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    """Create a learned rule; with `apply_existing` it also categorizes the
    matching uncategorized movements right away, and with `apply_categorized`
    it additionally overwrites matching movements mis-filed under another
    category. Re-creating an existing pattern updates its category instead of
    failing — re-teaching, not duplicating."""
    category = await db.get(Category, body.category_id)
    if category is None:
        raise NotFoundError("Category not found")

    rule = (await db.execute(
        select(CategoryRule).where(CategoryRule.pattern == body.pattern)
    )).scalar_one_or_none()
    if rule is None:
        rule = CategoryRule(pattern=body.pattern, category_id=body.category_id)
        db.add(rule)
    else:
        rule.category_id = body.category_id
        rule.enabled = True
    await db.flush()

    applied = recategorized = 0
    if body.apply_existing or body.apply_categorized:
        matching = await _matching_txs(db, body.pattern)
        to_update: list[uuid.UUID] = []
        if body.apply_existing:
            uncat = [tx.id for tx in matching if tx.category_id is None]
            applied = len(uncat)
            to_update += uncat
        if body.apply_categorized:
            recat = [
                tx.id for tx in matching
                if tx.category_id is not None and tx.category_id != body.category_id
            ]
            recategorized = len(recat)
            to_update += recat
        if to_update:
            # Single bulk UPDATE instead of per-row ORM flushes. The ids come
            # from a tenant-filtered select, so the statement stays org-safe
            # even though the tenancy listener only guards SELECTs.
            await db.execute(
                sa_update(BankTransaction)
                .where(BankTransaction.id.in_(to_update))
                .values(category_id=body.category_id)
                .execution_options(synchronize_session=False)
            )
        rule.hits += applied + recategorized

    await audit(db, user_id=user.id, entity="category_rule", entity_id=rule.id,
                action="create",
                after={"pattern": body.pattern, "category_id": str(body.category_id),
                       "applied_existing": applied,
                       "applied_recategorized": recategorized})
    await db.commit()
    out = RuleCreateOut.model_validate(rule)
    out.category_name = category.name
    out.applied_existing = applied
    out.applied_recategorized = recategorized
    return out


class RulePatch(BaseModel):
    pattern: str | None = None
    category_id: uuid.UUID | None = None
    enabled: bool | None = None


@router.patch("/rules/{rule_id}", response_model=RuleOut)
async def update_rule(
    rule_id: uuid.UUID, body: RulePatch,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    rule = await db.get(CategoryRule, rule_id)
    if rule is None:
        raise NotFoundError("Rule not found")
    if body.pattern is not None:
        normalized = categorize.normalize_pattern(body.pattern)
        if len(normalized) < 3:
            raise HTTPException(422, "Pattern must be at least 3 characters")
        rule.pattern = normalized
    if body.category_id is not None:
        if await db.get(Category, body.category_id) is None:
            raise NotFoundError("Category not found")
        rule.category_id = body.category_id
    if body.enabled is not None:
        rule.enabled = body.enabled
    await audit(db, user_id=user.id, entity="category_rule", entity_id=rule.id,
                action="update")
    await db.commit()
    category = await db.get(Category, rule.category_id)
    out = RuleOut.model_validate(rule)
    out.category_name = category.name if category else None
    return out


@router.delete("/rules/{rule_id}")
async def delete_rule(
    rule_id: uuid.UUID, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    rule = await db.get(CategoryRule, rule_id)
    if rule is None:
        raise NotFoundError("Rule not found")
    await db.delete(rule)
    await audit(db, user_id=user.id, entity="category_rule", entity_id=rule_id,
                action="delete")
    await db.commit()
    return {"ok": True}


class PurgeOut(BaseModel):
    deleted: int
    kept_reconciled: int


@router.delete("/accounts/{account_id}/transactions", response_model=PurgeOut)
async def purge_account_transactions(
    account_id: uuid.UUID, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    """Empty an account's movements so a bad import can be redone from scratch.

    Hard delete (unlike the per-row soft delete) so the dedupe hashes and the
    import-batch file shas are gone and the same file re-imports cleanly.
    Reconciled movements are preserved — they back posted journal entries — and
    reported back; import batches left with no rows are removed too."""
    from app.db.models.recon import Reconciliation

    account = await db.get(BankAccount, account_id)
    if account is None:
        raise NotFoundError("Account not found")

    account_tx_ids = (await db.execute(
        select(BankTransaction.id).where(BankTransaction.bank_account_id == account_id)
    )).scalars().all()
    reconciled = set((await db.execute(select(Reconciliation.bank_transaction_id))).scalars().all())
    kept_ids = [tid for tid in account_tx_ids if tid in reconciled]

    del_conditions = [BankTransaction.bank_account_id == account_id]
    if kept_ids:
        del_conditions.append(BankTransaction.id.notin_(kept_ids))
    result = await db.execute(sa_delete(BankTransaction).where(*del_conditions))
    deleted = result.rowcount or 0

    # Remove import batches that no longer reference any transaction so the same
    # statement file is not rejected as a duplicate on re-import.
    used_batches = set((await db.execute(
        select(BankTransaction.import_batch_id).where(
            BankTransaction.bank_account_id == account_id,
            BankTransaction.import_batch_id.is_not(None),
        )
    )).scalars().all())
    orphan_batches = [
        bid for bid in (await db.execute(
            select(ImportBatch.id).where(ImportBatch.bank_account_id == account_id)
        )).scalars().all()
        if bid not in used_batches
    ]
    if orphan_batches:
        await db.execute(sa_delete(ImportBatch).where(ImportBatch.id.in_(orphan_batches)))

    await audit(db, user_id=user.id, entity="bank_account", entity_id=account_id,
                action="purge_transactions", after={"deleted": deleted, "kept": len(kept_ids)})
    await db.commit()
    return PurgeOut(deleted=deleted, kept_reconciled=len(kept_ids))
