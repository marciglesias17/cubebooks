"""Accounting module tests: chart of accounts CRUD, journal validation and
listing, ledger running balance, trial balance and the automatic posting
services (invoice / expense / reconciliation / reversals).

API entries use fixed far-future years (2031+) so assertions are isolated
from anything other test modules create in the shared session DB.
"""

import uuid
from datetime import date
from decimal import Decimal

import pytest

from app.db.base import new_uuid


def _entry_payload(entry_date, description, lines):
    return {"entry_date": entry_date, "description": description, "lines": lines}


# ------------------------------------------------------------ chart of accounts


def test_accounts_seeded_and_ordered(client, admin):
    response = client.get("/api/accounting/accounts")
    assert response.status_code == 200, response.text
    accounts = response.json()
    codes = [a["code"] for a in accounts]
    assert codes == sorted(codes)
    clientes = next(a for a in accounts if a["code"] == "43000000")
    assert clientes["name"] == "Clientes"
    assert clientes["kind"] == "asset"
    assert clientes["is_active"] is True


def test_account_create_update_and_conflicts(client, admin):
    created = client.post("/api/accounting/accounts", json={
        "code": "62950000", "name": "Cuotas y suscripciones", "kind": "expense",
    })
    assert created.status_code == 201, created.text
    account = created.json()
    assert account["is_active"] is True

    # Duplicate code → 409
    dup = client.post("/api/accounting/accounts", json={
        "code": "62950000", "name": "Otra", "kind": "expense",
    })
    assert dup.status_code == 409

    # Update in place
    updated = client.put(f"/api/accounting/accounts/{account['id']}", json={
        "code": "62950000", "name": "Suscripciones software", "kind": "expense",
        "is_active": False,
    })
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "Suscripciones software"
    assert updated.json()["is_active"] is False

    # Renaming the code onto an existing one → 409
    clash = client.put(f"/api/accounting/accounts/{account['id']}", json={
        "code": "62900000", "name": "Suscripciones software", "kind": "expense",
    })
    assert clash.status_code == 409

    # Unknown account id → 404
    missing = client.put(f"/api/accounting/accounts/{uuid.uuid4()}", json={
        "code": "62951111", "name": "X", "kind": "expense",
    })
    assert missing.status_code == 404


# ----------------------------------------------------------- journal validation


def test_unbalanced_entry_rejected(client, admin):
    response = client.post("/api/accounting/journal", json=_entry_payload(
        "2031-01-05", "Apunte descuadrado", [
            {"account_code": "57000000", "debit": "100.00", "credit": "0"},
            {"account_code": "70500000", "debit": "0", "credit": "50.00"},
        ],
    ))
    assert response.status_code == 422, response.text
    assert "balance" in response.json()["detail"]


def test_single_line_entry_rejected(client, admin):
    response = client.post("/api/accounting/journal", json=_entry_payload(
        "2031-01-05", "Una sola línea", [
            {"account_code": "57000000", "debit": "100.00", "credit": "0"},
        ],
    ))
    assert response.status_code == 422


def test_zero_amount_entry_rejected(client, admin):
    response = client.post("/api/accounting/journal", json=_entry_payload(
        "2031-01-05", "Todo a cero", [
            {"account_code": "57000000", "debit": "0", "credit": "0"},
            {"account_code": "70500000", "debit": "0", "credit": "0"},
        ],
    ))
    assert response.status_code == 422


def test_unknown_account_rejected(client, admin):
    response = client.post("/api/accounting/journal", json=_entry_payload(
        "2031-01-05", "Cuenta inexistente", [
            {"account_code": "99999999", "debit": "10.00", "credit": "0"},
            {"account_code": "57000000", "debit": "0", "credit": "10.00"},
        ],
    ))
    assert response.status_code == 404


# ------------------------------------------------- journal / ledger / trial balance


@pytest.fixture(scope="module")
def journal_2031(client, admin):
    """Two committed manual entries in fiscal year 2031 (isolated year):
    +100.00 into Caja from services, then a 25.50 bank fee out of Caja."""
    first = client.post("/api/accounting/journal", json=_entry_payload(
        "2031-01-10", "Cobro servicios enero", [
            {"account_code": "57000000", "debit": "100.00", "credit": "0"},
            {"account_code": "70500000", "debit": "0", "credit": "100.00"},
        ],
    ))
    assert first.status_code == 201, first.text
    second = client.post("/api/accounting/journal", json=_entry_payload(
        "2031-02-10", "Comisión bancaria febrero", [
            {"account_code": "62600000", "debit": "25.50", "credit": "0", "description": "Fee"},
            {"account_code": "57000000", "debit": "0", "credit": "25.50"},
        ],
    ))
    assert second.status_code == 201, second.text
    return first.json(), second.json()


def test_manual_entry_appears_in_journal(client, admin, journal_2031):
    first, second = journal_2031
    assert first["year"] == 2031 and second["year"] == 2031
    assert second["entry_number"] == first["entry_number"] + 1  # sequential per year

    page = client.get("/api/accounting/journal", params={
        "date_from": "2031-01-01", "date_to": "2031-12-31",
    })
    assert page.status_code == 200, page.text
    data = page.json()
    assert data["total"] == 2
    # Newest first
    assert [e["entry_date"] for e in data["items"]] == ["2031-02-10", "2031-01-10"]

    entry = data["items"][1]
    assert entry["source"] == "manual"
    assert entry["reverses_entry_id"] is None
    caja = next(line for line in entry["lines"] if line["account_code"] == "57000000")
    assert caja["account_name"] == "Caja"
    assert caja["debit"] == "100.00"
    assert caja["credit"] == "0.00"

    # Full-text q filter on the description
    filtered = client.get("/api/accounting/journal", params={
        "date_from": "2031-01-01", "date_to": "2031-12-31", "q": "Comisión",
    })
    assert filtered.json()["total"] == 1
    assert filtered.json()["items"][0]["description"] == "Comisión bancaria febrero"

    # Source filter
    by_source = client.get("/api/accounting/journal", params={
        "date_from": "2031-01-01", "date_to": "2031-12-31", "source": "invoice",
    })
    assert by_source.json()["total"] == 0


def test_ledger_running_balance(client, admin, journal_2031):
    ledger = client.get("/api/accounting/ledger", params={"account_code": "57000000"})
    assert ledger.status_code == 200, ledger.text
    data = ledger.json()
    assert data["account"] == {"code": "57000000", "name": "Caja", "kind": "asset"}
    assert data["opening_balance"] == "0.00"
    assert [(i["debit"], i["credit"], i["balance"]) for i in data["items"]] == [
        ("100.00", "0.00", "100.00"),
        ("0.00", "25.50", "74.50"),   # asset: debit-positive running balance
    ]
    assert data["sum_debit"] == "100.00"
    assert data["sum_credit"] == "25.50"
    assert data["closing_balance"] == "74.50"

    # Movements before date_from collapse into the opening balance
    windowed = client.get("/api/accounting/ledger", params={
        "account_code": "57000000", "date_from": "2031-02-01", "date_to": "2031-12-31",
    }).json()
    assert windowed["opening_balance"] == "100.00"
    assert len(windowed["items"]) == 1
    assert windowed["items"][0]["balance"] == "74.50"
    assert windowed["sum_debit"] == "0.00"
    assert windowed["sum_credit"] == "25.50"
    assert windowed["closing_balance"] == "74.50"

    # Income accounts are credit-positive
    income = client.get("/api/accounting/ledger", params={"account_code": "70500000"}).json()
    assert income["items"][-1]["balance"] == "100.00"

    missing = client.get("/api/accounting/ledger", params={"account_code": "00000000"})
    assert missing.status_code == 404


def test_trial_balance_sums_equal(client, admin, journal_2031):
    response = client.get("/api/accounting/trial-balance", params={"year": 2031})
    assert response.status_code == 200, response.text
    data = response.json()

    codes = [row["code"] for row in data["rows"]]
    assert codes == ["57000000", "62600000", "70500000"]  # movement only, ordered

    total_debit = sum(Decimal(row["debit_total"]) for row in data["rows"])
    total_credit = sum(Decimal(row["credit_total"]) for row in data["rows"])
    assert total_debit == total_credit
    assert data["sum_debit"] == data["sum_credit"] == "125.50"

    by_code = {row["code"]: row for row in data["rows"]}
    assert by_code["57000000"]["debit_total"] == "100.00"
    assert by_code["57000000"]["credit_total"] == "25.50"
    assert by_code["57000000"]["balance"] == "74.50"          # asset: debit-positive
    assert by_code["70500000"]["balance"] == "100.00"         # income: credit-positive
    assert by_code["62600000"]["balance"] == "25.50"          # expense: debit-positive


# ----------------------------------------------------- posting services (unit-style)


def _lines_by_account(entry):
    return {line.account_code: line for line in entry.lines}


async def test_post_invoice_line_amounts(client, admin):
    from app.db.models.invoicing import Invoice, InvoiceKind
    from app.db.session import async_session
    from app.modules.accounting import service

    contact = client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Cliente Asiento SL",
    }).json()
    contact_id = uuid.UUID(contact["id"])

    def build(kind, **overrides):
        fields = {
            "id": new_uuid(), "kind": kind, "contact_id": contact_id,
            "full_number": "TEST-A-0001", "issue_date": date(2033, 1, 15),
            "subtotal": Decimal("100.00"), "tax_total": Decimal("4.50"),
            "total": Decimal("104.50"),
        }
        fields.update(overrides)
        return Invoice(**fields)

    async with async_session() as db:
        invoice = build(InvoiceKind.invoice)
        entry = await service.post_invoice(db, invoice)
        assert entry is not None
        assert entry.year == 2033
        assert entry.entry_date == date(2033, 1, 15)
        assert entry.description == "Factura TEST-A-0001"
        assert entry.source.value == "invoice"
        assert entry.source_id == invoice.id

        lines = _lines_by_account(entry)
        assert set(lines) == {"43000000", "70500000", "47700000"}
        assert (lines["43000000"].debit, lines["43000000"].credit) == (Decimal("104.50"), Decimal("0"))
        assert lines["43000000"].contact_id == contact_id
        assert (lines["70500000"].debit, lines["70500000"].credit) == (Decimal("0"), Decimal("100.00"))
        assert (lines["47700000"].debit, lines["47700000"].credit) == (Decimal("0"), Decimal("4.50"))

        # Credit note mirrors the posting
        credit_note = build(InvoiceKind.credit_note, full_number="R-TEST-0001")
        mirror = _lines_by_account(await service.post_invoice(db, credit_note))
        assert (mirror["43000000"].debit, mirror["43000000"].credit) == (Decimal("0"), Decimal("104.50"))
        assert (mirror["70500000"].debit, mirror["70500000"].credit) == (Decimal("100.00"), Decimal("0"))
        assert (mirror["47700000"].debit, mirror["47700000"].credit) == (Decimal("4.50"), Decimal("0"))

        # No tax → no tax line; zero total → no entry at all
        untaxed = build(InvoiceKind.invoice, tax_total=Decimal("0"), total=Decimal("100.00"))
        assert set(_lines_by_account(await service.post_invoice(db, untaxed))) == {
            "43000000", "70500000",
        }
        empty = build(InvoiceKind.invoice, subtotal=Decimal("0"),
                      tax_total=Decimal("0"), total=Decimal("0"))
        assert await service.post_invoice(db, empty) is None

        await db.rollback()  # unit-style: nothing persists


async def test_post_expense_line_amounts(client, admin):
    from app.db.models.expenses import Expense
    from app.db.session import async_session
    from app.modules.accounting import service

    supplier = client.post("/api/contacts", json={
        "kind": "supplier", "legal_name": "Proveedor Asiento SL",
    }).json()
    categories = client.get("/api/catalog/categories").json()
    gestoria = next(c for c in categories if c["name"] == "Gestoría y profesionales")
    assert gestoria["account_code"] == "62300000"

    async with async_session() as db:
        expense = Expense(
            id=new_uuid(), contact_id=uuid.UUID(supplier["id"]),
            category_id=uuid.UUID(gestoria["id"]), internal_number="PUR99901",
            issue_date=date(2033, 2, 1), subtotal=Decimal("100.00"),
            tax_total=Decimal("4.50"), total=Decimal("104.50"),
        )
        entry = await service.post_expense(db, expense)
        assert entry is not None
        assert entry.source.value == "expense"
        assert entry.source_id == expense.id
        assert entry.description == "Compra PUR99901 Proveedor Asiento SL"

        lines = _lines_by_account(entry)
        assert set(lines) == {"62300000", "47200000", "40000000"}
        assert (lines["62300000"].debit, lines["62300000"].credit) == (Decimal("100.00"), Decimal("0"))
        assert (lines["47200000"].debit, lines["47200000"].credit) == (Decimal("4.50"), Decimal("0"))
        assert (lines["40000000"].debit, lines["40000000"].credit) == (Decimal("0"), Decimal("104.50"))
        assert lines["40000000"].contact_id == expense.contact_id

        # No category → default expense account 62900000
        uncategorized = Expense(
            id=new_uuid(), contact_id=uuid.UUID(supplier["id"]),
            supplier_invoice_number="INV-77", issue_date=date(2033, 2, 2),
            subtotal=Decimal("50.00"), tax_total=Decimal("0"), total=Decimal("50.00"),
        )
        fallback = await service.post_expense(db, uncategorized)
        assert set(_lines_by_account(fallback)) == {"62900000", "40000000"}
        assert fallback.description == "Compra INV-77 Proveedor Asiento SL"

        await db.rollback()


async def test_post_reconciliation_line_amounts(client, admin):
    from app.db.models.banking import BankAccount, BankTransaction
    from app.db.models.recon import MatchedBy, Reconciliation, ReconTargetType, WriteoffKind
    from app.db.session import async_session
    from app.modules.accounting import service

    bank = BankAccount(id=new_uuid(), name="Banco Asientos", ledger_account_code="57200000")

    def tx(amount):
        return BankTransaction(id=new_uuid(), booking_date=date(2033, 3, 5),
                               amount=Decimal(amount))

    def recon(target_type, amount, writeoff_kind=None):
        return Reconciliation(
            id=new_uuid(), target_type=target_type, writeoff_kind=writeoff_kind,
            amount_applied=Decimal(amount), matched_by=MatchedBy.manual,
        )

    async with async_session() as db:
        # Customer payment: money in, receivable cleared
        entry = await service.post_reconciliation(
            db, recon(ReconTargetType.invoice, "104.50"), tx("104.50"), bank
        )
        assert entry.source.value == "reconciliation"
        assert entry.entry_date == date(2033, 3, 5)
        lines = _lines_by_account(entry)
        assert (lines["57200000"].debit, lines["43000000"].credit) == (Decimal("104.50"),) * 2

        # Supplier payment: payable cleared, money out
        lines = _lines_by_account(await service.post_reconciliation(
            db, recon(ReconTargetType.expense, "50.00"), tx("-50.00"), bank
        ))
        assert (lines["40000000"].debit, lines["57200000"].credit) == (Decimal("50.00"),) * 2

        # Bank fee write-off
        lines = _lines_by_account(await service.post_reconciliation(
            db, recon(ReconTargetType.writeoff, "12.50", WriteoffKind.bank_fee),
            tx("-12.50"), bank,
        ))
        assert (lines["62600000"].debit, lines["57200000"].credit) == (Decimal("12.50"),) * 2

        # FX difference: loss on negative transactions, gain on positive ones
        lines = _lines_by_account(await service.post_reconciliation(
            db, recon(ReconTargetType.writeoff, "3.10", WriteoffKind.fx_difference),
            tx("-3.10"), bank,
        ))
        assert (lines["66800000"].debit, lines["57200000"].credit) == (Decimal("3.10"),) * 2
        lines = _lines_by_account(await service.post_reconciliation(
            db, recon(ReconTargetType.writeoff, "2.20", WriteoffKind.fx_difference),
            tx("2.20"), bank,
        ))
        assert (lines["57200000"].debit, lines["76800000"].credit) == (Decimal("2.20"),) * 2

        # Rounding/discount write-offs go to the default expense account
        lines = _lines_by_account(await service.post_reconciliation(
            db, recon(ReconTargetType.writeoff, "0.05", WriteoffKind.rounding),
            tx("-0.05"), bank,
        ))
        assert (lines["62900000"].debit, lines["57200000"].credit) == (Decimal("0.05"),) * 2

        # Transfers between own accounts post nothing
        assert await service.post_reconciliation(
            db, recon(ReconTargetType.transfer, "500.00"), tx("-500.00"), bank
        ) is None

        await db.rollback()


async def test_reverse_entries_for_source(client, admin):
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from app.db.models.accounting import JournalEntry, JournalSource
    from app.db.session import async_session
    from app.modules.accounting import service

    source_id = new_uuid()
    async with async_session() as db:
        original = await service.create_entry(
            db, entry_date=date(2034, 3, 1), description="Compra PUR99902 reversible",
            source=JournalSource.expense, source_id=source_id,
            lines=[
                {"account_code": "62900000", "debit": Decimal("50.00"), "credit": Decimal("0")},
                {"account_code": "40000000", "debit": Decimal("0"), "credit": Decimal("50.00")},
            ],
        )
        await db.commit()
        original_id = original.id

    async with async_session() as db:
        count = await service.reverse_entries_for_source(db, JournalSource.expense, source_id)
        assert count == 1
        await db.commit()

    async with async_session() as db:
        entries = (await db.execute(
            select(JournalEntry)
            .options(selectinload(JournalEntry.lines))
            .where(JournalEntry.source == JournalSource.expense,
                   JournalEntry.source_id == source_id)
            .order_by(JournalEntry.created_at)
        )).scalars().all()
        assert len(entries) == 2
        reversal = next(e for e in entries if e.reverses_entry_id is not None)
        assert reversal.reverses_entry_id == original_id
        assert reversal.description == "Extorno: Compra PUR99902 reversible"
        assert reversal.entry_date == date.today()

        mirrored = _lines_by_account(reversal)
        assert (mirrored["62900000"].debit, mirrored["62900000"].credit) == (
            Decimal("0.00"), Decimal("50.00"),
        )
        assert (mirrored["40000000"].debit, mirrored["40000000"].credit) == (
            Decimal("50.00"), Decimal("0.00"),
        )

        # Already reversed: running it again is a no-op
        assert await service.reverse_entries_for_source(
            db, JournalSource.expense, source_id
        ) == 0
        await db.rollback()
