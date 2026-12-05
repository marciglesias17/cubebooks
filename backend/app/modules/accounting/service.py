"""Double-entry journal domain logic.

Invariants:
- Every entry balances: sum(debit) == sum(credit) > 0, with at least two lines.
- Entry numbers are sequential per fiscal year (max + 1).
- Posted entries are never mutated: corrections go through mirror reversal
  entries (debit/credit swapped) linked via reverses_entry_id.

Automatic postings are generated from business documents (invoice issue,
expense approval, bank reconciliation); callers own the commit.
"""

import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import InvalidStateError, NotFoundError
from app.db.models.accounting import ChartAccount, JournalEntry, JournalLine, JournalSource
from app.db.models.banking import BankAccount, BankTransaction
from app.db.models.catalog import Category
from app.db.models.contacts import Contact
from app.db.models.expenses import Expense
from app.db.models.invoicing import Invoice, InvoiceKind
from app.db.models.recon import Reconciliation, ReconTargetType, WriteoffKind

# Well-known PGC-style account codes used by automatic postings
CUSTOMERS_ACCOUNT = "43000000"       # Clientes
SUPPLIERS_ACCOUNT = "40000000"       # Proveedores
OUTPUT_TAX_ACCOUNT = "47700000"      # IGI repercutido
INPUT_TAX_ACCOUNT = "47200000"       # IGI soportado
BANK_FEES_ACCOUNT = "62600000"       # Servicios bancarios
FX_LOSS_ACCOUNT = "66800000"         # Diferencias negativas de cambio
FX_GAIN_ACCOUNT = "76800000"         # Diferencias positivas de cambio
SALES_SERVICES_ACCOUNT = "70500000"  # Prestación de servicios (default sales)
OTHER_SERVICES_ACCOUNT = "62900000"  # Otros servicios (default expense)

TWO_PLACES = Decimal("0.01")
ZERO = Decimal("0")


def as_decimal(value) -> Decimal:
    """Coerce driver-level numbers (None/float/str) into Decimal."""
    if value is None:
        return ZERO
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


async def next_entry_number(db: AsyncSession, year: int) -> int:
    """Next sequential entry number within a fiscal year (max + 1)."""
    current_max = (
        await db.execute(
            select(func.max(JournalEntry.entry_number)).where(JournalEntry.year == year)
        )
    ).scalar()
    return int(current_max or 0) + 1


async def create_entry(
    db: AsyncSession,
    *,
    entry_date: date,
    description: str,
    source: JournalSource,
    source_id: uuid.UUID | None = None,
    lines: list[dict],
    reverses_entry_id: uuid.UUID | None = None,
) -> JournalEntry:
    """Validate and stage a balanced journal entry (flushed, not committed).

    Each line dict: account_code, debit, credit, description=None, contact_id=None.
    """
    if len(lines) < 2:
        raise InvalidStateError("A journal entry needs at least two lines")

    # Quantize to cents BEFORE the balance check so what we validate is exactly
    # what gets stored (Numeric(x,2) would otherwise round each line and could
    # store an unbalanced entry), and reject negative debit/credit.
    cents = Decimal("0.01")
    for line in lines:
        debit = as_decimal(line.get("debit")).quantize(cents)
        credit = as_decimal(line.get("credit")).quantize(cents)
        if debit < ZERO or credit < ZERO:
            raise InvalidStateError("Journal line debit/credit must not be negative")
        line["debit"], line["credit"] = debit, credit

    total_debit = sum((line["debit"] for line in lines), ZERO)
    total_credit = sum((line["credit"] for line in lines), ZERO)
    if total_debit != total_credit:
        raise InvalidStateError(
            f"Journal entry does not balance: debit {total_debit} != credit {total_credit}"
        )
    if total_debit <= ZERO:
        raise InvalidStateError("Journal entry amounts must be greater than zero")

    codes = {line["account_code"] for line in lines}
    known = set(
        (await db.execute(select(ChartAccount.code).where(ChartAccount.code.in_(codes)))).scalars()
    )
    missing = codes - known
    if missing:
        raise NotFoundError(f"Unknown account code(s): {', '.join(sorted(missing))}")

    entry = JournalEntry(
        year=entry_date.year,
        entry_number=await next_entry_number(db, entry_date.year),
        entry_date=entry_date,
        description=description[:255],
        source=source,
        source_id=source_id,
        reverses_entry_id=reverses_entry_id,
        lines=[
            JournalLine(
                position=position,
                account_code=line["account_code"],
                debit=as_decimal(line.get("debit")),
                credit=as_decimal(line.get("credit")),
                description=line.get("description"),
                contact_id=line.get("contact_id"),
            )
            for position, line in enumerate(lines)
        ],
    )
    db.add(entry)
    # Flush so a subsequent next_entry_number() in the same transaction
    # already sees this entry (keeps numbering sequential within a batch).
    await db.flush()
    return entry


async def post_invoice(
    db: AsyncSession, invoice: Invoice, income_account: str | None = None
) -> JournalEntry | None:
    """Post an issued sales document. Regular invoice:
    D Clientes total / C Ventas subtotal / C IGI repercutido tax.
    Credit notes mirror the posting. Zero-total documents post nothing."""
    total = as_decimal(invoice.total)
    subtotal = as_decimal(invoice.subtotal)
    tax_total = as_decimal(invoice.tax_total)
    if total == ZERO:
        return None

    if invoice.kind == InvoiceKind.credit_note:
        lines = [{
            "account_code": income_account or SALES_SERVICES_ACCOUNT, "debit": subtotal, "credit": ZERO,
        }]
        if tax_total != ZERO:
            lines.append({"account_code": OUTPUT_TAX_ACCOUNT, "debit": tax_total, "credit": ZERO})
        lines.append({
            "account_code": CUSTOMERS_ACCOUNT, "debit": ZERO, "credit": total,
            "contact_id": invoice.contact_id,
        })
    else:
        lines = [{
            "account_code": CUSTOMERS_ACCOUNT, "debit": total, "credit": ZERO,
            "contact_id": invoice.contact_id,
        }]
        lines.append({
            "account_code": income_account or SALES_SERVICES_ACCOUNT, "debit": ZERO, "credit": subtotal,
        })
        if tax_total != ZERO:
            lines.append({"account_code": OUTPUT_TAX_ACCOUNT, "debit": ZERO, "credit": tax_total})

    return await create_entry(
        db,
        entry_date=invoice.issue_date or date.today(),
        description=f"Factura {invoice.full_number}",
        source=JournalSource.invoice,
        source_id=invoice.id,
        lines=lines,
    )


async def post_expense(db: AsyncSession, expense: Expense) -> JournalEntry | None:
    """Post an approved purchase: D expense account subtotal / D IGI soportado
    tax / C Proveedores total. Zero-total expenses post nothing."""
    total = as_decimal(expense.total)
    subtotal = as_decimal(expense.subtotal)
    tax_total = as_decimal(expense.tax_total)
    if total == ZERO:
        return None

    category = (
        await db.get(Category, expense.category_id) if expense.category_id is not None else None
    )
    expense_code = (category.account_code if category else None) or OTHER_SERVICES_ACCOUNT
    contact = await db.get(Contact, expense.contact_id)
    if contact is None:
        raise NotFoundError("Supplier contact not found")

    lines = [{"account_code": expense_code, "debit": subtotal, "credit": ZERO}]
    if tax_total != ZERO:
        lines.append({"account_code": INPUT_TAX_ACCOUNT, "debit": tax_total, "credit": ZERO})
    lines.append({
        "account_code": SUPPLIERS_ACCOUNT, "debit": ZERO, "credit": total,
        "contact_id": expense.contact_id,
    })

    number = expense.internal_number or expense.supplier_invoice_number or ""
    return await create_entry(
        db,
        entry_date=expense.issue_date or date.today(),
        description=f"Compra {number} {contact.legal_name}",
        source=JournalSource.expense,
        source_id=expense.id,
        lines=lines,
    )


def _reconciliation_lines(
    recon: Reconciliation, tx: BankTransaction, bank_code: str
) -> list[dict] | None:
    """Debit/credit pair for a reconciliation link; None when nothing posts."""
    amount = as_decimal(recon.amount_applied)

    if recon.target_type == ReconTargetType.transfer:
        return None  # movement between own accounts: no P&L impact here
    if recon.target_type == ReconTargetType.invoice:
        # Customer payment received: money in, receivable cleared
        return [
            {"account_code": bank_code, "debit": amount, "credit": ZERO},
            {"account_code": CUSTOMERS_ACCOUNT, "debit": ZERO, "credit": amount},
        ]
    if recon.target_type == ReconTargetType.expense:
        # Supplier payment sent: payable cleared, money out
        return [
            {"account_code": SUPPLIERS_ACCOUNT, "debit": amount, "credit": ZERO},
            {"account_code": bank_code, "debit": ZERO, "credit": amount},
        ]

    if recon.target_type == ReconTargetType.ledger:
        # Settle a PGC account directly against the bank (payroll net, taxes, 551).
        # The bank leg mirrors the statement exactly (|tx.amount|); the ledger leg
        # is the settled portion (amount_applied); any rounding/FX residue between
        # them goes to a third line so the entry always balances to the cent —
        # never leaving a permanent stub on the settled account.
        if recon.account_code is None:
            return None
        bank_leg = as_decimal(tx.amount).copy_abs()
        gap = (bank_leg - amount).quantize(TWO_PLACES)
        if as_decimal(tx.amount) < ZERO:
            # Money out: clear a liability (D account / C bank), e.g. pay net wages
            lines = [{"account_code": recon.account_code, "debit": amount, "credit": ZERO,
                      "contact_id": recon.contact_id}]
            if gap > ZERO:      # paid more than settled → rounding/other expense
                lines.append({"account_code": OTHER_SERVICES_ACCOUNT, "debit": gap, "credit": ZERO})
            elif gap < ZERO:    # paid less → small gain (defensive; capped upstream)
                lines.append({"account_code": FX_GAIN_ACCOUNT, "debit": ZERO, "credit": -gap})
            lines.append({"account_code": bank_code, "debit": ZERO, "credit": bank_leg})
        else:
            # Money in: e.g. a tax refund clearing a receivable (D bank / C account)
            lines = [{"account_code": bank_code, "debit": bank_leg, "credit": ZERO}]
            if gap > ZERO:
                lines.append({"account_code": FX_GAIN_ACCOUNT, "debit": ZERO, "credit": gap})
            elif gap < ZERO:
                lines.append({"account_code": OTHER_SERVICES_ACCOUNT, "debit": -gap, "credit": ZERO})
            lines.append({"account_code": recon.account_code, "debit": ZERO, "credit": amount,
                          "contact_id": recon.contact_id})
        return lines

    # Write-offs
    if recon.writeoff_kind == WriteoffKind.bank_fee:
        expense_code = BANK_FEES_ACCOUNT
    elif recon.writeoff_kind == WriteoffKind.fx_difference:
        if as_decimal(tx.amount) < ZERO:
            return [
                {"account_code": FX_LOSS_ACCOUNT, "debit": amount, "credit": ZERO},
                {"account_code": bank_code, "debit": ZERO, "credit": amount},
            ]
        return [
            {"account_code": bank_code, "debit": amount, "credit": ZERO},
            {"account_code": FX_GAIN_ACCOUNT, "debit": ZERO, "credit": amount},
        ]
    else:  # discount / rounding
        expense_code = OTHER_SERVICES_ACCOUNT
    return [
        {"account_code": expense_code, "debit": amount, "credit": ZERO},
        {"account_code": bank_code, "debit": ZERO, "credit": amount},
    ]


async def post_reconciliation(
    db: AsyncSession,
    recon: Reconciliation,
    tx: BankTransaction,
    bank_account: BankAccount,
) -> JournalEntry | None:
    """Post the bank leg of a reconciliation link against the account's
    ledger code. Transfers between own accounts post nothing."""
    lines = _reconciliation_lines(recon, tx, bank_account.ledger_account_code)
    if lines is None or as_decimal(recon.amount_applied) == ZERO:
        return None
    return await create_entry(
        db,
        entry_date=tx.booking_date,
        description=f"Conciliación {bank_account.name} {tx.booking_date.isoformat()}",
        source=JournalSource.reconciliation,
        source_id=recon.id,
        lines=lines,
    )


async def reverse_entries_for_source(
    db: AsyncSession, source: JournalSource, source_id: uuid.UUID
) -> int:
    """Create mirror reversal entries for every live entry of a document.

    Skips entries that are themselves reversals and entries already reversed,
    so reversing twice is a no-op. Returns the number of reversals created."""
    already_reversed = select(JournalEntry.reverses_entry_id).where(
        JournalEntry.reverses_entry_id.is_not(None)
    )
    entries = (
        await db.execute(
            select(JournalEntry)
            .options(selectinload(JournalEntry.lines))
            .where(
                JournalEntry.source == source,
                JournalEntry.source_id == source_id,
                JournalEntry.reverses_entry_id.is_(None),
                JournalEntry.id.not_in(already_reversed),
            )
            .order_by(JournalEntry.year, JournalEntry.entry_number)
        )
    ).scalars().all()

    for entry in entries:
        await create_entry(
            db,
            entry_date=date.today(),
            description=f"Extorno: {entry.description}",
            source=source,
            source_id=source_id,
            lines=[
                {
                    "account_code": line.account_code,
                    "debit": line.credit,   # mirror: debit <-> credit
                    "credit": line.debit,
                    "description": line.description,
                    "contact_id": line.contact_id,
                }
                for line in entry.lines
            ],
            reverses_entry_id=entry.id,
        )
    return len(entries)
