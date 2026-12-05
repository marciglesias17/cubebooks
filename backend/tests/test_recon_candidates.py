"""GET /recon/transactions/{tx_id}/candidates: manual-match options ranked
exact-amount → name similarity → date proximity, with the settled flag for
migrated (paid, link-less) documents when match_settled is enabled.

The suite shares one SQLite DB across modules, so everything here lives in an
isolated far-future fiscal year (2075) on dedicated bank accounts, with
odd-cent amounts that never collide with documents from other modules.
"""

import uuid
from datetime import date
from decimal import Decimal

from app.db.base import new_uuid

# ------------------------------------------------------------------ helpers


def _account(client, name: str) -> dict:
    account = client.post("/api/banking/accounts", json={"name": name, "currency": "EUR"})
    assert account.status_code == 201, account.text
    return account.json()


def _contact(client, legal_name: str) -> dict:
    contact = client.post("/api/contacts", json={"kind": "customer", "legal_name": legal_name})
    assert contact.status_code in (200, 201), contact.text
    return contact.json()


async def _add_invoice(contact_id: str, number: str, total: str, issue: date,
                       status: str = "issued") -> str:
    from app.db.models.invoicing import Invoice, InvoiceKind, InvoiceStatus
    from app.db.session import async_session

    async with async_session() as db:
        invoice = Invoice(
            id=new_uuid(), kind=InvoiceKind.invoice, contact_id=uuid.UUID(contact_id),
            full_number=number, issue_date=issue, subtotal=Decimal(total),
            tax_total=Decimal("0"), total=Decimal(total), status=InvoiceStatus(status),
        )
        db.add(invoice)
        await db.commit()
        return str(invoice.id)


async def _add_tx(account_id: str, booking: date, amount: str,
                  counterparty: str | None = None, description: str | None = None) -> str:
    from app.db.models.banking import BankTransaction, TxSourceFormat
    from app.db.session import async_session

    async with async_session() as db:
        tx = BankTransaction(
            id=new_uuid(), bank_account_id=uuid.UUID(account_id), booking_date=booking,
            amount=Decimal(amount), currency="EUR", counterparty_name=counterparty,
            description=description, dedupe_hash=uuid.uuid4().hex,
            source_format=TxSourceFormat.manual,
        )
        db.add(tx)
        await db.commit()
        return str(tx.id)


def _candidates(client, tx_id: str) -> list[dict]:
    response = client.get(f"/api/recon/transactions/{tx_id}/candidates")
    assert response.status_code == 200, response.text
    return response.json()


# -------------------------------------------------------------------- ranking


async def test_candidates_ranked_exact_amount_then_name_then_date(client, admin):
    account = _account(client, "RCand Ranking")
    # The exact-amount invoice belongs to a stranger; the counterparty-name
    # invoices carry a different amount — exact must still win the top spot.
    stranger = _contact(client, "Tercero Anonimo SL")
    known = _contact(client, "Candidatos Levante SL")
    inv_exact = await _add_invoice(stranger["id"], "RCND-0001", "4321.77", date(2075, 3, 20))
    inv_near = await _add_invoice(known["id"], "RCND-0002", "111.19", date(2075, 3, 8))
    inv_far = await _add_invoice(known["id"], "RCND-0003", "222.29", date(2075, 1, 15))

    tx_id = await _add_tx(account["id"], date(2075, 3, 10), "4321.77",
                          counterparty="CANDIDATOS LEVANTE S.L.",
                          description="TRANSFERENCIA RECIBIDA")

    items = _candidates(client, tx_id)
    assert len(items) <= 50
    ordered_ids = [item["target_id"] for item in items]

    # 1. exact amount beats everything, even the matching counterparty name
    assert ordered_ids[0] == inv_exact
    # 2. name similarity next; 3. among name hits, the closest date wins
    assert ordered_ids[1] == inv_near
    assert ordered_ids[2] == inv_far

    first = items[0]
    assert set(first) == {
        "target_type", "target_id", "document_number", "contact_name",
        "amount_open", "doc_date", "settled",
    }
    assert first["target_type"] == "invoice"
    assert first["document_number"] == "RCND-0001"
    assert first["contact_name"] == "Tercero Anonimo SL"
    assert first["amount_open"] == "4321.77"
    assert first["doc_date"] == "2075-03-20"
    assert first["settled"] is False


async def test_candidates_debit_side_lists_expenses(client, admin):
    from app.db.models.expenses import Expense, ExpenseStatus
    from app.db.session import async_session

    account = _account(client, "RCand Gastos")
    async with async_session() as db:
        expense = Expense(
            id=new_uuid(), merchant="Suministros Encamp",
            supplier_invoice_number="RCND-G-0001", issue_date=date(2075, 6, 2),
            subtotal=Decimal("87.43"), tax_total=Decimal("0"), total=Decimal("87.43"),
            status=ExpenseStatus.pending,
        )
        db.add(expense)
        await db.commit()
        expense_id = str(expense.id)

    tx_id = await _add_tx(account["id"], date(2075, 6, 4), "-87.43",
                          counterparty="SUMINISTROS ENCAMP")
    items = _candidates(client, tx_id)
    assert items, items
    top = items[0]
    assert top["target_id"] == expense_id
    assert top["target_type"] == "expense"
    assert top["amount_open"] == "87.43"
    assert top["settled"] is False


# ------------------------------------------------------------- settled flag


async def test_candidates_settled_flag_follows_match_settled_setting(client, admin):
    account = _account(client, "RCand Historico")
    contact = _contact(client, "Historial Candidatos SL")
    # Paid at migration time: paid status, zero reconciliation links
    paid_inv = await _add_invoice(
        contact["id"], "RCND-H-0001", "765.31", date(2075, 4, 5), status="paid"
    )
    open_inv = await _add_invoice(contact["id"], "RCND-H-0002", "765.31", date(2075, 4, 6))
    tx_id = await _add_tx(account["id"], date(2075, 4, 10), "765.31",
                          counterparty="HISTORIAL CANDIDATOS SL")

    # Default match_settled=False: the paid invoice is not offered at all
    ids = {item["target_id"] for item in _candidates(client, tx_id)}
    assert open_inv in ids
    assert paid_inv not in ids

    try:
        enabled = client.put("/api/settings/values/reconciliation", json={"match_settled": True})
        assert enabled.status_code == 200, enabled.text

        items = _candidates(client, tx_id)
        by_id = {item["target_id"]: item for item in items}
        assert by_id[paid_inv]["settled"] is True
        assert by_id[paid_inv]["amount_open"] == "765.31"
        assert by_id[open_inv]["settled"] is False
    finally:
        restored = client.put("/api/settings/values/reconciliation", json={})
        assert restored.status_code == 200, restored.text


async def test_candidates_unknown_transaction_404(client, admin):
    response = client.get(f"/api/recon/transactions/{uuid.uuid4()}/candidates")
    assert response.status_code == 404, response.text
