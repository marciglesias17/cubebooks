"""Analytics finance endpoints: Holded-style P&L detail, balance sheet and
sumas y saldos.

Seeded through the accounting API in fiscal year 2050 with dedicated account
codes no other module touches, so per-account assertions stay deterministic in
the shared session DB. Aggregate assertions (balance equation, trial-balance
totals) are invariant to data other test modules commit.
"""

from decimal import Decimal

import pytest

MONTHS = ["Ene", "Feb", "Mar", "Abr", "May", "Jun",
          "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]

# code, name, kind — dedicated to this module (checked unused elsewhere)
ACCOUNTS = [
    ("10500000", "Capital social (finanzas)", "equity"),
    ("40050000", "Proveedores (finanzas)", "liability"),
    ("43050000", "Clientes (finanzas)", "asset"),
    ("47250000", "IGI soportado (finanzas)", "asset"),
    ("47750000", "IGI repercutido (finanzas)", "liability"),
    ("57250000", "Bancos (finanzas)", "asset"),
    ("62350000", "Servicios profesionales (finanzas)", "expense"),
    ("64050000", "Sueldos y salarios (finanzas)", "expense"),
    ("66850000", "Diferencias negativas de cambio (finanzas)", "expense"),
    ("70550000", "Prestación de servicios (finanzas)", "income"),
    ("76850000", "Diferencias positivas de cambio (finanzas)", "income"),
]

# entry_date, description, [(account_code, debit, credit)]
ENTRIES = [
    ("2050-01-05", "Aportación de capital", [
        ("57250000", "1000.00", "0"), ("10500000", "0", "1000.00")]),
    ("2050-01-15", "Factura servicios enero", [
        ("43050000", "104.50", "0"), ("70550000", "0", "100.00"),
        ("47750000", "0", "4.50")]),
    ("2050-02-10", "Compra servicios febrero", [
        ("62350000", "200.00", "0"), ("47250000", "9.00", "0"),
        ("40050000", "0", "209.00")]),
    ("2050-03-05", "Nómina marzo", [
        ("64050000", "300.00", "0"), ("57250000", "0", "300.00")]),
    ("2050-04-20", "Pérdida por diferencia de cambio", [
        ("66850000", "5.00", "0"), ("57250000", "0", "5.00")]),
    ("2050-04-25", "Ganancia por diferencia de cambio", [
        ("57250000", "2.00", "0"), ("76850000", "0", "2.00")]),
    ("2050-05-02", "Cobro factura enero", [
        ("57250000", "104.50", "0"), ("43050000", "0", "104.50")]),
    ("2050-11-05", "Venta noviembre", [
        ("57250000", "50.00", "0"), ("70550000", "0", "50.00")]),
]


@pytest.fixture(scope="module")
def finance_2050(client, admin):
    """Dedicated chart accounts + a small 2050 journal seeded via the API."""
    for code, name, kind in ACCOUNTS:
        created = client.post("/api/accounting/accounts", json={
            "code": code, "name": name, "kind": kind,
        })
        assert created.status_code == 201, created.text
    for entry_date, description, lines in ENTRIES:
        posted = client.post("/api/accounting/journal", json={
            "entry_date": entry_date, "description": description,
            "lines": [
                {"account_code": code, "debit": debit, "credit": credit}
                for code, debit, credit in lines
            ],
        })
        assert posted.status_code == 201, posted.text
    return True


def _values(months_amounts: dict[int, str]) -> list[str]:
    """Expected 12-column values row: {month(1-12): amount} filled with zeros."""
    return [months_amounts.get(month, "0.00") for month in range(1, 13)]


# ------------------------------------------------------------------------ P&L


def test_pnl_month_groups_and_accounts(client, admin, finance_2050):
    response = client.get("/api/analytics/finance/pnl",
                          params={"year": 2050, "granularity": "month"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["columns"] == MONTHS

    groups = {group["key"]: group for group in data["groups"]}
    assert list(groups) == ["ingresos", "personal", "servicios_exteriores",
                            "ingresos_financieros", "gastos_financieros"]

    ingresos = groups["ingresos"]
    assert ingresos["title"] == "1. Importe neto de la cifra de negocios"
    sales = next(a for a in ingresos["accounts"] if a["code"] == "70550000")
    assert sales["name"] == "Prestación de servicios (finanzas)"
    assert sales["values"] == _values({1: "100.00", 11: "50.00"})
    assert sales["total"] == "150.00"
    assert ingresos["values"] == _values({1: "100.00", 11: "50.00"})
    assert ingresos["total"] == "150.00"

    personal = groups["personal"]
    assert personal["title"] == "6. Gastos de personal"
    assert personal["values"] == _values({3: "-300.00"})  # expenses negative
    assert personal["total"] == "-300.00"

    servicios = groups["servicios_exteriores"]
    assert servicios["title"] == "7. Otros gastos de explotación (Servicios exteriores)"
    assert [a["code"] for a in servicios["accounts"]] == ["62350000"]
    assert servicios["total"] == "-200.00"

    assert groups["ingresos_financieros"]["values"] == _values({4: "2.00"})
    assert groups["gastos_financieros"]["values"] == _values({4: "-5.00"})

    results = {row["title"]: row for row in data["result_rows"]}
    assert list(results) == [
        "Resultado de explotación", "Resultado financiero",
        "Resultado antes de impuestos", "Resultado del ejercicio",
    ]
    explotacion = results["Resultado de explotación"]
    assert explotacion["values"] == _values(
        {1: "100.00", 2: "-200.00", 3: "-300.00", 11: "50.00"}
    )
    assert explotacion["total"] == "-350.00"
    assert results["Resultado financiero"]["values"] == _values({4: "-3.00"})
    assert results["Resultado financiero"]["total"] == "-3.00"
    assert results["Resultado antes de impuestos"]["total"] == "-353.00"
    assert results["Resultado del ejercicio"]["total"] == "-353.00"


def test_pnl_quarter_and_year_columns(client, admin, finance_2050):
    quarterly = client.get("/api/analytics/finance/pnl",
                           params={"year": 2050, "granularity": "quarter"}).json()
    assert quarterly["columns"] == ["T1", "T2", "T3", "T4"]
    results = {row["title"]: row for row in quarterly["result_rows"]}
    assert results["Resultado de explotación"]["values"] == [
        "-400.00", "0.00", "0.00", "50.00",
    ]
    assert results["Resultado financiero"]["values"] == ["0.00", "-3.00", "0.00", "0.00"]
    assert results["Resultado del ejercicio"]["total"] == "-353.00"

    yearly = client.get("/api/analytics/finance/pnl",
                        params={"year": 2050, "granularity": "year"}).json()
    assert yearly["columns"] == ["2050"]
    sales = next(
        account
        for group in yearly["groups"] if group["key"] == "ingresos"
        for account in group["accounts"] if account["code"] == "70550000"
    )
    assert sales["values"] == ["150.00"]
    results = {row["title"]: row for row in yearly["result_rows"]}
    assert results["Resultado del ejercicio"]["values"] == ["-353.00"]

    # Empty year: no groups, zeroed result rows, still all 12 month columns
    empty = client.get("/api/analytics/finance/pnl",
                       params={"year": 2055, "granularity": "month"}).json()
    assert empty["groups"] == []
    assert all(row["total"] == "0.00" for row in empty["result_rows"])

    invalid = client.get("/api/analytics/finance/pnl",
                         params={"year": 2050, "granularity": "week"})
    assert invalid.status_code == 422


# -------------------------------------------------------------- balance sheet


def _section_by_code(section):
    return {row["code"]: row["balance"] for row in section["rows"]}


def _assert_equation(data):
    assert Decimal(data["activo"]["total"]) == (
        Decimal(data["pasivo"]["total"]) + Decimal(data["patrimonio"]["total"])
    )


def test_balance_sheet_year_end(client, admin, finance_2050):
    response = client.get("/api/analytics/finance/balance", params={"date": "2050-12-31"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["date"] == "2050-12-31"

    activo = _section_by_code(data["activo"])
    assert activo["57250000"] == "851.50"  # 1000 - 300 - 5 + 2 + 104.50 + 50
    assert activo["47250000"] == "9.00"
    assert "43050000" not in activo  # collected in May: zero balances are omitted

    pasivo = _section_by_code(data["pasivo"])
    assert pasivo["40050000"] == "209.00"
    assert pasivo["47750000"] == "4.50"

    patrimonio_rows = data["patrimonio"]["rows"]
    capital = next(row for row in patrimonio_rows if row["code"] == "10500000")
    assert capital["balance"] == "1000.00"
    # Fiscal-year 2050 P&L: only this module posts in 2050 → deterministic
    resultado = next(row for row in patrimonio_rows
                     if row["name"] == "Resultado del ejercicio")
    assert resultado["code"] is None
    assert resultado["balance"] == "-353.00"

    _assert_equation(data)


def test_balance_sheet_mid_year_and_default_date(client, admin, finance_2050):
    march = client.get("/api/analytics/finance/balance", params={"date": "2050-03-31"}).json()
    activo = _section_by_code(march["activo"])
    assert activo["57250000"] == "700.00"    # capital in, payroll out
    assert activo["43050000"] == "104.50"    # invoice not collected yet
    resultado = next(row for row in march["patrimonio"]["rows"]
                     if row["name"] == "Resultado del ejercicio")
    assert resultado["balance"] == "-400.00"  # 100 - 200 - 300
    _assert_equation(march)

    # Default date = today: 2050 entries are in the future and excluded,
    # but the accounting equation holds for whatever other modules posted.
    today = client.get("/api/analytics/finance/balance")
    assert today.status_code == 200, today.text
    data = today.json()
    assert "10500000" not in {row["code"] for row in data["patrimonio"]["rows"]}
    _assert_equation(data)


# -------------------------------------------------------------- trial balance


def test_trial_balance_full_year(client, admin, finance_2050):
    response = client.get("/api/analytics/finance/trial-balance",
                          params={"date_from": "2050-01-01", "date_to": "2050-12-31"})
    assert response.status_code == 200, response.text
    data = response.json()
    rows = {row["code"]: row for row in data["rows"]}
    assert [row["code"] for row in data["rows"]] == sorted(rows)  # ordered by code

    bank = rows["57250000"]
    assert bank["name"] == "Bancos (finanzas)"
    assert (bank["debit_sum"], bank["credit_sum"]) == ("1156.50", "305.00")
    assert (bank["debit_balance"], bank["credit_balance"]) == ("851.50", "0.00")

    capital = rows["10500000"]
    assert (capital["debit_sum"], capital["credit_sum"]) == ("0.00", "1000.00")
    assert (capital["debit_balance"], capital["credit_balance"]) == ("0.00", "1000.00")

    # Settled account: movement in range keeps it listed, with zero balance
    customers = rows["43050000"]
    assert (customers["debit_sum"], customers["credit_sum"]) == ("104.50", "104.50")
    assert (customers["debit_balance"], customers["credit_balance"]) == ("0.00", "0.00")

    totals = data["totals"]
    assert Decimal(totals["debit_sum"]) == Decimal(totals["credit_sum"])
    assert Decimal(totals["debit_balance"]) == Decimal(totals["credit_balance"])
    assert Decimal(totals["debit_sum"]) == sum(
        Decimal(row["debit_sum"]) for row in data["rows"]
    )


def test_trial_balance_opening_balances(client, admin, finance_2050):
    """Q4-only window: prior 2050 movements collapse into opening balances."""
    response = client.get("/api/analytics/finance/trial-balance",
                          params={"date_from": "2050-10-01", "date_to": "2050-12-31"})
    data = response.json()
    rows = {row["code"]: row for row in data["rows"]}

    # No Q4 movement but non-zero opening → included on its net side
    capital = rows["10500000"]
    assert (capital["debit_sum"], capital["credit_sum"]) == ("0.00", "1000.00")
    assert capital["credit_balance"] == "1000.00"
    expenses = rows["62350000"]
    assert (expenses["debit_sum"], expenses["debit_balance"]) == ("200.00", "200.00")

    # Opening + Q4 movement combine
    sales = rows["70550000"]
    assert (sales["debit_sum"], sales["credit_sum"]) == ("0.00", "150.00")
    bank = rows["57250000"]
    assert (bank["debit_sum"], bank["credit_sum"]) == ("851.50", "0.00")

    # Settled before the window and quiet inside it → excluded entirely
    assert "43050000" not in rows

    totals = data["totals"]
    assert Decimal(totals["debit_sum"]) == Decimal(totals["credit_sum"])
    assert Decimal(totals["debit_balance"]) == Decimal(totals["credit_balance"])
