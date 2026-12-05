"""Treasury endpoint tests: balances summary (with persistence into
BankAccount.current_balance), monthly cashflow math and the payments
listing fed by reconciliation links.

Dates in the imported CSV are generated relative to today so the cashflow
window assertions hold regardless of when the suite runs.
"""

import io
from datetime import date
from decimal import Decimal

import pytest


def _month_start(anchor: date, offset: int) -> date:
    index = anchor.year * 12 + anchor.month - 1 + offset
    return date(index // 12, index % 12 + 1, 1)


def _month_key(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def _build_csv() -> bytes:
    prev = _month_start(date.today(), -1)
    current = _month_start(date.today(), 0)
    rows = [
        (prev.replace(day=5), "TRANSFERENCIA CLIENTE TESORERIA", "1500,00"),
        (prev.replace(day=10), "PAGO ALQUILER TESORERIA", "-400,00"),
        (current.replace(day=1), "COMISION TESORERIA", "-25,50"),
        (current.replace(day=2), "COBRO CLIENTE TESORERIA", "200,00"),
    ]
    body = "".join(
        f"{day.strftime('%d/%m/%Y')};{concept};{amount}\n" for day, concept, amount in rows
    )
    return ("Fecha;Concepto;Importe\n" + body).encode()


@pytest.fixture(scope="module")
def treasury_account(client, admin):
    """Bank account with four imported transactions: +1500 / -400 in the
    previous month, -25.50 / +200 in the current month (balance 1274.50)."""
    profiles = client.get("/api/banking/profiles").json()
    generic = next(p for p in profiles if p["name"].startswith("Genérico"))
    account = client.post("/api/banking/accounts", json={
        "name": "Cuenta Tesorería", "currency": "EUR",
        "iban": "AD1400080001001234567890",
    }).json()
    result = client.post(
        f"/api/banking/accounts/{account['id']}/import",
        params={"profile_id": generic["id"]},
        files={"file": ("tesoreria.csv", io.BytesIO(_build_csv()), "text/csv")},
    )
    assert result.status_code == 200, result.text
    assert result.json()["rows_imported"] == 4
    return account


def test_summary_balances_and_persistence(client, admin, treasury_account):
    summary = client.get("/api/treasury/summary")
    assert summary.status_code == 200, summary.text
    data = summary.json()

    mine = next(a for a in data["accounts"] if a["id"] == treasury_account["id"])
    assert mine["name"] == "Cuenta Tesorería"
    assert mine["kind"] == "bank"
    assert mine["currency"] == "EUR"
    assert mine["iban"] == "AD1400080001001234567890"
    assert mine["ledger_account_code"] == "57200000"
    assert mine["balance"] == "1274.50"  # 1500 - 400 - 25.50 + 200
    assert mine["unmatched_count"] == 4  # nothing reconciled yet

    # Global EUR total is consistent with the per-account balances
    eur_total = sum(Decimal(a["balance"]) for a in data["accounts"] if a["currency"] == "EUR")
    assert Decimal(data["total_balance_eur"]) == eur_total

    # The computed balance is persisted on the bank account itself
    accounts = client.get("/api/banking/accounts").json()
    persisted = next(a for a in accounts if a["id"] == treasury_account["id"])
    assert persisted["current_balance"] == "1274.50"


def test_cashflow_month_math(client, admin, treasury_account):
    response = client.get(
        "/api/treasury/cashflow",
        params={"months": 3, "account_id": treasury_account["id"]},
    )
    assert response.status_code == 200, response.text
    months = response.json()["months"]
    assert len(months) == 3

    today = date.today()
    assert [m["month"] for m in months] == [
        _month_key(_month_start(today, -2)),
        _month_key(_month_start(today, -1)),
        _month_key(_month_start(today, 0)),
    ]

    oldest, prev, current = months
    assert (oldest["inflow"], oldest["outflow"], oldest["net"]) == ("0.00", "0.00", "0.00")
    assert oldest["balance_end"] == "0.00"

    assert prev["inflow"] == "1500.00"
    assert prev["outflow"] == "400.00"
    assert prev["net"] == "1100.00"
    assert prev["balance_end"] == "1100.00"

    assert current["inflow"] == "200.00"
    assert current["outflow"] == "25.50"
    assert current["net"] == "174.50"
    assert current["balance_end"] == "1274.50"


def test_payments_after_manual_matches(client, admin, treasury_account):
    txs = client.get(
        "/api/banking/transactions", params={"account_id": treasury_account["id"]}
    ).json()["items"]
    fee_tx = next(t for t in txs if t["amount"] == "-25.50")
    credit_tx = next(t for t in txs if t["amount"] == "200.00")

    # Write off the bank fee
    writeoff = client.post(f"/api/recon/transactions/{fee_tx['id']}/match", json={
        "target_type": "writeoff", "writeoff_kind": "bank_fee",
    })
    assert writeoff.status_code == 200, writeoff.text
    assert writeoff.json()["status"] == "matched_manual"

    # Match the incoming 200.00 against a customer invoice (no tax → total 200.00)
    contact = client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Cliente Tesorería SL",
    }).json()
    series = client.get("/api/catalog/series").json()
    invoice_series = next(s for s in series if s["doc_type"] == "invoice")
    invoice = client.post("/api/invoices", json={
        "contact_id": contact["id"], "series_id": invoice_series["id"],
        "lines": [{"description": "Servicio tesorería", "qty": "1", "unit_price": "200"}],
    }).json()
    issued = client.post(f"/api/invoices/{invoice['id']}/issue").json()
    assert issued["total"] == "200.00"

    match = client.post(f"/api/recon/transactions/{credit_tx['id']}/match", json={
        "target_type": "invoice", "target_id": invoice["id"],
    })
    assert match.status_code == 200, match.text
    assert match.json()["status"] == "matched_manual"

    payments = client.get("/api/treasury/payments", params={"limit": 200})
    assert payments.status_code == 200, payments.text
    data = payments.json()
    items = data["items"]
    assert data["total"] == len(items)  # everything fits within limit=200
    # Newest first
    assert [i["date"] for i in items] == sorted((i["date"] for i in items), reverse=True)

    fee_item = next(i for i in items if i["target_type"] == "writeoff" and i["amount"] == "25.50")
    assert fee_item["direction"] == "out"
    assert fee_item["target_label"] == "bank_fee"
    assert fee_item["matched_by"] == "manual"
    assert fee_item["date"] == fee_tx["booking_date"]

    invoice_item = next(
        i for i in items if i["target_type"] == "invoice" and i["amount"] == "200.00"
    )
    assert invoice_item["direction"] == "in"
    assert invoice_item["target_label"] == issued["full_number"]
    assert invoice_item["matched_by"] == "manual"
    assert invoice_item["date"] == credit_tx["booking_date"]

    # Direction filter
    outgoing = client.get(
        "/api/treasury/payments", params={"direction": "out", "limit": 200}
    ).json()
    assert outgoing["items"], outgoing
    assert all(i["direction"] == "out" for i in outgoing["items"])
    assert any(i["amount"] == "25.50" for i in outgoing["items"])

    # Date range filter pinned to the credit's booking date
    day = credit_tx["booking_date"]
    filtered = client.get(
        "/api/treasury/payments",
        params={"date_from": day, "date_to": day, "direction": "in"},
    ).json()
    assert any(i["amount"] == "200.00" for i in filtered["items"])
    assert all(i["date"] == day for i in filtered["items"])

    # Pagination: offset past the end returns no items but the same total
    empty = client.get(
        "/api/treasury/payments", params={"limit": 1, "offset": data["total"]}
    ).json()
    assert empty["items"] == []
    assert empty["total"] == data["total"]

    # Summary now reports two fewer open transactions on this account
    summary = client.get("/api/treasury/summary").json()
    mine = next(a for a in summary["accounts"] if a["id"] == treasury_account["id"])
    assert mine["unmatched_count"] == 2
    assert mine["balance"] == "1274.50"  # matching does not change the balance
