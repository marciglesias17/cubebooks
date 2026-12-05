"""Ledger-reconciliation rail — Phase 2: settle a bank payment to a public body
against an open tax liability (IRPF 47510 / CASS 47600) that payroll accrued but
that was never cleared. Detection is keyword-driven (ca/es/en) and capped by the
account's live balance; on accept only the movement amount is applied.

Isolated far-future fiscal year (2041). A payroll run gives both tax accounts a
balance; the module leaves nothing that could mislead later tests.
"""

import uuid
from datetime import date
from decimal import Decimal

PAYROLL = "/api/payroll"
RECON = "/api/recon"


def _account(client, name: str) -> dict:
    account = client.post("/api/banking/accounts", json={"name": name, "currency": "EUR"})
    assert account.status_code == 201, account.text
    return account.json()


def _sole_employee(client, name: str, gross: str, irpf: str) -> dict:
    for existing in client.get(f"{PAYROLL}/employees").json():
        client.post(f"{PAYROLL}/employees/{existing['id']}/deactivate")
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


async def _add_tx(account_id: str, amount: str, counterparty: str, descr: str = "Recibo domiciliado") -> str:
    from app.db.models.banking import BankTransaction, TxSourceFormat
    from app.db.session import async_session

    async with async_session() as db:
        tx = BankTransaction(
            id=uuid.uuid4(), bank_account_id=uuid.UUID(account_id), booking_date=date(2041, 6, 5),
            amount=Decimal(amount), currency="EUR", counterparty_name=counterparty,
            description=descr, dedupe_hash=uuid.uuid4().hex, source_format=TxSourceFormat.manual,
        )
        db.add(tx)
        await db.commit()
        return str(tx.id)


def _run(client, account_id: str) -> dict:
    resp = client.post(f"{RECON}/run", params={"account_id": account_id})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _tx(client, tx_id: str, account_id: str) -> dict:
    items = client.get(
        "/api/banking/transactions", params={"account_id": account_id, "limit": 500}
    ).json()["items"]
    return next(t for t in items if t["id"] == tx_id)


def _ledger_suggestions(tx: dict, account_code: str | None = None) -> list[dict]:
    out = [s for s in (tx["suggestions"] or []) if s["target_type"] == "ledger"]
    if account_code:
        out = [s for s in out if s["account_code"] == account_code]
    return out


def _links(client, tx_id: str) -> list[dict]:
    return client.get(f"{RECON}/transactions/{tx_id}/links").json()


# ---------------------------------------------------------------- IRPF (47510)


async def test_govern_payment_settles_irpf(client, admin):
    account = _account(client, "Ledger Tax A")
    _sole_employee(client, "Impuesto Empleado", "2500.00", "10")   # IRPF 250, CASS 550
    _confirmed_run(client, 2041, 5)

    tx_id = await _add_tx(account["id"], "-214.21", "GOVERN ANDORRA")
    _run(client, account["id"])
    tx = _tx(client, tx_id, account["id"])
    assert tx["status"] == "suggested", tx
    sug = _ledger_suggestions(tx, "47510000")
    assert len(sug) == 1
    assert sug[0]["ledger_kind"] == "tax"
    assert sug[0]["score"] == 74.0

    accept = client.post(f"{RECON}/transactions/{tx_id}/match", json={
        "target_type": "ledger", "account_code": "47510000",
    })
    assert accept.status_code == 200, accept.text
    links = _links(client, tx_id)
    assert len(links) == 1
    assert links[0]["target_type"] == "ledger"
    assert links[0]["account_code"] == "47510000"
    assert links[0]["amount_applied"] == "214.21"

    # Journal: D 47510000 / C 57200000 for the movement amount
    page = client.get("/api/accounting/journal", params={"q": "Ledger Tax A"})
    entry = next(e for e in page.json()["items"] if any(
        line["account_code"] == "47510000" for line in e["lines"]))
    lines = {line["account_code"]: line for line in entry["lines"]}
    assert (lines["47510000"]["debit"], lines["47510000"]["credit"]) == ("214.21", "0.00")
    assert (lines["57200000"]["debit"], lines["57200000"]["credit"]) == ("0.00", "214.21")

    # Idempotent: re-running does not duplicate the link
    _run(client, account["id"])
    assert len(_links(client, tx_id)) == 1

    client.post(f"{RECON}/transactions/{tx_id}/unmatch")


async def test_cass_keyword_and_multilingual_and_negatives(client, admin):
    account = _account(client, "Ledger Tax B")
    _sole_employee(client, "Impuesto Empleado Dos", "2500.00", "10")
    _confirmed_run(client, 2041, 6)

    # CASS keyword -> the CASS liability account (47600), not IRPF
    cass_id = await _add_tx(account["id"], "-55.55", "CASS", descr="Quota seguretat social")
    # Catalan / English public-treasury descriptors both resolve to IRPF (47510)
    cat_id = await _add_tx(account["id"], "-61.11", "HISENDA PUBLICA", descr="Tribut")
    eng_id = await _add_tx(account["id"], "-62.22", "TAX AUTHORITY", descr="Government revenue")
    # A plain supplier debit is NOT a tax payment -> no ledger tax suggestion
    supplier_id = await _add_tx(account["id"], "-63.33", "Proveedor Random SL", descr="Compra")
    # A payment far larger than any tax balance is not proposed (can't settle)
    huge_id = await _add_tx(account["id"], "-999999.00", "GOVERN ANDORRA")

    _run(client, account["id"])

    cass = _ledger_suggestions(_tx(client, cass_id, account["id"]), "47600000")
    assert len(cass) == 1 and cass[0]["ledger_kind"] == "tax"
    assert _ledger_suggestions(_tx(client, cat_id, account["id"]), "47510000")
    assert _ledger_suggestions(_tx(client, eng_id, account["id"]), "47510000")
    assert _ledger_suggestions(_tx(client, supplier_id, account["id"])) == []
    assert _ledger_suggestions(_tx(client, huge_id, account["id"])) == []

    # Accepting the CASS payment posts D 47600000 / C 57200000
    accept = client.post(f"{RECON}/transactions/{cass_id}/match", json={
        "target_type": "ledger", "account_code": "47600000",
    })
    assert accept.status_code == 200, accept.text
    links = _links(client, cass_id)
    assert links[0]["account_code"] == "47600000"
    assert links[0]["amount_applied"] == "55.55"

    # A non-whitelisted / mismatched account is still refused
    assert client.post(f"{RECON}/transactions/{cat_id}/match", json={
        "target_type": "ledger", "account_code": "47700000"}).status_code == 422

    for tid in (cass_id, cat_id):
        if _links(client, tid):
            client.post(f"{RECON}/transactions/{tid}/unmatch")
