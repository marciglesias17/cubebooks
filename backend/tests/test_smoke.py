"""End-to-end smoke tests over the API: auth, invoicing lifecycle, expense
review, CSV import idempotency and the reconciliation cascade."""

import io
from datetime import date


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok"}


def test_login_and_me(client, admin):
    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == "admin@example.com"
    assert me.json()["role"] == "admin"


def test_seeds_present(client, admin):
    taxes = client.get("/api/catalog/taxes").json()
    assert any(t["name"].startswith("IGI general") for t in taxes)
    profiles = client.get("/api/banking/profiles").json()
    assert any(p["name"].startswith("Wise") for p in profiles)
    series = client.get("/api/catalog/series").json()
    assert any(s["doc_type"] == "invoice" for s in series)


def _default_tax_and_series(client):
    taxes = client.get("/api/catalog/taxes").json()
    tax = next(t for t in taxes if t["is_default"])
    series = client.get("/api/catalog/series").json()
    invoice_series = next(s for s in series if s["doc_type"] == "invoice")
    return tax, invoice_series


def test_invoice_lifecycle(client, admin):
    tax, series = _default_tax_and_series(client)

    contact = client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "ACME Client SL",
        "email": "billing@example.com", "iban": "AD1200012030200359100100",
    }).json()

    invoice = client.post("/api/invoices", json={
        "contact_id": contact["id"], "series_id": series["id"],
        "lines": [
            {"description": "Consultoría", "qty": "10", "unit_price": "100", "tax_id": tax["id"]},
            {"description": "Hosting", "qty": "1", "unit_price": "50", "tax_id": tax["id"]},
        ],
    })
    assert invoice.status_code == 201, invoice.text
    data = invoice.json()
    assert data["status"] == "draft"
    assert data["subtotal"] == "1050.00"
    assert data["tax_total"] == "47.25"       # 4.5% IGI
    assert data["total"] == "1097.25"

    issued = client.post(f"/api/invoices/{data['id']}/issue")
    assert issued.status_code == 200, issued.text
    issued_data = issued.json()
    assert issued_data["status"] == "issued"
    assert issued_data["full_number"] == f"{date.today().year}-0001"

    # Issued documents are immutable
    frozen = client.put(f"/api/invoices/{data['id']}", json={
        "contact_id": contact["id"], "series_id": series["id"],
        "lines": [{"description": "x", "qty": "1", "unit_price": "1"}],
    })
    assert frozen.status_code == 422

    # Sequential numbering
    second = client.post("/api/invoices", json={
        "contact_id": contact["id"], "series_id": series["id"],
        "lines": [{"description": "Extra", "qty": "1", "unit_price": "200", "tax_id": tax["id"]}],
    }).json()
    second_issued = client.post(f"/api/invoices/{second['id']}/issue").json()
    assert second_issued["full_number"] == f"{date.today().year}-0002"


def test_delete_draft_invoice(client, admin):
    tax, series = _default_tax_and_series(client)
    contact = client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Deletable Client SL",
    }).json()

    # A draft can be hard-deleted and is then gone.
    draft = client.post("/api/invoices", json={
        "contact_id": contact["id"], "series_id": series["id"],
        "lines": [{"description": "Borrador", "qty": "1", "unit_price": "10", "tax_id": tax["id"]}],
    }).json()
    deleted = client.delete(f"/api/invoices/{draft['id']}")
    assert deleted.status_code == 204, deleted.text
    assert client.get(f"/api/invoices/{draft['id']}").status_code == 404

    # An issued document is never deletable — it keeps its number and audit trail.
    issued = client.post("/api/invoices", json={
        "contact_id": contact["id"], "series_id": series["id"],
        "lines": [{"description": "Emitida", "qty": "1", "unit_price": "10", "tax_id": tax["id"]}],
    }).json()
    client.post(f"/api/invoices/{issued['id']}/issue")
    rejected = client.delete(f"/api/invoices/{issued['id']}")
    assert rejected.status_code == 422, rejected.text


def test_expense_upload_and_approval(client, admin):
    from tests.conftest import stub_queue

    pdf_bytes = b"%PDF-1.4 fake invoice content for testing"
    upload = client.post(
        "/api/expenses/documents/upload",
        files={"files": ("factura-proveedor.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
    )
    assert upload.status_code == 201, upload.text
    doc = upload.json()[0]
    assert doc["status"] == "received"
    assert any(name == "extract_expense_document" for name, _ in stub_queue.jobs)

    # Same bytes again → no new document (technical dedup)
    again = client.post(
        "/api/expenses/documents/upload",
        files={"files": ("copia.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
    )
    assert again.json()[0]["id"] == doc["id"]

    approve = client.post(f"/api/expenses/documents/{doc['id']}/approve", json={
        "new_supplier_name": "Proveedor Cloud SL",
        "new_supplier_tax_id": "L-123456-A",
        "supplier_invoice_number": "INV-2026-001",
        "issue_date": "2026-06-15",
        "currency": "EUR", "subtotal": "100.00", "tax_total": "4.50", "total": "104.50",
    })
    assert approve.status_code == 200, approve.text
    assert approve.json()["status"] == "pending"
    assert approve.json()["internal_number"].startswith("PUR")

    # Business dedup: same supplier + number + total on a fresh document
    other_pdf = b"%PDF-1.4 same invoice re-sent by the supplier"
    doc2 = client.post(
        "/api/expenses/documents/upload",
        files={"files": ("reenvio.pdf", io.BytesIO(other_pdf), "application/pdf")},
    ).json()[0]
    suppliers = client.get("/api/contacts", params={"kind": "supplier"}).json()
    supplier = next(c for c in suppliers if c["legal_name"] == "Proveedor Cloud SL")
    dup = client.post(f"/api/expenses/documents/{doc2['id']}/approve", json={
        "contact_id": supplier["id"],
        "supplier_invoice_number": "INV-2026-001",
        "currency": "EUR", "subtotal": "100.00", "tax_total": "4.50", "total": "104.50",
    })
    assert dup.status_code == 409


GENERIC_CSV = """Fecha;Concepto;Importe
20/06/2026;TRANSFERENCIA ACME CLIENT SL FRA {number};1097,25
21/06/2026;COMISION MANTENIMIENTO;-12,50
22/06/2026;PAGO PROVEEDOR CLOUD INV-2026-001;-104,50
"""


def test_csv_import_and_reconciliation(client, admin):
    profiles = client.get("/api/banking/profiles").json()
    generic = next(p for p in profiles if p["name"].startswith("Genérico"))

    account = client.post("/api/banking/accounts", json={
        "name": "Banco Test", "currency": "EUR",
    }).json()

    invoices = client.get("/api/invoices").json()["items"]
    number = next(
        i["full_number"] for i in invoices if i["full_number"] == f"{date.today().year}-0001"
    )
    csv_content = GENERIC_CSV.replace("{number}", number).encode()

    # Preview (dry-run)
    preview = client.post(
        f"/api/banking/accounts/{account['id']}/import/preview",
        params={"profile_id": generic["id"]},
        files={"file": ("extracto.csv", io.BytesIO(csv_content), "text/csv")},
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["rows_valid"] == 3

    # Real import
    result = client.post(
        f"/api/banking/accounts/{account['id']}/import",
        params={"profile_id": generic["id"]},
        files={"file": ("extracto.csv", io.BytesIO(csv_content), "text/csv")},
    )
    assert result.status_code == 200, result.text
    assert result.json()["rows_imported"] == 3

    # Exact same file again → whole-file dedup
    repeat = client.post(
        f"/api/banking/accounts/{account['id']}/import",
        params={"profile_id": generic["id"]},
        files={"file": ("extracto2.csv", io.BytesIO(csv_content), "text/csv")},
    )
    assert repeat.status_code == 409

    # Overlapping file (same rows + one new) → only the new row imports
    extended = csv_content + b"23/06/2026;OTRO MOVIMIENTO;-5,00\n"
    overlap = client.post(
        f"/api/banking/accounts/{account['id']}/import",
        params={"profile_id": generic["id"]},
        files={"file": ("extracto3.csv", io.BytesIO(extended), "text/csv")},
    )
    assert overlap.status_code == 200
    assert overlap.json()["rows_imported"] == 1
    assert overlap.json()["rows_duplicated"] == 3

    # Reconciliation: level 1 (reference contains invoice number) must auto-match
    run = client.post("/api/recon/run", params={"account_id": account["id"]})
    assert run.status_code == 200, run.text
    stats = run.json()
    assert stats["auto"] >= 1, stats

    page = client.get("/api/banking/transactions", params={"account_id": account["id"]}).json()
    txs = page["items"]
    assert page["total"] == len(txs)  # everything fits in the default page
    credit = next(t for t in txs if t["amount"] == "1097.25")
    assert credit["status"] == "matched_auto"

    invoices = client.get("/api/invoices").json()["items"]
    paid = next(i for i in invoices if i["full_number"] == number)
    assert paid["status"] == "paid"
    assert paid["effective_status"] == "paid"

    # The supplier payment (level 2/4: amount + name) should at least be suggested
    debit = next(t for t in txs if t["amount"] == "-104.50")
    assert debit["status"] in ("matched_auto", "suggested"), debit


def test_dashboard_and_reports(client, admin):
    dashboard = client.get("/api/reports/dashboard")
    assert dashboard.status_code == 200
    data = dashboard.json()
    assert "receivable_total" in data and "accounts" in data

    tax_summary = client.get("/api/reports/tax-summary", params={"year": 2026})
    assert tax_summary.status_code == 200

    export = client.get("/api/reports/export/invoices.csv", params={"year": 2026})
    assert export.status_code == 200
    assert "numero" in export.text


def test_settings_configurability(client, admin):
    # Typed settings registry + roundtrip
    registry = client.get("/api/settings/registry").json()
    assert "reconciliation" in registry and "ai" in registry

    updated = client.put("/api/settings/values/reconciliation", json={
        "date_window_days": 30, "amount_tolerance_abs": 5.0,
        "amount_tolerance_pct": 2.0, "fuzzy_auto_threshold": 95.0,
        "fuzzy_margin": 10.0, "suggest_threshold": 65.0,
    })
    assert updated.status_code == 200
    assert updated.json()["value"]["date_window_days"] == 30

    # SMTP account with write-only secret. Only one account per org is allowed
    # (single editable account), so upsert: update the existing one if present.
    smtp_payload = {
        "name": "Main", "host": "smtp.test.local", "username": "mailer",
        "password": "super-secret", "from_addr": "facturas@example.com",
        "is_default": True,
    }
    existing = client.get("/api/settings/smtp").json()
    if existing:
        smtp = client.put(f"/api/settings/smtp/{existing[0]['id']}", json=smtp_payload)
        assert smtp.status_code == 200, smtp.text
    else:
        smtp = client.post("/api/settings/smtp", json=smtp_payload)
        assert smtp.status_code == 201, smtp.text
    assert smtp.json()["password"] == "••••••••"   # never echoed back


def test_invoice_duplicate_and_editable_payment_method(client, admin):
    tax, series = _default_tax_and_series(client)

    contact = client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Dup Client SL",
    }).json()

    source = client.post("/api/invoices", json={
        "contact_id": contact["id"], "series_id": series["id"],
        "payment_method": "Transferencia",
        "lines": [
            {"description": "Servicio A", "qty": "3", "unit_price": "100", "tax_id": tax["id"]},
            {"description": "Servicio B", "qty": "1", "unit_price": "40", "tax_id": tax["id"]},
        ],
    }).json()
    issued = client.post(f"/api/invoices/{source['id']}/issue").json()
    assert issued["status"] == "issued"

    # Duplicate: a fresh numberless draft copying contact/lines/totals.
    dup = client.post(f"/api/invoices/{source['id']}/duplicate")
    assert dup.status_code == 201, dup.text
    dup_data = dup.json()
    assert dup_data["id"] != source["id"]
    assert dup_data["status"] == "draft"
    assert dup_data["full_number"] is None
    assert dup_data["payment_method"] == "Transferencia"
    assert dup_data["total"] == issued["total"]
    assert len(dup_data["lines"]) == 2

    # Payment method stays editable on the ISSUED invoice, even though the full
    # update endpoint is locked (test_invoice_lifecycle proves it returns 422).
    patched = client.patch(
        f"/api/invoices/{source['id']}/payment-method",
        json={"payment_method": "Domiciliación"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["payment_method"] == "Domiciliación"
    assert patched.json()["status"] == "issued"
