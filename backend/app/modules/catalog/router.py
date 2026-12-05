"""Catalog endpoints: taxes, categories, number series, payment methods — all panel-editable."""

import uuid
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit
from app.core.deps import get_current_user, require_role
from app.core.errors import ConflictError, InvalidStateError, NotFoundError
from app.db.models.banking import BankTransaction, CategoryRule
from app.db.models.catalog import (
    Category,
    CategoryKind,
    NumberSeries,
    SeriesDocType,
    Tax,
    TaxKind,
)
from app.db.models.contacts import Contact
from app.db.models.expenses import Expense
from app.db.models.orgs import Organization
from app.db.models.paymethods import PaymentMethod, PaymentMethodKind
from app.db.models.recon import Reconciliation, ReconciliationRule
from app.db.models.services import Service
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.db.tenancy import require_current_org
from app.modules.banking import categorize

router = APIRouter(prefix="/catalog", tags=["catalog"])

accountant = require_role(UserRole.accountant)
admin = require_role(UserRole.admin)


# ---- Taxes ----


class TaxIn(BaseModel):
    name: str
    rate: Decimal
    kind: TaxKind = TaxKind.igi
    valid_from: date | None = None
    valid_to: date | None = None
    is_default: bool = False


class TaxOut(TaxIn):
    id: uuid.UUID
    model_config = {"from_attributes": True}


@router.get("/taxes", response_model=list[TaxOut])
async def list_taxes(_: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return (await db.execute(select(Tax).order_by(Tax.rate))).scalars().all()


@router.post("/taxes", response_model=TaxOut, status_code=201)
async def create_tax(body: TaxIn, user: User = Depends(admin), db: AsyncSession = Depends(get_db)):
    row = Tax(**body.model_dump())
    db.add(row)
    await db.flush()
    await audit(db, user_id=user.id, entity="tax", entity_id=row.id, action="create",
                after={"name": row.name, "rate": str(row.rate)})
    await db.commit()
    return row


@router.put("/taxes/{tax_id}", response_model=TaxOut)
async def update_tax(
    tax_id: uuid.UUID, body: TaxIn, user: User = Depends(admin), db: AsyncSession = Depends(get_db)
):
    row = await db.get(Tax, tax_id)
    if row is None:
        raise NotFoundError("Tax not found")
    for field, value in body.model_dump().items():
        setattr(row, field, value)
    await audit(db, user_id=user.id, entity="tax", entity_id=row.id, action="update",
                after={"name": row.name, "rate": str(row.rate)})
    await db.commit()
    return row


# ---- Categories ----


class CategoryIn(BaseModel):
    parent_id: uuid.UUID | None = None
    name: str
    kind: CategoryKind
    account_code: str | None = None


class CategoryOut(BaseModel):
    # Declared on its own (not inheriting CategoryIn) so input rules never apply
    # to rows read back from the database: legacy names must keep serializing.
    id: uuid.UUID
    parent_id: uuid.UUID | None = None
    name: str
    kind: CategoryKind
    account_code: str | None = None
    model_config = {"from_attributes": True}


class CategoryUsage(BaseModel):
    transactions: int = 0
    rules: int = 0
    expenses: int = 0
    contacts: int = 0
    services: int = 0
    recon_rules: int = 0
    reconciliations: int = 0
    total: int = 0


class CategoryUsageOut(CategoryOut):
    builtin: bool
    usage: CategoryUsage


class CategoryMoved(BaseModel):
    transactions: int = 0
    rules: int = 0
    expenses: int = 0
    contacts: int = 0
    services: int = 0
    recon_rules: int = 0
    reconciliations: int = 0


class CategoryDeleteOut(BaseModel):
    deleted: bool
    merged_into: uuid.UUID | None
    moved: CategoryMoved


# Keys of `reconciliation_rules.actions` that hold a category id: `set_category`
# is what the panel writes, `set_category_id` the legacy write-off key.
_RECON_CATEGORY_KEYS = ("set_category", "set_category_id")
_RESERVED_NAME_KEY = "sin categoria"
_NAME_MAX = Category.name.type.length
_ACCOUNT_CODE_MAX = Category.account_code.type.length

# Counter -> (singular, plural), in the order they are listed to the user
_USAGE_LABELS: tuple[tuple[str, str, str], ...] = (
    ("transactions", "movimiento", "movimientos"),
    ("rules", "regla", "reglas"),
    ("expenses", "gasto", "gastos"),
    ("contacts", "contacto", "contactos"),
    ("services", "servicio", "servicios"),
    ("recon_rules", "regla de conciliación", "reglas de conciliación"),
    ("reconciliations", "conciliación", "conciliaciones"),
)


def category_name_key(name: str | None) -> str:
    """Identity of a category name for the duplicate guard: accents stripped,
    lowercase, whitespace collapsed. Stricter than the categorizer (which only
    lowercases) on purpose, so two names a person reads as the same never coexist."""
    return " ".join(categorize._norm(name).split())


def _clean_name(raw: str) -> str:
    name = " ".join((raw or "").split())
    if not name:
        raise InvalidStateError("El nombre es obligatorio")
    if len(name) > _NAME_MAX:
        raise InvalidStateError(f"El nombre no puede superar {_NAME_MAX} caracteres")
    if category_name_key(name) == _RESERVED_NAME_KEY:
        raise InvalidStateError("«Sin categoría» es un nombre reservado")
    return name


def _clean_account_code(raw: str | None) -> str | None:
    code = (raw or "").strip() or None
    if code is not None and len(code) > _ACCOUNT_CODE_MAX:
        raise InvalidStateError(
            f"La cuenta contable no puede superar {_ACCOUNT_CODE_MAX} caracteres"
        )
    return code


def _snapshot(row: Category) -> dict:
    return {"name": row.name, "kind": row.kind.value, "account_code": row.account_code}


async def _load_category(
    db: AsyncSession, category_id: uuid.UUID, detail: str = "Category not found"
) -> Category:
    # A SELECT (not db.get) so the tenant listener always applies: a category of
    # another organization is indistinguishable from a missing one.
    row = (
        await db.execute(select(Category).where(Category.id == category_id))
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError(detail)
    return row


_BUSY_DETAIL = "Las categorías se están modificando ahora mismo; vuelve a intentarlo"


def _is_lock_conflict(exc: OperationalError) -> bool:
    """True when the statement lost a lock race rather than hit a real fault:
    MySQL 1205 (lock wait timeout) / 1213 (deadlock), or SQLite's busy error."""
    args = getattr(exc.orig, "args", ())
    if args and args[0] in (1205, 1213):
        return True
    return "database is locked" in str(exc.orig).lower()


async def _busy_conflict(db: AsyncSession, exc: OperationalError) -> ConflictError:
    """Roll back and turn a lost lock race into a retryable 409; anything else
    is re-raised untouched."""
    await db.rollback()
    if not _is_lock_conflict(exc):
        raise exc
    return ConflictError(_BUSY_DETAIL)


async def _lock_category_names(db: AsyncSession) -> None:
    """Serialize category creates/renames of the active organization, so the
    name check below and the write that follows cannot interleave with another
    request (there is no unique index: names are compared accent-insensitively
    in Python and legacy duplicates are tolerated).

    A no-op UPDATE of the organization row rather than SELECT ... FOR UPDATE:
    it takes the row lock on MySQL and the write lock on SQLite, which ignores
    FOR UPDATE. Tenant tables hold no foreign key to organizations, so nothing
    else waits on this row. Released by the caller's commit or rollback."""
    table = Organization.__table__
    await db.execute(
        table.update()
        .where(table.c.id == require_current_org())
        # updated_at named explicitly so its onupdate default does not bump it
        .values(name=table.c.name, updated_at=table.c.updated_at)
    )


async def _assert_category_name_free(
    db: AsyncSession, name: str, exclude_id: uuid.UUID | None = None
) -> None:
    """Income and expense share one namespace: the categorizer and the AI pass
    resolve categories by name across both kinds."""
    key = category_name_key(name)
    # A locking read: under MySQL's REPEATABLE READ a plain SELECT would answer
    # from the snapshot taken before _lock_category_names was granted and miss
    # the category another request has just committed.
    rows = (
        await db.execute(select(Category.id, Category.name).with_for_update(read=True))
    ).all()
    for other_id, other_name in rows:
        if other_id != exclude_id and category_name_key(other_name) == key:
            raise ConflictError(f"Ya existe una categoría llamada «{other_name}»")


def _count_label(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


async def _category_usage(
    db: AsyncSession, only: uuid.UUID | None = None
) -> dict[uuid.UUID, dict[str, int]]:
    """References per category, one grouped query per table (no N+1). `only`
    narrows every query to a single category."""
    org = require_current_org()
    usage: dict[uuid.UUID, dict[str, int]] = {}

    def bump(category_id: uuid.UUID, counter: str, count: int) -> None:
        counters = usage.setdefault(category_id, {})
        counters[counter] = counters.get(counter, 0) + count

    sources = (
        ("transactions", BankTransaction, BankTransaction.category_id,
         (BankTransaction.deleted_at.is_(None),)),
        ("rules", CategoryRule, CategoryRule.category_id, ()),
        ("expenses", Expense, Expense.category_id, ()),
        ("contacts", Contact, Contact.default_category_id, ()),
        ("services", Service, Service.category_id, ()),
        ("reconciliations", Reconciliation, Reconciliation.writeoff_category_id, ()),
    )
    for counter, model, column, extra in sources:
        stmt = (
            select(column, func.count())
            .where(model.organization_id == org, column.is_not(None), *extra)
            .group_by(column)
        )
        if only is not None:
            stmt = stmt.where(column == only)
        for category_id, count in (await db.execute(stmt)).all():
            bump(category_id, counter, count)

    # JSON actions cannot be grouped portably: count them in Python
    for rule in (await db.execute(select(ReconciliationRule))).scalars().all():
        for category_id in _recon_rule_categories(rule):
            if only is None or category_id == only:
                bump(category_id, "recon_rules", 1)
    return usage


def _recon_rule_categories(rule: ReconciliationRule) -> set[uuid.UUID]:
    """Category ids a reconciliation rule points at (a rule counts once per
    category even when both keys name it)."""
    found: set[uuid.UUID] = set()
    actions = rule.actions if isinstance(rule.actions, dict) else {}
    for key in _RECON_CATEGORY_KEYS:
        value = actions.get(key)
        if not value:
            continue
        try:
            found.add(uuid.UUID(str(value).strip().lower()))
        except ValueError:
            continue
    return found


def _usage_model(counters: dict[str, int] | None) -> CategoryUsage:
    counters = counters or {}
    values = {name: counters.get(name, 0) for name, _, _ in _USAGE_LABELS}
    return CategoryUsage(**values, total=sum(values.values()))


@router.get("/categories", response_model=list[CategoryOut])
async def list_categories(
    kind: CategoryKind | None = None,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Category).order_by(Category.name)
    if kind is not None:
        stmt = stmt.where(Category.kind == kind)
    return (await db.execute(stmt)).scalars().all()


# Declared before the /{category_id} routes so "usage" is never read as an id
@router.get("/categories/usage", response_model=list[CategoryUsageOut])
async def list_categories_usage(
    _: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Every category with where it is used, for the management screen."""
    rows = (await db.execute(select(Category).order_by(Category.name))).scalars().all()
    usage = await _category_usage(db)
    dictionary = categorize.dictionary_category_names()
    return [
        CategoryUsageOut(
            id=row.id,
            parent_id=row.parent_id,
            name=row.name,
            kind=row.kind,
            account_code=row.account_code,
            builtin=row.name.lower() in dictionary,
            usage=_usage_model(usage.get(row.id)),
        )
        for row in rows
    ]


@router.post("/categories", response_model=CategoryOut, status_code=201)
async def create_category(
    body: CategoryIn, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    name = _clean_name(body.name)
    account_code = _clean_account_code(body.account_code)
    try:
        await _lock_category_names(db)
        await _assert_category_name_free(db, name)
        if body.parent_id is not None:
            await _load_category(db, body.parent_id, "La categoría superior no existe")
        row = Category(
            parent_id=body.parent_id, name=name, kind=body.kind, account_code=account_code
        )
        db.add(row)
        await db.flush()
        await audit(db, user_id=user.id, entity="category", entity_id=row.id, action="create",
                    after=_snapshot(row))
        await db.commit()
    except OperationalError as exc:
        raise await _busy_conflict(db, exc) from None
    return row


@router.put("/categories/{category_id}", response_model=CategoryOut)
async def update_category(
    category_id: uuid.UUID, body: CategoryIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    row = await _load_category(db, category_id)
    name = _clean_name(body.name)
    account_code = _clean_account_code(body.account_code)
    try:
        # Only when the identity changes: legacy duplicates must stay editable
        if category_name_key(name) != category_name_key(row.name):
            await _lock_category_names(db)
            await _assert_category_name_free(db, name, exclude_id=row.id)
        if body.parent_id is not None:
            if body.parent_id == row.id:
                raise InvalidStateError("Una categoría no puede colgar de sí misma")
            await _load_category(db, body.parent_id, "La categoría superior no existe")

        if body.kind != row.kind:
            # Expenses only take expense categories and services only income ones;
            # bank movements, rules and contacts work with either kind.
            org = require_current_org()
            if body.kind == CategoryKind.income:
                used = (await db.execute(
                    select(func.count()).select_from(Expense)
                    .where(Expense.organization_id == org, Expense.category_id == row.id)
                )).scalar_one()
                if used:
                    verb = "usa" if used == 1 else "usan"
                    raise ConflictError(
                        f"No se puede cambiar a ingreso: la {verb} "
                        f"{_count_label(used, 'gasto', 'gastos')}"
                    )
            else:
                used = (await db.execute(
                    select(func.count()).select_from(Service)
                    .where(Service.organization_id == org, Service.category_id == row.id)
                )).scalar_one()
                if used:
                    verb = "usa" if used == 1 else "usan"
                    raise ConflictError(
                        f"No se puede cambiar a gasto: la {verb} "
                        f"{_count_label(used, 'servicio', 'servicios')}"
                    )

        before = _snapshot(row)
        row.parent_id = body.parent_id
        row.name = name
        row.kind = body.kind
        row.account_code = account_code
        await audit(db, user_id=user.id, entity="category", entity_id=row.id, action="update",
                    before=before, after=_snapshot(row))
        await db.commit()
    except OperationalError as exc:
        raise await _busy_conflict(db, exc) from None
    return row


@router.delete("/categories/{category_id}", response_model=CategoryDeleteOut)
async def delete_category(
    category_id: uuid.UUID,
    merge_into: uuid.UUID | None = None,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Delete a category. One in use is never dropped on its own: `merge_into`
    names the category that inherits every reference (movements, rules,
    expenses, contact defaults, services, reconciliation rules and write-offs)."""
    source = await _load_category(db, category_id)
    target: Category | None = None
    if merge_into is not None:
        if merge_into == source.id:
            raise InvalidStateError("No se puede fusionar una categoría consigo misma")
        target = await _load_category(db, merge_into, "La categoría de destino no existe")
        if target.kind != source.kind:
            raise ConflictError(
                "Solo se puede fusionar con una categoría del mismo tipo. Cambia antes el tipo."
            )

    usage = _usage_model((await _category_usage(db, only=source.id)).get(source.id))
    if target is None and usage.total > 0:
        parts = [
            _count_label(getattr(usage, counter), singular, plural)
            for counter, singular, plural in _USAGE_LABELS
            if getattr(usage, counter)
        ]
        raise ConflictError(
            f"La categoría está en uso ({', '.join(parts)}). Elige otra a la que mover todo."
        )

    # Bulk UPDATEs bypass the tenant listener (it only scopes SELECTs)
    org = require_current_org()
    source_id = source.id
    target_id = target.id if target is not None else None
    before = _snapshot(source)
    moved = CategoryMoved(**usage.model_dump(exclude={"total"})) if target else CategoryMoved()

    async def repoint(model, column, value) -> None:
        await db.execute(
            update(model)
            .where(model.organization_id == org, column == source_id)
            .values({column.key: value})
            .execution_options(synchronize_session=False)
        )

    try:
        # Soft-deleted movements are invisible but still hold the foreign key: they
        # follow the merge, or are cleared on a plain delete.
        await repoint(BankTransaction, BankTransaction.category_id, target_id)
        if target is not None:
            await repoint(CategoryRule, CategoryRule.category_id, target_id)
            await repoint(Expense, Expense.category_id, target_id)
            await repoint(Contact, Contact.default_category_id, target_id)
            await repoint(Service, Service.category_id, target_id)
            await repoint(Reconciliation, Reconciliation.writeoff_category_id, target_id)
            # The target may itself hang from the source: it must not become its own parent
            await db.execute(
                update(Category)
                .where(
                    Category.organization_id == org,
                    Category.id == target_id,
                    Category.parent_id == source_id,
                )
                .values(parent_id=None)
                .execution_options(synchronize_session=False)
            )
            for rule in (await db.execute(select(ReconciliationRule))).scalars().all():
                if source_id not in _recon_rule_categories(rule):
                    continue
                actions = dict(rule.actions)
                for key in _RECON_CATEGORY_KEYS:
                    value = actions.get(key)
                    if value and str(value).strip().lower() == str(source_id):
                        actions[key] = str(target_id)
                # A new dict: in-place mutation of a JSON column is not tracked
                rule.actions = actions
        await repoint(Category, Category.parent_id, target_id)

        await db.delete(source)
        await audit(
            db, user_id=user.id, entity="category", entity_id=source_id,
            action="merge" if target is not None else "delete",
            before=before,
            after={
                "merged_into": str(target_id) if target_id is not None else None,
                "target_name": target.name if target is not None else None,
                "moved": moved.model_dump(),
            },
        )
        await db.commit()
    except IntegrityError:
        # Something started using the category between the count and the delete
        await db.rollback()
        raise ConflictError("La categoría acaba de usarse; vuelve a intentarlo") from None
    except OperationalError as exc:
        # Typically the post-import categorizer: it holds locks on the movements
        # it has just assigned to this category until its AI pass commits
        raise await _busy_conflict(db, exc) from None
    return CategoryDeleteOut(deleted=True, merged_into=target_id, moved=moved)


# ---- Number series ----


class SeriesIn(BaseModel):
    doc_type: SeriesDocType
    prefix: str = ""
    format: str = "%YYYY%-%NNNN%"
    next_number: int = 1
    year_reset: bool = True
    is_default: bool = False


class SeriesOut(SeriesIn):
    id: uuid.UUID
    current_year: int | None = None
    model_config = {"from_attributes": True}


@router.get("/series", response_model=list[SeriesOut])
async def list_series(_: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return (await db.execute(select(NumberSeries))).scalars().all()


@router.post("/series", response_model=SeriesOut, status_code=201)
async def create_series(body: SeriesIn, user: User = Depends(admin), db: AsyncSession = Depends(get_db)):
    row = NumberSeries(**body.model_dump())
    db.add(row)
    await db.flush()
    await audit(db, user_id=user.id, entity="number_series", entity_id=row.id, action="create",
                after={"format": row.format})
    await db.commit()
    return row


@router.put("/series/{series_id}", response_model=SeriesOut)
async def update_series(
    series_id: uuid.UUID, body: SeriesIn, user: User = Depends(admin), db: AsyncSession = Depends(get_db)
):
    row = await db.get(NumberSeries, series_id)
    if row is None:
        raise NotFoundError("Series not found")
    for field, value in body.model_dump().items():
        setattr(row, field, value)
    await audit(db, user_id=user.id, entity="number_series", entity_id=row.id, action="update",
                after={"format": row.format, "next_number": row.next_number})
    await db.commit()
    return row


# ---- Payment methods ----


class PaymentMethodIn(BaseModel):
    name: str
    kind: PaymentMethodKind = PaymentMethodKind.other
    instructions: str | None = None
    is_default: bool = False
    active: bool = True


class PaymentMethodOut(PaymentMethodIn):
    id: uuid.UUID
    model_config = {"from_attributes": True}


async def _load_payment_method(db: AsyncSession, method_id: uuid.UUID) -> PaymentMethod:
    row = await db.get(PaymentMethod, method_id)
    if row is None:
        raise NotFoundError("Payment method not found")
    return row


async def _assert_method_name_free(
    db: AsyncSession, name: str, exclude_id: uuid.UUID | None = None
) -> None:
    """Names must stay unique per organization (matches the DB constraint)."""
    stmt = select(PaymentMethod.id).where(PaymentMethod.name == name)
    if exclude_id is not None:
        stmt = stmt.where(PaymentMethod.id != exclude_id)
    if (await db.execute(stmt)).scalar_one_or_none() is not None:
        raise ConflictError(f"A payment method named '{name}' already exists")


async def _clear_other_defaults(db: AsyncSession, keep_id: uuid.UUID) -> None:
    """At most one default per organization. Bulk UPDATEs bypass the tenant
    listener (it only injects criteria into SELECTs), so scope explicitly."""
    await db.execute(
        update(PaymentMethod)
        .where(
            PaymentMethod.organization_id == require_current_org(),
            PaymentMethod.id != keep_id,
        )
        .values(is_default=False)
    )


@router.get("/payment-methods", response_model=list[PaymentMethodOut])
async def list_payment_methods(
    active: bool | None = None,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    # ?active=true|false filters explicitly; omitted returns every row
    stmt = select(PaymentMethod).order_by(PaymentMethod.is_default.desc(), PaymentMethod.name)
    if active is not None:
        stmt = stmt.where(PaymentMethod.active == active)
    return (await db.execute(stmt)).scalars().all()


@router.post("/payment-methods", response_model=PaymentMethodOut, status_code=201)
async def create_payment_method(
    body: PaymentMethodIn, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    await _assert_method_name_free(db, body.name)
    row = PaymentMethod(**body.model_dump())
    db.add(row)
    await db.flush()
    if row.is_default:
        await _clear_other_defaults(db, keep_id=row.id)
    await audit(db, user_id=user.id, entity="payment_method", entity_id=row.id, action="create",
                after={"name": row.name, "kind": row.kind.value})
    await db.commit()
    return row


@router.put("/payment-methods/{method_id}", response_model=PaymentMethodOut)
async def update_payment_method(
    method_id: uuid.UUID, body: PaymentMethodIn,
    user: User = Depends(accountant), db: AsyncSession = Depends(get_db),
):
    row = await _load_payment_method(db, method_id)
    await _assert_method_name_free(db, body.name, exclude_id=row.id)
    before = {"name": row.name, "kind": row.kind.value, "is_default": row.is_default}
    for field, value in body.model_dump().items():
        setattr(row, field, value)
    if row.is_default:
        await db.flush()
        await _clear_other_defaults(db, keep_id=row.id)
    await audit(db, user_id=user.id, entity="payment_method", entity_id=row.id, action="update",
                before=before,
                after={"name": row.name, "kind": row.kind.value, "is_default": row.is_default})
    await db.commit()
    return row


@router.post("/payment-methods/{method_id}/archive", response_model=PaymentMethodOut)
async def archive_payment_method(
    method_id: uuid.UUID, user: User = Depends(accountant), db: AsyncSession = Depends(get_db)
):
    row = await _load_payment_method(db, method_id)
    row.active = False
    await audit(db, user_id=user.id, entity="payment_method", entity_id=row.id, action="archive")
    await db.commit()
    return row
