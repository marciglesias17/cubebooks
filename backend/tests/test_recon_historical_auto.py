"""Historical (settled) auto-matching: with match_settled + auto_match_settled
enabled, unambiguous migrated backlogs auto-link — monthly same-amount series
resolve through the date tiebreak — while nothing is ever posted to the
journal. The POST /recon/accept-historical endpoint bulk-accepts suggested
transactions whose TOP suggestion is a single historical document with an
exact amount and a score above min_score.

The suite shares one SQLite DB across modules, so everything here lives in
isolated far-future fiscal years (2080-2081) on dedicated bank accounts, with
odd-cent amounts that never collide with documents from other modules. Every
/recon/run call is scoped to one of this module's accounts.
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


async def _add_expense(contact_id: str, number: str, total: str, issue: date,
                       status: str = "pending") -> str:
    from app.db.models.expenses import Expense, ExpenseStatus
    from app.db.session import async_session

    async with async_session() as db:
        expense = Expense(
            id=new_uuid(), contact_id=uuid.UUID(contact_id),
            supplier_invoice_number=number, issue_date=issue,
            subtotal=Decimal(total), tax_total=Decimal("0"), total=Decimal(total),
            status=ExpenseStatus(status),
        )
        db.add(expense)
        await db.commit()
        return str(expense.id)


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


def _run(client, account_id: str) -> dict:
    run = client.post("/api/recon/run", params={"account_id": account_id})
    assert run.status_code == 200, run.text
    return run.json()


def _tx(client, tx_id: str, account_id: str) -> dict:
    items = client.get(
        "/api/banking/transactions", params={"account_id": account_id, "limit": 500}
    ).json()["items"]
    return next(t for t in items if t["id"] == tx_id)


def _links(client, tx_id: str) -> list[dict]:
    response = client.get(f"/api/recon/transactions/{tx_id}/links")
    assert response.status_code == 200, response.text
    return response.json()


def _recon_journal(client, year: int) -> dict:
    page = client.get("/api/accounting/journal", params={
        "date_from": f"{year}-01-01", "date_to": f"{year}-12-31", "source": "reconciliation",
    })
    assert page.status_code == 200, page.text
    return page.json()


def _put_recon_settings(client, values: dict) -> None:
    response = client.put("/api/settings/values/reconciliation", json=values)
    assert response.status_code == 200, response.text


async def _expense_status(expense_id: str) -> str:
    from app.db.models.expenses import Expense
    from app.db.session import async_session

    async with async_session() as db:
        expense = await db.get(Expense, uuid.UUID(expense_id))
        return expense.status.value


# --------------------------------------------- 1. settled monthly series (auto)


async def test_settled_monthly_series_auto_matches_only_with_setting_on(client, admin):
    account = _account(client, "RHA Serie Mensual")
    contact = _contact(client, "Nuvol Mensual SL")
    # Migrated backlog: one paid, link-less expense per month, same amount
    expense_ids = {}
    for month in (1, 2, 3):
        expense_ids[month] = await _add_expense(
            contact["id"], f"RHAM-000{month}", "8.17", date(2080, month, 5), status="paid"
        )
    tx_ids = {}
    for month in (1, 2, 3):
        tx_ids[month] = await _add_tx(account["id"], date(2080, month, 7), "-8.17",
                                      counterparty="NUVOL MENSUAL SL")

    try:
        # Phase A — auto_match_settled OFF: historical docs stay suggestion-only,
        # even though the date tiebreak resolves the series unambiguously.
        _put_recon_settings(client, {"match_settled": True, "auto_match_settled": False})
        _run(client, account["id"])
        for month in (1, 2, 3):
            tx = _tx(client, tx_ids[month], account["id"])
            assert tx["status"] == "suggested", tx
            assert tx["suggestions"], tx
            assert all(s["explanation"].startswith("histórico: ") for s in tx["suggestions"])
            assert _links(client, tx_ids[month]) == []
        assert _recon_journal(client, 2080)["total"] == 0

        # Phase B — auto_match_settled ON (its default): each charge auto-links
        # to its month's expense, still without posting anything.
        _put_recon_settings(client, {"match_settled": True, "auto_match_settled": True})
        _run(client, account["id"])
        series_hits = 0
        for month in (1, 2, 3):
            tx = _tx(client, tx_ids[month], account["id"])
            assert tx["status"] == "matched_auto", tx
            links = _links(client, tx_ids[month])
            assert len(links) == 1
            assert links[0]["target_id"] == expense_ids[month]
            assert links[0]["target_type"] == "expense"
            assert links[0]["explanation"].startswith("histórico: ")
            assert "(sin asiento)" in links[0]["explanation"]
            series_hits += "serie mensual" in links[0]["explanation"]
            assert await _expense_status(expense_ids[month]) == "paid"  # untouched
        # First two transactions processed saw >=2 candidates -> date tiebreak;
        # the last one saw a single remaining candidate -> plain level 2.
        assert series_hits == 2

        # Journal untouched either way: settled matches never post
        assert _recon_journal(client, 2080)["total"] == 0
    finally:
        _put_recon_settings(client, {})


# --------------------------------------------- 2. POST /recon/accept-historical


async def test_accept_historical_applies_only_exact_amount_top_suggestions(client, admin):
    account = _account(client, "RHA Aceptar Backlog")
    known = _contact(client, "Facturacio Vuitanta SL")
    stranger = _contact(client, "Znou Serveis SL")
    inv_exact = await _add_invoice(
        known["id"], "RHAX-0001", "432.19", date(2081, 3, 1), status="paid"
    )
    inv_near = await _add_invoice(
        known["id"], "RHAX-0002", "210.40", date(2081, 4, 1), status="paid"
    )
    inv_low_score = await _add_invoice(
        stranger["id"], "RHAX-0003", "89.53", date(2081, 5, 2), status="paid"
    )
    # Exact amount + known counterparty -> historical suggestion, score 98
    tx_exact = await _add_tx(account["id"], date(2081, 3, 5), "432.19",
                             counterparty="FACTURACIO VUITANTA SL")
    # Within tolerance but NOT exact (dif. -0.50) -> score 98, must be skipped
    tx_near = await _add_tx(account["id"], date(2081, 4, 5), "210.90",
                            counterparty="FACTURACIO VUITANTA SL")
    # Exact amount, unknown counterparty -> level 3, score 90 < default cutoff
    tx_low_score = await _add_tx(account["id"], date(2081, 5, 6), "89.53",
                                 counterparty="PAGADOR MISTERIOS")

    try:
        # Suggestion-only mode: everything stays for the accountant to review
        _put_recon_settings(client, {"match_settled": True, "auto_match_settled": False})
        _run(client, account["id"])
        for tx_id in (tx_exact, tx_near, tx_low_score):
            tx = _tx(client, tx_id, account["id"])
            assert tx["status"] == "suggested", tx
            assert tx["suggestions"][0]["explanation"].startswith("histórico: ")

        # Default min_score=98: only the exact-amount high-score suggestion lands
        first = client.post("/api/recon/accept-historical")
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["accepted"] == 1, body
        assert body["skipped"] >= 2, body  # near-amount + low-score (plus strays)

        assert _tx(client, tx_exact, account["id"])["status"] == "matched_manual"
        links = _links(client, tx_exact)
        assert len(links) == 1
        assert links[0]["target_id"] == inv_exact
        assert links[0]["explanation"].startswith("histórico: ")
        assert "(sin asiento)" in links[0]["explanation"]

        # The near-amount transaction is untouched despite its 98 score
        assert _tx(client, tx_near, account["id"])["status"] == "suggested"
        assert _links(client, tx_near) == []
        # The low-score one is untouched despite its exact amount
        assert _tx(client, tx_low_score, account["id"])["status"] == "suggested"
        assert _links(client, tx_low_score) == []

        # Lowering min_score picks up the exact level-3 suggestion, and ONLY it
        second = client.post("/api/recon/accept-historical", params={"min_score": 90})
        assert second.status_code == 200, second.text
        body = second.json()
        assert body["accepted"] == 1, body
        assert _tx(client, tx_low_score, account["id"])["status"] == "matched_manual"
        assert _links(client, tx_low_score)[0]["target_id"] == inv_low_score
        assert _tx(client, tx_near, account["id"])["status"] == "suggested"
        assert inv_near  # still referenced by the open suggestion only

        # Historical acceptances never post: the 2081 journal stays empty
        assert _recon_journal(client, 2081)["total"] == 0
    finally:
        _put_recon_settings(client, {})
