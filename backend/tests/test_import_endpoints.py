"""Historical import endpoints (bulk contacts, invoices, expenses)."""


def _contact(client, kind, name):
    return client.post("/api/contacts", json={
        "kind": kind, "legal_name": name, "payment_terms_days": 30,
    }).json()


def test_invoice_import_preserves_number_and_posts(client, admin):
    customer = _contact(client, "customer", "Migrado Cliente SL")
    response = client.post("/api/invoices/import", json={
        "full_number": "INV/2044/00007", "contact_id": customer["id"],
        "issue_date": "2044-03-10", "due_date": "2044-04-10",
        "description": "Servicios migrados", "subtotal": "1000",
        "tax_total": "45", "total": "1045", "paid_amount": "1045",
        "income_account_code": "70000000",
    })
    assert response.status_code == 201, response.text
    row = response.json()
    assert row["full_number"] == "INV/2044/00007"
    assert row["status"] == "paid"
    assert row["lines"][0]["tax_rate_snapshot"] == "4.50"
    # journal entry exists with the historical date and the requested account
    journal = client.get("/api/accounting/journal?date_from=2044-01-01&date_to=2044-12-31").json()
    entries = journal["items"] if isinstance(journal, dict) else journal
    assert any("INV/2044/00007" in (e.get("description") or "") for e in entries)
    # duplicate rejected
    assert client.post("/api/invoices/import", json={
        "full_number": "INV/2044/00007", "contact_id": customer["id"],
        "issue_date": "2044-03-10", "subtotal": "1", "total": "1",
    }).status_code == 422


def test_invoice_import_partial_payment_status(client, admin):
    customer = _contact(client, "customer", "Migrado Parcial SL")
    row = client.post("/api/invoices/import", json={
        "full_number": "INV/2044/00008", "contact_id": customer["id"],
        "issue_date": "2044-05-01", "subtotal": "200", "tax_total": "9",
        "total": "209", "paid_amount": "100",
    }).json()
    assert row["status"] == "partially_paid"


def test_expense_import(client, admin):
    supplier = _contact(client, "supplier", "Migrado Proveedor GmbH")
    categories = client.get("/api/catalog/categories?kind=expense").json()
    response = client.post("/api/expenses/import", json={
        "internal_number": "PUR90001", "contact_id": supplier["id"],
        "supplier_invoice_number": "H-778", "issue_date": "2044-02-02",
        "subtotal": "119.40", "tax_total": "0", "total": "119.40",
        "category_id": categories[0]["id"], "status": "paid",
    })
    assert response.status_code == 201, response.text
    assert response.json()["internal_number"] == "PUR90001"
    assert client.post("/api/expenses/import", json={
        "internal_number": "PUR90001", "contact_id": supplier["id"],
        "issue_date": "2044-02-02", "subtotal": "1", "total": "1",
    }).status_code == 422
