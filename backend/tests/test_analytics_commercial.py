"""Commercial analytics tests: sales by customer/month with credit-note
subtraction, purchases by supplier/category/month (incl. merchant-only
expenses) and per-account bank flows from an imported CSV.

Uses dedicated series, contacts and far-off dates (2060/2061) so assertions
stay isolated from documents created by other test modules sharing the
session-scoped database.
"""

import io

import pytest

SALES_WINDOW = {"date_from": "2060-01-01", "date_to": "2060-12-31"}


@pytest.fixture(scope="module")
def acs_series(client, admin):
    """Dedicated invoice + credit-note series so default numbering elsewhere
    is unaffected."""
    invoice_series = client.post("/api/catalog/series", json={
        "doc_type": "invoice", "prefix": "ACS", "format": "ACS-%YYYY%-%NNNN%",
        "year_reset": True, "is_default": False,
    })
    assert invoice_series.status_code == 201, invoice_series.text
    credit_series = client.post("/api/catalog/series", json={
        "doc_type": "credit_note", "prefix": "ACR", "format": "ACR-%YYYY%-%NNNN%",
        "year_reset": True, "is_default": False,
    })
    assert credit_series.status_code == 201, credit_series.text
    return invoice_series.json(), credit_series.json()


@pytest.fixture(scope="module")
def acs_customers(client, admin):
    alpha = client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Analytics Cliente Alpha SL",
    }).json()
    beta = client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Analytics Cliente Beta SL",
    }).json()
    return alpha, beta


@pytest.fixture(scope="module")
def acs_sales_data(client, admin, acs_series, acs_customers):
    """Issued documents (default 4.5% IGI) in fiscal year 2060:

    - Alpha: invoices 1000 (2060-01-10) and 500 (2060-02-05)
    - Beta: invoice 800 (2060-01-20), credit note 300 (2060-02-10)
    - Beta: a draft invoice that must never show up in analytics
    """
    invoice_series, credit_series = acs_series
    alpha, beta = acs_customers
    taxes = client.get("/api/catalog/taxes").json()
    tax = next(t for t in taxes if t["is_default"])

    def make(contact, unit_price, issue_date, *, kind="invoice", rectifies=None):
        series = credit_series if kind == "credit_note" else invoice_series
        draft = client.post("/api/invoices", json={
            "kind": kind, "contact_id": contact["id"], "series_id": series["id"],
            "rectifies_invoice_id": rectifies,
            "lines": [{"description": "Servicio analytics", "qty": "1",
                       "unit_price": unit_price, "tax_id": tax["id"]}],
        })
        assert draft.status_code == 201, draft.text
        issued = client.post(
            f"/api/invoices/{draft.json()['id']}/issue", params={"issue_date": issue_date}
        )
        assert issued.status_code == 200, issued.text
        return issued.json()

    make(alpha, "1000", "2060-01-10")
    make(alpha, "500", "2060-02-05")
    b1 = make(beta, "800", "2060-01-20")
    make(beta, "300", "2060-02-10", kind="credit_note", rectifies=b1["id"])

    draft = client.post("/api/invoices", json={
        "contact_id": beta["id"], "series_id": invoice_series["id"],
        "lines": [{"description": "Borrador analytics", "qty": "1",
                   "unit_price": "9999", "tax_id": tax["id"]}],
    })
    assert draft.status_code == 201, draft.text
    return b1


# ---------------------------------------------------------------------- sales


def test_sales_by_customer_ordering_and_credit_note_subtraction(
    client, admin, acs_sales_data, acs_customers
):
    alpha, beta = acs_customers
    data = client.get("/api/analytics/commercial/sales", params=SALES_WINDOW).json()

    assert [row["contact_id"] for row in data["by_customer"]] == [alpha["id"], beta["id"]]

    first, second = data["by_customer"]
    assert first["name"] == "Analytics Cliente Alpha SL"
    assert first["invoices"] == 2
    assert first["subtotal"] == "1500.00"
    assert first["total"] == "1567.50"  # 1045.00 + 522.50

    # Credit note subtracts from Beta but does not count as an invoice;
    # the 9999 draft is excluded entirely.
    assert second["name"] == "Analytics Cliente Beta SL"
    assert second["invoices"] == 1
    assert second["subtotal"] == "500.00"   # 800 - 300
    assert second["total"] == "522.50"      # 836.00 - 313.50


def test_sales_by_month_buckets_and_date_filter(client, admin, acs_sales_data):
    data = client.get("/api/analytics/commercial/sales", params=SALES_WINDOW).json()
    assert data["by_month"] == [
        {"month": "2060-01", "subtotal": "1800.00", "total": "1881.00"},
        {"month": "2060-02", "subtotal": "200.00", "total": "209.00"},
    ]

    # Narrowing the window drops January and flips Beta to a net credit
    february = client.get("/api/analytics/commercial/sales", params={
        "date_from": "2060-02-01", "date_to": "2060-02-28",
    }).json()
    assert february["by_month"] == [
        {"month": "2060-02", "subtotal": "200.00", "total": "209.00"},
    ]
    beta_row = next(
        row for row in february["by_customer"]
        if row["name"] == "Analytics Cliente Beta SL"
    )
    assert beta_row["invoices"] == 0
    assert beta_row["total"] == "-313.50"


# ------------------------------------------------------------------ purchases


@pytest.fixture(scope="module")
def acs_purchases_data(client, admin):
    """Expenses in fiscal year 2060: two for a supplier contact (categorized)
    plus one merchant-only, uncategorized expense.

    The default purchase series is shared by every module in the session DB
    and test_filters asserts absolute PUR numbers, so the counter is parked
    at 80001 while these expenses are created and restored right after
    (test_import_endpoints already claims PUR90001).
    """
    categories = client.get("/api/catalog/categories").json()
    gestoria = next(c for c in categories if c["name"] == "Gestoría y profesionales")

    all_series = client.get("/api/catalog/series").json()
    purchase_series = next(
        s for s in all_series if s["doc_type"] == "purchase" and s["is_default"]
    )
    original = {
        field: purchase_series[field]
        for field in ("doc_type", "prefix", "format", "next_number", "year_reset", "is_default")
    }
    parked = client.put(
        f"/api/catalog/series/{purchase_series['id']}",
        json={**original, "next_number": 80001},
    )
    assert parked.status_code == 200, parked.text

    first = client.post("/api/expenses", json={
        "new_supplier_name": "Analytics Proveedor Uno SL",
        "supplier_invoice_number": "ACS-SUP-1", "issue_date": "2060-03-05",
        "subtotal": "200.00", "tax_total": "9.00", "total": "209.00",
        "category_id": gestoria["id"],
    })
    assert first.status_code == 201, first.text
    suppliers = client.get("/api/contacts", params={"kind": "supplier"}).json()
    uno = next(c for c in suppliers if c["legal_name"] == "Analytics Proveedor Uno SL")
    second = client.post("/api/expenses", json={
        "contact_id": uno["id"],
        "supplier_invoice_number": "ACS-SUP-2", "issue_date": "2060-04-10",
        "subtotal": "100.00", "tax_total": "4.50", "total": "104.50",
        "category_id": gestoria["id"],
    })
    assert second.status_code == 201, second.text

    merchant = client.post("/api/expenses", json={
        "merchant": "Analytics Merchant Cafe", "issue_date": "2060-03-20",
        "subtotal": "50.00", "tax_total": "0", "total": "50.00",
    })
    assert merchant.status_code == 201, merchant.text

    restored = client.put(
        f"/api/catalog/series/{purchase_series['id']}", json=original
    )
    assert restored.status_code == 200, restored.text
    return uno, gestoria


def test_purchases_by_supplier_includes_merchant_only_expense(
    client, admin, acs_purchases_data
):
    uno, _gestoria = acs_purchases_data
    data = client.get("/api/analytics/commercial/purchases", params=SALES_WINDOW).json()

    assert data["by_supplier"] == [
        {"contact_id": uno["id"], "name": "Analytics Proveedor Uno SL",
         "count": 2, "subtotal": "300.00", "total": "313.50"},
        {"contact_id": None, "name": "Analytics Merchant Cafe",
         "count": 1, "subtotal": "50.00", "total": "50.00"},
    ]


def test_purchases_by_category_and_month(client, admin, acs_purchases_data):
    _uno, gestoria = acs_purchases_data
    data = client.get("/api/analytics/commercial/purchases", params=SALES_WINDOW).json()

    assert data["by_category"] == [
        {"category_id": gestoria["id"], "name": "Gestoría y profesionales",
         "total": "313.50"},
        {"category_id": None, "name": None, "total": "50.00"},
    ]
    assert data["by_month"] == [
        {"month": "2060-03", "subtotal": "250.00", "total": "259.00"},
        {"month": "2060-04", "subtotal": "100.00", "total": "104.50"},
    ]

    # Date window keeps only April
    april = client.get("/api/analytics/commercial/purchases", params={
        "date_from": "2060-04-01", "date_to": "2060-04-30",
    }).json()
    assert april["by_month"] == [
        {"month": "2060-04", "subtotal": "100.00", "total": "104.50"},
    ]
    assert april["by_supplier"][0]["count"] == 1


# ------------------------------------------------------------------ bank flows


@pytest.fixture(scope="module")
def acs_bank_account(client, admin):
    """Account with movements in 2061 imported through the generic CSV profile
    (same pattern as the reconciliation tests)."""
    profiles = client.get("/api/banking/profiles").json()
    generic = next(p for p in profiles if p["name"].startswith("Genérico"))
    account = client.post("/api/banking/accounts", json={
        "name": "Banco Analytics", "currency": "EUR",
    }).json()
    csv_content = (
        b"Fecha;Concepto;Importe\n"
        b"05/01/2061;INGRESO CLIENTE ANALYTICS;1000,00\n"
        b"10/01/2061;PAGO PROVEEDOR ANALYTICS;-400,00\n"
        b"15/02/2061;PAGO ALQUILER ANALYTICS;-250,50\n"
    )
    result = client.post(
        f"/api/banking/accounts/{account['id']}/import",
        params={"profile_id": generic["id"]},
        files={"file": ("acs.csv", io.BytesIO(csv_content), "text/csv")},
    )
    assert result.status_code == 200, result.text
    assert result.json()["rows_imported"] == 3
    return account


def test_bank_flows_in_out_net_per_month(client, admin, acs_bank_account):
    data = client.get("/api/analytics/commercial/bank-flows", params={
        "date_from": "2061-01-01", "date_to": "2061-12-31",
    }).json()
    account = next(
        a for a in data["accounts"] if a["account_id"] == acs_bank_account["id"]
    )

    assert account["name"] == "Banco Analytics"
    assert account["currency"] == "EUR"
    assert account["months"] == [
        {"month": "2061-01", "in": "1000.00", "out": "400.00", "net": "600.00"},
        {"month": "2061-02", "in": "0.00", "out": "250.50", "net": "-250.50"},
    ]
    assert account["totals"] == {"in": "1000.00", "out": "650.50", "net": "349.50"}

    # Other accounts show no activity in this far-off window
    for other in data["accounts"]:
        if other["account_id"] != acs_bank_account["id"]:
            assert other["months"] == []
            assert other["totals"]["net"] == "0.00"


def test_bank_flows_date_filter_narrows_months(client, admin, acs_bank_account):
    data = client.get("/api/analytics/commercial/bank-flows", params={
        "date_from": "2061-02-01", "date_to": "2061-02-28",
    }).json()
    account = next(
        a for a in data["accounts"] if a["account_id"] == acs_bank_account["id"]
    )
    assert account["months"] == [
        {"month": "2061-02", "in": "0.00", "out": "250.50", "net": "-250.50"},
    ]
    assert account["totals"] == {"in": "0.00", "out": "250.50", "net": "-250.50"}
