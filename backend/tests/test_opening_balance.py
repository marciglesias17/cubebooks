"""Opening balance, and cross-checking an import against the statement.

A derived balance (sum of movements) only matches the bank when the imported
history reaches the account's opening. It usually does not — banks export the
period you ask for — so the figure sits short by a constant amount forever, with
no symptom: it drifts by the same euros on every date, which is precisely why it
survived two years unnoticed on a live account.

The statements carried the answer all along in their running-balance column, and
the importer discarded it. Now it compares, so an incomplete history is visible
at import time rather than the day a total looks wrong.
"""

import io
from datetime import date
from decimal import Decimal

import pytest

OPENING = Decimal("10793.38")
MOVEMENTS = [
    (date(2050, 3, 2), "COMPRA UNO", "-100.00", "10693.38"),
    (date(2050, 3, 5), "INGRESO", "250.00", "10943.38"),
    (date(2050, 3, 9), "COMPRA DOS", "-43.38", "10900.00"),
]


def _csv(rows, with_balance: bool = True) -> bytes:
    header = "Fecha;Concepto;Importe" + (";Saldo\n" if with_balance else "\n")
    body = "".join(
        f"{day.strftime('%d/%m/%Y')};{concept};{amount.replace('.', ',')}"
        + (f";{balance.replace('.', ',')}\n" if with_balance else "\n")
        for day, concept, amount, balance in rows
    )
    return (header + body).encode()


@pytest.fixture(scope="module")
def account(client, admin):
    return client.post("/api/banking/accounts", json={
        "name": "Cuenta Saldo Inicial", "currency": "EUR",
    }).json()


def _balance_of(client, account_id: str) -> Decimal:
    summary = client.get("/api/treasury/summary").json()
    row = next(a for a in summary["accounts"] if a["id"] == account_id)
    return Decimal(row["balance"])


def test_account_defaults_to_no_opening_balance(client, admin, account):
    assert account["opening_balance"] == "0"
    assert account["opening_balance_date"] is None
    assert _balance_of(client, account["id"]) == Decimal("0")


def test_opening_balance_is_added_to_the_derived_balance(client, admin, account):
    updated = client.put(f"/api/banking/accounts/{account['id']}", json={
        "name": account["name"],
        "opening_balance": str(OPENING),
        "opening_balance_date": "2050-01-01",
    })
    assert updated.status_code == 200, updated.text
    assert updated.json()["opening_balance"] == "10793.38"
    assert _balance_of(client, account["id"]) == OPENING


def test_import_reports_the_gap_against_the_statement(client, admin, account):
    """The statement's last running balance is ground truth; here it matches,
    because the opening balance was set first."""
    profiles = client.get("/api/banking/profiles").json()
    generic = next(p for p in profiles if p["name"].startswith("Genérico"))["id"]
    response = client.post(
        f"/api/banking/accounts/{account['id']}/import",
        params={"profile_id": generic},
        files={"file": ("extracto.csv", io.BytesIO(_csv(MOVEMENTS)), "text/csv")},
    )
    assert response.status_code == 200, response.text
    check = response.json()["balance_check"]

    assert check is not None, "the statement has a Saldo column"
    assert check["as_of"] == "2050-03-09"
    assert check["statement_balance"] == "10900.00"   # last row of the file
    assert check["computed_balance"] == "10900.00"    # 10793.38 + 106.62
    assert check["difference"] == "0.00"
    assert check["matches"] is True
    assert _balance_of(client, account["id"]) == Decimal("10900.00")


def test_mismatch_is_reported_with_the_exact_shortfall(client, admin):
    """The real-world case: history imported without its opening balance. The
    difference must be the missing amount, not a vague warning."""
    other = client.post("/api/banking/accounts", json={
        "name": "Cuenta Sin Saldo Inicial", "currency": "EUR",
    }).json()
    profiles = client.get("/api/banking/profiles").json()
    generic = next(p for p in profiles if p["name"].startswith("Genérico"))["id"]

    response = client.post(
        f"/api/banking/accounts/{other['id']}/import",
        params={"profile_id": generic},
        files={"file": ("extracto.csv", io.BytesIO(_csv(MOVEMENTS)), "text/csv")},
    )
    assert response.status_code == 200, response.text
    check = response.json()["balance_check"]

    assert check["matches"] is False
    assert check["statement_balance"] == "10900.00"
    assert check["computed_balance"] == "106.62"      # movements only
    assert check["difference"] == str(OPENING)        # exactly what is missing


def test_no_balance_column_means_no_check(client, admin):
    """Most CSV exports have no running balance; that is not an error."""
    plain = client.post("/api/banking/accounts", json={
        "name": "Cuenta Sin Columna Saldo", "currency": "EUR",
    }).json()
    profiles = client.get("/api/banking/profiles").json()
    generic = next(p for p in profiles if p["name"].startswith("Genérico"))["id"]

    response = client.post(
        f"/api/banking/accounts/{plain['id']}/import",
        params={"profile_id": generic},
        files={"file": ("sinsaldo.csv", io.BytesIO(_csv(MOVEMENTS, with_balance=False)),
                        "text/csv")},
    )
    assert response.status_code == 200, response.text
    assert response.json()["balance_check"] is None


def test_cashflow_running_balance_starts_from_the_opening_balance(client, admin, account):
    """Otherwise every month closes short by the same amount."""
    months = client.get(
        "/api/treasury/cashflow", params={"year": 2050, "account_id": account["id"]},
    ).json()["months"]
    march = next(m for m in months if m["month"] == "2050-03")
    assert march["inflow"] == "250.00"
    assert march["outflow"] == "143.38"
    assert march["balance_end"] == "10900.00"
    # Before any movement, the account already holds the opening balance.
    january = next(m for m in months if m["month"] == "2050-01")
    assert january["balance_end"] == str(OPENING)
