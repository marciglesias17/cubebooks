"""Ledger-reconciliation rail — Phase 3: settle a bank draw to a flagged
shareholder/administrator against the 551 current account (a loan: D 551 / C
bank). The wage-vs-draw split is by amount: a payment equal to an open payslip
net is wages (465), anything else to the same person is a draw (551).

Isolated far-future fiscal year (2042).
"""

import uuid
from datetime import date
from decimal import Decimal

PAYROLL = "/api/payroll"
RECON = "/api/recon"


def _account(client, name: str) -> dict:
    a = client.post("/api/banking/accounts", json={"name": name, "currency": "EUR"})
    assert a.status_code == 201, a.text
    return a.json()


def _sole_employee(client, name: str, gross: str, irpf: str) -> dict:
    for e in client.get(f"{PAYROLL}/employees").json():
        client.post(f"{PAYROLL}/employees/{e['id']}/deactivate")
    created = client.post(f"{PAYROLL}/employees", json={
        "name": name, "gross_monthly": gross, "irpf_pct": irpf,
        "cass_employee_pct": "6.5", "cass_employer_pct": "15.5",
    })
    assert created.status_code == 201, created.text
    return created.json()


def _confirmed_run(client, year: int, month: int) -> dict:
    run = client.post(f"{PAYROLL}/runs", json={"year": year, "month": month})
    assert run.status_code == 201, run.text
    confirmed = client.post(f"{PAYROLL}/runs/{run.json()['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    return confirmed.json()


def _shareholder_contact(client, legal_name: str) -> dict:
    c = client.post("/api/contacts", json={
        "kind": "supplier", "legal_name": legal_name, "is_shareholder": True,
    })
    assert c.status_code == 201, c.text
    assert c.json()["is_shareholder"] is True
    return c.json()


async def _add_tx(account_id: str, amount: str, counterparty: str) -> str:
    from app.db.models.banking import BankTransaction, TxSourceFormat
    from app.db.session import async_session

    async with async_session() as db:
        tx = BankTransaction(
            id=uuid.uuid4(), bank_account_id=uuid.UUID(account_id), booking_date=date(2042, 3, 10),
            amount=Decimal(amount), currency="EUR", counterparty_name=counterparty,
            description="Se ha enviado dinero", dedupe_hash=uuid.uuid4().hex,
            source_format=TxSourceFormat.manual,
        )
        db.add(tx)
        await db.commit()
        return str(tx.id)


def _run(client, account_id: str):
    assert client.post(f"{RECON}/run", params={"account_id": account_id}).status_code == 200


def _tx(client, tx_id: str, account_id: str) -> dict:
    items = client.get(
        "/api/banking/transactions", params={"account_id": account_id, "limit": 500}
    ).json()["items"]
    return next(t for t in items if t["id"] == tx_id)


def _ledger(tx: dict, account_code: str | None = None) -> list[dict]:
    out = [s for s in (tx["suggestions"] or []) if s["target_type"] == "ledger"]
    return [s for s in out if s["account_code"] == account_code] if account_code else out


def _links(client, tx_id: str) -> list[dict]:
    return client.get(f"{RECON}/transactions/{tx_id}/links").json()


async def test_draw_vs_wages_split_and_551_posting(client, admin):
    account = _account(client, "Ledger Socio A")
    emp = _sole_employee(client, "Socio Mark", "3141.59", "10")   # net 2623.23
    run = _confirmed_run(client, 2042, 1)
    net = next(p for p in run["payslips"] if p["employee_id"] == emp["id"])["net"]
    assert Decimal(net) == Decimal("2623.23")
    contact = _shareholder_contact(client, "Socio Mark")

    # A payment equal to the payslip net → wages (465), NOT a 551 draw
    wage_id = await _add_tx(account["id"], "-2623.23", "Socio Mark")
    # A lump sum to the same person → a 551 shareholder draw
    draw_id = await _add_tx(account["id"], "-11500.00", "Socio Mark")
    _run(client, account["id"])

    wage_tx = _tx(client, wage_id, account["id"])
    assert _ledger(wage_tx, "46500000")          # payroll settlement offered
    assert not _ledger(wage_tx, "55100000")      # NOT a draw

    draw_tx = _tx(client, draw_id, account["id"])
    sug = _ledger(draw_tx, "55100000")
    assert len(sug) == 1
    assert sug[0]["ledger_kind"] == "shareholder"
    assert sug[0]["score"] == 60.0
    assert sug[0]["contact_id"] == contact["id"]
    assert not _ledger(draw_tx, "46500000")      # amount matches no net → not wages

    # --- accept guards ---
    # remuneration must go through payroll, never the 551 c/c
    assert client.post(f"{RECON}/transactions/{draw_id}/match", json={
        "target_type": "ledger", "account_code": "55100000",
        "contact_id": contact["id"], "draw_kind": "remuneration"}).status_code == 422
    # a draw needs an explicit kind and a contact
    assert client.post(f"{RECON}/transactions/{draw_id}/match", json={
        "target_type": "ledger", "account_code": "55100000",
        "contact_id": contact["id"]}).status_code == 422
    assert client.post(f"{RECON}/transactions/{draw_id}/match", json={
        "target_type": "ledger", "account_code": "55100000", "draw_kind": "loan"}).status_code == 422
    assert not _links(client, draw_id)

    # --- accept the draw as a loan ---
    accept = client.post(f"{RECON}/transactions/{draw_id}/match", json={
        "target_type": "ledger", "account_code": "55100000",
        "contact_id": contact["id"], "draw_kind": "loan",
    })
    assert accept.status_code == 200, accept.text
    links = _links(client, draw_id)
    assert len(links) == 1
    assert links[0]["account_code"] == "55100000"
    assert links[0]["amount_applied"] == "11500.00"

    # Journal: D 55100000 (receivable) / C 57200000 (bank), with the partner tagged
    page = client.get("/api/accounting/journal", params={"q": "Ledger Socio A"})
    entry = next(e for e in page.json()["items"] if any(
        line["account_code"] == "55100000" for line in e["lines"]))
    lines = {line["account_code"]: line for line in entry["lines"]}
    assert (lines["55100000"]["debit"], lines["55100000"]["credit"]) == ("11500.00", "0.00")
    assert (lines["57200000"]["debit"], lines["57200000"]["credit"]) == ("0.00", "11500.00")

    # Unmatch reverses cleanly
    assert client.post(f"{RECON}/transactions/{draw_id}/unmatch").status_code == 200
    assert not _links(client, draw_id)

    # Clean up the confirmed run so its 465 net does not linger as a candidate
    client.post(f"{PAYROLL}/runs/{run['id']}/unconfirm")
