"""Ledger-reconciliation rail — Phase 1: settle a bank movement against the
payroll net-payable account (46500000) that confirming a run credits but that
was previously never debited by the wage payment.

Shared SQLite DB, so this module lives in an isolated far-future fiscal year
(2040) with a distinctive net amount (2623.23) that will not collide with
documents other modules create. The payroll run is fully settled or unconfirmed
before the module ends, so no open ledger candidate leaks into later tests.
"""

import uuid
from datetime import date
from decimal import Decimal

PAYROLL = "/api/payroll"
RECON = "/api/recon"


# ------------------------------------------------------------------ helpers


def _account(client, name: str) -> dict:
    account = client.post("/api/banking/accounts", json={"name": name, "currency": "EUR"})
    assert account.status_code == 201, account.text
    return account.json()


def _sole_employee(client, name: str, gross: str, irpf: str, cass_emp: str = "6.5") -> dict:
    """Deactivate every currently-active employee (payroll modules run earlier in
    the shared session and may leave some active), then create ours — so the run
    this module confirms has exactly one payslip and can reach fully-paid."""
    for existing in client.get(f"{PAYROLL}/employees").json():
        client.post(f"{PAYROLL}/employees/{existing['id']}/deactivate")
    payload = {
        "name": name, "gross_monthly": gross, "irpf_pct": irpf,
        "cass_employee_pct": cass_emp, "cass_employer_pct": "15.5",
    }
    created = client.post(f"{PAYROLL}/employees", json=payload)
    assert created.status_code == 201, created.text
    return created.json()


def _confirmed_run(client, year: int, month: int) -> dict:
    run = client.post(f"{PAYROLL}/runs", json={"year": year, "month": month})
    assert run.status_code == 201, run.text
    detail = run.json()
    confirmed = client.post(f"{PAYROLL}/runs/{detail['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    return confirmed.json()


async def _add_tx(account_id: str, booking: date, amount: str, counterparty: str) -> str:
    from app.db.models.banking import BankTransaction, TxSourceFormat
    from app.db.session import async_session

    async with async_session() as db:
        tx = BankTransaction(
            id=uuid.uuid4(), bank_account_id=uuid.UUID(account_id), booking_date=booking,
            amount=Decimal(amount), currency="EUR", counterparty_name=counterparty,
            description="Se ha enviado dinero", dedupe_hash=uuid.uuid4().hex,
            source_format=TxSourceFormat.manual,
        )
        db.add(tx)
        await db.commit()
        return str(tx.id)


def _run(client, account_id: str) -> dict:
    run = client.post(f"{RECON}/run", params={"account_id": account_id})
    assert run.status_code == 200, run.text
    return run.json()


def _tx(client, tx_id: str, account_id: str) -> dict:
    items = client.get(
        "/api/banking/transactions", params={"account_id": account_id, "limit": 500}
    ).json()["items"]
    return next(t for t in items if t["id"] == tx_id)


def _links(client, tx_id: str) -> list[dict]:
    resp = client.get(f"{RECON}/transactions/{tx_id}/links")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _recon_journal(client, year: int) -> dict:
    page = client.get("/api/accounting/journal", params={
        "date_from": f"{year}-01-01", "date_to": f"{year}-12-31", "source": "reconciliation",
    })
    assert page.status_code == 200, page.text
    return page.json()


def _run_status(client, run_id: str) -> str:
    detail = client.get(f"{PAYROLL}/runs/{run_id}")
    assert detail.status_code == 200, detail.text
    return detail.json()["status"]


# ------------------------------------------------------------ detect + accept


async def test_payroll_net_detected_accepted_and_unmatched(client, admin):
    account = _account(client, "Ledger Payroll A")
    # gross 3141.59 @ 10% IRPF, 6.5% CASS -> net 2623.23 (distinctive, isolated)
    emp = _sole_employee(client, "Nomina Ledger Uno", "3141.59", "10")
    run = _confirmed_run(client, 2040, 3)
    payslip = next(p for p in run["payslips"] if p["employee_id"] == emp["id"])
    assert Decimal(payslip["net"]) == Decimal("2623.23")

    # The wage payment: money out, counterparty is the employee, near month-end
    tx_id = await _add_tx(account["id"], date(2040, 3, 31), "-2623.23", "Nomina Ledger Uno")

    # Engine proposes settling the open 465 liability (never auto-matches it)
    _run(client, account["id"])
    tx = _tx(client, tx_id, account["id"])
    assert tx["status"] == "suggested", tx
    ledger = next(s for s in tx["suggestions"] if s["target_type"] == "ledger")
    assert ledger["account_code"] == "46500000"
    assert ledger["target_id"] == payslip["id"]
    assert ledger["ledger_kind"] == "payroll"
    assert ledger["score"] == 92.0                 # exact-net + employee-name hit
    assert not _links(client, tx_id)               # nothing applied yet

    # --- guards on the accept path (state-neutral rejections) ---
    # missing account_code
    assert client.post(f"{RECON}/transactions/{tx_id}/match", json={
        "target_type": "ledger", "target_id": payslip["id"]}).status_code == 422
    # a P&L / non-whitelisted account is refused
    assert client.post(f"{RECON}/transactions/{tx_id}/match", json={
        "target_type": "ledger", "account_code": "64000000",
        "target_id": payslip["id"]}).status_code == 422
    assert client.post(f"{RECON}/transactions/{tx_id}/match", json={
        "target_type": "ledger", "account_code": "40000000",
        "target_id": payslip["id"]}).status_code == 422
    # unknown account -> 404
    assert client.post(f"{RECON}/transactions/{tx_id}/match", json={
        "target_type": "ledger", "account_code": "99999999",
        "target_id": payslip["id"]}).status_code == 404
    # applying more than the open net is rejected
    assert client.post(f"{RECON}/transactions/{tx_id}/match", json={
        "target_type": "ledger", "account_code": "46500000",
        "target_id": payslip["id"], "amount_applied": "9999.99"}).status_code == 422
    assert not _links(client, tx_id)               # all rejects left no link

    # --- accept the valid ledger match ---
    accept = client.post(f"{RECON}/transactions/{tx_id}/match", json={
        "target_type": "ledger", "account_code": "46500000", "target_id": payslip["id"],
    })
    assert accept.status_code == 200, accept.text
    assert accept.json()["status"] == "matched_manual"

    links = _links(client, tx_id)
    assert len(links) == 1
    assert links[0]["target_type"] == "ledger"
    assert links[0]["account_code"] == "46500000"
    assert links[0]["target_id"] == payslip["id"]
    assert links[0]["amount_applied"] == "2623.23"

    # Journal: D 46500000 / C 57200000, balanced to the cent
    journal = _recon_journal(client, 2040)
    entry = next(e for e in journal["items"] if any(
        line["account_code"] == "46500000" for line in e["lines"]))
    lines = {line["account_code"]: line for line in entry["lines"]}
    assert (lines["46500000"]["debit"], lines["46500000"]["credit"]) == ("2623.23", "0.00")
    assert (lines["57200000"]["debit"], lines["57200000"]["credit"]) == ("0.00", "2623.23")

    # The run is now fully paid (loop closed: 465 finally debited)
    assert _run_status(client, run["id"]) == "paid"

    # Idempotent: re-running the engine does not duplicate the link
    _run(client, account["id"])
    assert len(_links(client, tx_id)) == 1

    # --- unmatch reverses the posting and reopens the run ---
    undo = client.post(f"{RECON}/transactions/{tx_id}/unmatch")
    assert undo.status_code == 200, undo.text
    assert not _links(client, tx_id)
    assert _tx(client, tx_id, account["id"])["status"] == "unmatched"
    # A mirror reversal exists (D 572 / C 465) — the reversal is dated today, not
    # 2040, so find it by this module's unique account name. Run is confirmed again.
    page = client.get("/api/accounting/journal", params={"q": "Ledger Payroll A"})
    reversals = [e for e in page.json()["items"]
                 if e["reverses_entry_id"] is not None
                 and any(line["account_code"] == "46500000" for line in e["lines"])]
    assert len(reversals) == 1
    assert _run_status(client, run["id"]) == "confirmed"

    # Clean up so no open 465 candidate leaks into later modules
    assert client.post(f"{PAYROLL}/runs/{run['id']}/unconfirm").status_code == 200


async def test_ledger_suggestion_gone_once_settled(client, admin):
    """A settled payslip is not re-offered; a second identical movement finds no
    ledger candidate for it (idempotency at the detection layer)."""
    account = _account(client, "Ledger Payroll B")
    emp = _sole_employee(client, "Nomina Ledger Dos", "3141.59", "10")   # net 2623.23
    run = _confirmed_run(client, 2040, 4)
    payslip = next(p for p in run["payslips"] if p["employee_id"] == emp["id"])

    first_id = await _add_tx(account["id"], date(2040, 4, 30), "-2623.23", "Nomina Ledger Dos")
    _run(client, account["id"])
    accept = client.post(f"{RECON}/transactions/{first_id}/match", json={
        "target_type": "ledger", "account_code": "46500000", "target_id": payslip["id"],
    })
    assert accept.status_code == 200, accept.text
    assert _run_status(client, run["id"]) == "paid"

    # A second same-amount movement must NOT be offered this now-settled payslip
    second_id = await _add_tx(account["id"], date(2040, 4, 30), "-2623.23", "Nomina Ledger Dos")
    _run(client, account["id"])
    tx = _tx(client, second_id, account["id"])
    ledger = [s for s in (tx["suggestions"] or []) if s["target_type"] == "ledger"
              and s["target_id"] == payslip["id"]]
    assert ledger == []

    # Accepting the settled payslip again is rejected server-side
    assert client.post(f"{RECON}/transactions/{second_id}/match", json={
        "target_type": "ledger", "account_code": "46500000",
        "target_id": payslip["id"]}).status_code == 422

    # Clean up (run stays paid + settled -> payslip open_net 0, not a candidate).
    # Remove the stray second movement's state by leaving it unmatched (no link).
    assert not _links(client, second_id)
