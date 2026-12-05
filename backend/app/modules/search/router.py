"""Unified omni-search across the main entities of the active organization.

A single GET /search fans out one bounded query per entity type (invoices,
quotes, credit notes, expenses, contacts, services and bank movements) and
returns the hits grouped by type. Every query is a plain ORM SELECT, so the
tenant listener (app.db.tenancy) transparently scopes each one to the caller's
organization — cross-org rows can never surface here.

Design notes:
- One query per entity, each with its own LIMIT: no N+1, bounded work.
- Sales documents (invoice / quote / credit_note) are all Invoice rows telling
  themselves apart by `kind`; they share one helper. Credit notes deliberately
  link to /invoices/{id} because they open in the invoice editor.
- Expenses href to /purchases (the list): the frontend has no per-expense
  detail route (app/(app)/purchases exposes only the list, /new and /scanner),
  so a /purchases/{id} link would 404.
"""

import datetime
import uuid
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user
from app.db.models.banking import BankTransaction
from app.db.models.contacts import Contact
from app.db.models.expenses import Expense
from app.db.models.invoicing import Invoice, InvoiceKind
from app.db.models.services import Service
from app.db.models.users import User
from app.db.session import get_db

router = APIRouter(prefix="/search", tags=["search"])

_MIN_QUERY_LEN = 2
_TWO_PLACES = Decimal("0.01")
_TITLE_MAX = 60


class SearchItem(BaseModel):
    type: str
    id: uuid.UUID
    title: str
    subtitle: str | None = None
    amount: str | None = None  # 2-decimal string, present only for money entities
    date: datetime.date | None = None
    href: str


class SearchGroup(BaseModel):
    type: str
    label: str
    items: list[SearchItem]


class SearchResults(BaseModel):
    query: str
    groups: list[SearchGroup]


def _money(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return str(Decimal(value).quantize(_TWO_PLACES))


def _truncate(text: str | None, length: int = _TITLE_MAX) -> str:
    if not text:
        return ""
    if len(text) <= length:
        return text
    return text[: length - 1].rstrip() + "…"


def _group(type_: str, label: str, items: list[SearchItem]) -> SearchGroup | None:
    """Wrap items in a group, or None so empty groups are omitted upstream."""
    return SearchGroup(type=type_, label=label, items=items) if items else None


async def _search_sales(
    db: AsyncSession, kind: InvoiceKind, pattern: str, limit: int,
    type_: str, label: str, href_prefix: str,
) -> SearchGroup | None:
    """Invoices / quotes / credit notes: match on full number or contact name."""
    stmt = (
        select(Invoice, Contact.legal_name)
        .join(Contact, Contact.id == Invoice.contact_id)
        .where(Invoice.kind == kind)
        .where(or_(Invoice.full_number.ilike(pattern), Contact.legal_name.ilike(pattern)))
        .order_by(Invoice.created_at.desc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).all()
    items = [
        SearchItem(
            type=type_,
            id=inv.id,
            title=inv.full_number or "Borrador",
            subtitle=name,
            amount=_money(inv.total),
            date=inv.issue_date,
            href=f"{href_prefix}/{inv.id}",
        )
        for inv, name in rows
    ]
    return _group(type_, label, items)


async def _search_expenses(db: AsyncSession, pattern: str, limit: int) -> SearchGroup | None:
    # Outer join so merchant-only expenses (no contact) still surface; the
    # tenant listener adds its org filter to the JOIN's ON clause for outer
    # joins, so NULL-contact rows are kept rather than dropped.
    stmt = (
        select(Expense, Contact.legal_name)
        .outerjoin(Contact, Contact.id == Expense.contact_id)
        .where(
            or_(
                Expense.internal_number.ilike(pattern),
                Expense.supplier_invoice_number.ilike(pattern),
                Expense.merchant.ilike(pattern),
                Contact.legal_name.ilike(pattern),
            )
        )
        .order_by(Expense.created_at.desc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).all()
    items = [
        SearchItem(
            type="expense",
            id=exp.id,
            title=exp.internal_number or exp.supplier_invoice_number or "Gasto",
            subtitle=name or exp.merchant,
            amount=_money(exp.total),
            date=exp.issue_date,
            href="/purchases",
        )
        for exp, name in rows
    ]
    return _group("expense", "Compras", items)


async def _search_contacts(db: AsyncSession, pattern: str, limit: int) -> SearchGroup | None:
    stmt = (
        select(Contact)
        .where(
            or_(
                Contact.legal_name.ilike(pattern),
                Contact.tax_id.ilike(pattern),
                Contact.email.ilike(pattern),
            )
        )
        .order_by(Contact.legal_name)
        .limit(limit)
    )
    contacts = (await db.execute(stmt)).scalars().all()
    items = [
        SearchItem(
            type="contact",
            id=c.id,
            title=c.legal_name,
            subtitle=c.tax_id or c.email,
            href=f"/contacts/{c.id}",
        )
        for c in contacts
    ]
    return _group("contact", "Contactos", items)


async def _search_services(db: AsyncSession, pattern: str, limit: int) -> SearchGroup | None:
    stmt = (
        select(Service)
        .where(or_(Service.name.ilike(pattern), Service.code.ilike(pattern)))
        .order_by(Service.name)
        .limit(limit)
    )
    services = (await db.execute(stmt)).scalars().all()
    items = [
        SearchItem(
            type="service",
            id=s.id,
            title=s.name,
            subtitle=s.code,
            href=f"/services/{s.id}",
        )
        for s in services
    ]
    return _group("service", "Servicios", items)


async def _search_transactions(db: AsyncSession, pattern: str, limit: int) -> SearchGroup | None:
    stmt = (
        select(BankTransaction)
        .where(BankTransaction.deleted_at.is_(None))  # soft-deleted rows stay hidden
        .where(
            or_(
                BankTransaction.description.ilike(pattern),
                BankTransaction.counterparty_name.ilike(pattern),
            )
        )
        .order_by(BankTransaction.booking_date.desc())
        .limit(limit)
    )
    txs = (await db.execute(stmt)).scalars().all()
    items = [
        SearchItem(
            type="transaction",
            id=tx.id,
            title=_truncate(tx.description) or tx.counterparty_name or "Movimiento",
            subtitle=tx.counterparty_name,
            amount=_money(tx.amount),
            date=tx.booking_date,
            href="/recon",
        )
        for tx in txs
    ]
    return _group("transaction", "Movimientos", items)


@router.get("", response_model=SearchResults)
async def unified_search(
    q: str | None = Query(default=None, description="search term (min 2 chars)"),
    limit: int = Query(8, ge=1, le=50, description="max items per group"),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Cross-entity search scoped to the active organization. Groups are ordered
    invoices → quotes → credit notes → expenses → contacts → services →
    movements; empty groups are omitted and each is capped at `limit`."""
    raw = q or ""
    term = raw.strip()
    if len(term) < _MIN_QUERY_LEN:
        return SearchResults(query=raw, groups=[])
    pattern = f"%{term}%"

    candidates = (
        await _search_sales(db, InvoiceKind.invoice, pattern, limit,
                            "invoice", "Facturas", "/invoices"),
        await _search_sales(db, InvoiceKind.quote, pattern, limit,
                            "quote", "Presupuestos", "/quotes"),
        await _search_sales(db, InvoiceKind.credit_note, pattern, limit,
                            "credit_note", "Abonos", "/invoices"),
        await _search_expenses(db, pattern, limit),
        await _search_contacts(db, pattern, limit),
        await _search_services(db, pattern, limit),
        await _search_transactions(db, pattern, limit),
    )
    groups = [g for g in candidates if g is not None]
    return SearchResults(query=raw, groups=groups)
