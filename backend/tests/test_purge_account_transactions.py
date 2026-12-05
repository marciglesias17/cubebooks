"""Emptying an account's movements so a bad import can be redone.

Uses its own 2049 namespace to stay clear of the other suites sharing the
session database.
"""

import io

CSV = (
    b"Fecha;Concepto;Importe\n"
    b"10/01/2049;PAGO UNO PURGE;-10,00\n"
    b"11/01/2049;PAGO DOS PURGE;-20,00\n"
    b"12/01/2049;COBRO TRES PURGE;30,00\n"
)


def _account(client, name):
    r = client.post("/api/banking/accounts", json={"name": name, "currency": "EUR"})
    assert r.status_code == 201, r.text
    return r.json()


def _import(client, account_id, name):
    return client.post(
        "/api/banking/import/commit",
        data={
            "account_id": account_id,
            "mapping": '{"booking_date": "Fecha", "description": "Concepto", "amount": "Importe"}',
            "date_format": "%d/%m/%Y",
            "decimal_separator": ",",
            "delimiter": ";",
            "header_row": "0",
        },
        files={"file": (name, io.BytesIO(CSV), "text/csv")},
    )


def test_purge_empties_account_and_allows_reimport(client, admin):
    account = _account(client, "Purge Cuenta 2049")

    assert _import(client, account["id"], "extracto_purge.csv").json()["rows_imported"] == 3
    listed = client.get("/api/banking/transactions", params={"account_id": account["id"]}).json()
    assert listed["total"] == 3

    # Re-importing the same file is rejected as a duplicate before the purge.
    assert _import(client, account["id"], "extracto_purge.csv").status_code == 409

    purge = client.request("DELETE", f"/api/banking/accounts/{account['id']}/transactions")
    assert purge.status_code == 200, purge.text
    assert purge.json() == {"deleted": 3, "kept_reconciled": 0}

    emptied = client.get("/api/banking/transactions", params={"account_id": account["id"]}).json()
    assert emptied["total"] == 0

    # After the purge the same file re-imports cleanly (batch + hashes gone).
    assert _import(client, account["id"], "extracto_purge.csv").json()["rows_imported"] == 3


def test_purge_missing_account_404(client, admin):
    r = client.request(
        "DELETE", "/api/banking/accounts/00000000-0000-0000-0000-000000000000/transactions"
    )
    assert r.status_code == 404
