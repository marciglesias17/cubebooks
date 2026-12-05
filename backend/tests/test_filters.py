"""List-contract tests: filters, pagination and sums on invoices/expenses,
PUR numbering on purchase approval + manual creation, and the automatic
journal posting on invoice issue.

Uses a dedicated number series, dedicated contacts and far-off dates (2030)
so assertions stay isolated from documents created by other test modules
sharing the session-scoped database.
"""

import io
from decimal import Decimal

import pytest


@pytest.fixture(scope="module")
def flt_series(client, admin):
    """Separate invoice series so the default one keeps its numbering for
    the smoke tests."""
    created = client.post("/api/catalog/series", json={
        "doc_type": "invoice", "prefix": "FLT", "format": "%YYYY%-%NNNN%",
        "year_reset": True, "is_default": False,
    })
    assert created.status_code == 201, created.text
    return created.json()


@pytest.fixture(scope="module")
def flt_contact(client, admin):
    return client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Cliente Filtros SL",
    }).json()


@pytest.fixture(scope="module")
def flt_invoices(client, admin, flt_series, flt_contact):
    """Three issued invoices with the default 4.5% IGI:
    A: 2030-03-10, 100 + 4.50, tag consulting
    B: 2030-04-20, 200 + 9.00, tag hosting
    C: 2030-05-05, 300 + 13.50, tag consulting, due date already past
    """
    taxes = client.get("/api/catalog/taxes").json()
    tax = next(t for t in taxes if t["is_default"])

    def make(unit_price, issue_date, tags, due_date=None):
        payload = {
            "contact_id": flt_contact["id"], "series_id": flt_series["id"],
            "tags": tags,
            "lines": [{"description": "Servicio filtros", "qty": "1",
                       "unit_price": unit_price, "tax_id": tax["id"]}],
        }
        if due_date is not None:
            payload["due_date"] = due_date
        draft = client.post("/api/invoices", json=payload)
        assert draft.status_code == 201, draft.text
        issued = client.post(
            f"/api/invoices/{draft.json()['id']}/issue", params={"issue_date": issue_date}
        )
        assert issued.status_code == 200, issued.text
        return issued.json()

    a = make("100", "2030-03-10", ["consulting"])
    b = make("200", "2030-04-20", ["hosting"])
    c = make("300", "2030-05-05", ["consulting"], due_date="2026-01-31")
    return a, b, c


# --------------------------------------------------------------- invoice lists


def test_invoice_list_shape_date_filter_and_sums(client, admin, flt_invoices):
    a, b, c = flt_invoices

    page = client.get("/api/invoices", params={
        "q": "Cliente Filtros", "date_from": "2030-01-01", "date_to": "2030-12-31",
    })
    assert page.status_code == 200, page.text
    data = page.json()
    assert data["total"] == 3
    assert {i["full_number"] for i in data["items"]} == {
        a["full_number"], b["full_number"], c["full_number"],
    }
    # Sums cover the whole filtered set
    assert data["sum_subtotal"] == "600.00"
    assert data["sum_tax"] == "27.00"
    assert data["sum_total"] == "627.00"

    first = next(i for i in data["items"] if i["full_number"] == a["full_number"])
    assert first["contact_name"] == "Cliente Filtros SL"
    assert first["effective_status"] == "issued"  # due date in the future
    assert first["tags"] == ["consulting"]

    # Narrow window keeps only B, with matching sums
    windowed = client.get("/api/invoices", params={
        "q": "Cliente Filtros", "date_from": "2030-04-01", "date_to": "2030-04-30",
    }).json()
    assert windowed["total"] == 1
    assert windowed["items"][0]["full_number"] == b["full_number"]
    assert windowed["sum_subtotal"] == "200.00"
    assert windowed["sum_tax"] == "9.00"
    assert windowed["sum_total"] == "209.00"


def test_invoice_q_by_number_and_effective_status(client, admin, flt_invoices):
    _a, _b, c = flt_invoices

    by_number = client.get("/api/invoices", params={"q": c["full_number"]}).json()
    assert by_number["total"] == 1
    item = by_number["items"][0]
    assert item["id"] == c["id"]
    assert item["status"] == "issued"
    assert item["effective_status"] == "overdue"  # due 2026-01-31 is past
    assert by_number["sum_total"] == "313.50"


def test_invoice_tag_filter_and_pagination(client, admin, flt_invoices):
    tagged = client.get("/api/invoices", params={
        "q": "Cliente Filtros", "tag": "consulting",
    }).json()
    assert tagged["total"] == 2
    assert tagged["sum_total"] == "418.00"  # 104.50 + 313.50

    # A one-item page still reports totals/sums for the whole filtered set
    page = client.get("/api/invoices", params={
        "q": "Cliente Filtros", "limit": 1, "offset": 1,
    }).json()
    assert page["total"] == 3
    assert len(page["items"]) == 1
    assert page["sum_total"] == "627.00"


def test_invoice_drafts_only_without_date_filter(client, admin, flt_invoices, flt_contact):
    draft = client.post("/api/invoices", json={
        "contact_id": flt_contact["id"],
        "lines": [{"description": "Borrador", "qty": "1", "unit_price": "10"}],
    })
    assert draft.status_code == 201, draft.text

    everything = client.get("/api/invoices", params={"q": "Cliente Filtros"}).json()
    dated = client.get("/api/invoices", params={
        "q": "Cliente Filtros", "date_from": "2030-01-01", "date_to": "2030-12-31",
    }).json()
    assert everything["total"] == 4       # includes the NULL-issue_date draft
    assert dated["total"] == 3            # date filter drops it


# ------------------------------------------------- purchases and PUR numbering


def _upload_doc(client, payload: bytes):
    result = client.post(
        "/api/expenses/documents/upload",
        files={"files": ("factura.pdf", io.BytesIO(payload), "application/pdf")},
    )
    assert result.status_code == 201, result.text
    return result.json()[0]


def test_purchase_numbers_on_approve_and_manual_create(client, admin):
    categories = client.get("/api/catalog/categories").json()
    gestoria = next(c for c in categories if c["name"] == "Gestoría y profesionales")

    # First approval takes PUR00001
    doc1 = _upload_doc(client, b"%PDF-1.4 filters purchase document one")
    first = client.post(f"/api/expenses/documents/{doc1['id']}/approve", json={
        "new_supplier_name": "Proveedor Filtros Uno SL",
        "supplier_invoice_number": "FLT-SUP-1",
        "issue_date": "2030-03-15",
        "subtotal": "40.00", "tax_total": "1.80", "total": "41.80",
        "category_id": gestoria["id"],
    })
    assert first.status_code == 200, first.text
    assert first.json()["internal_number"] == "PUR00001"

    # Second approval continues the sequence
    doc2 = _upload_doc(client, b"%PDF-1.4 filters purchase document two")
    second = client.post(f"/api/expenses/documents/{doc2['id']}/approve", json={
        "new_supplier_name": "Proveedor Filtros Dos SL",
        "supplier_invoice_number": "FLT-SUP-2",
        "issue_date": "2030-04-15",
        "subtotal": "60.00", "tax_total": "2.70", "total": "62.70",
    })
    assert second.status_code == 200, second.text
    assert second.json()["internal_number"] == "PUR00002"

    # Manual creation shares the same series and supports the extra fields
    manual = client.post("/api/expenses", json={
        "new_supplier_name": "Proveedor Filtros Tres SL",
        "supplier_invoice_number": "FLT-SUP-3",
        "issue_date": "2030-05-15",
        "subtotal": "80.00", "tax_total": "3.60", "total": "83.60",
        "tags": ["oficina"], "payment_method": "card", "notes": "alta manual",
    })
    assert manual.status_code == 201, manual.text
    created = manual.json()
    assert created["internal_number"] == "PUR00003"
    assert created["status"] == "pending"
    assert created["tags"] == ["oficina"]
    assert created["payment_method"] == "card"
    assert created["notes"] == "alta manual"

    # Business dedup also guards manual entries
    suppliers = client.get("/api/contacts", params={"kind": "supplier"}).json()
    tres = next(c for c in suppliers if c["legal_name"] == "Proveedor Filtros Tres SL")
    dup = client.post("/api/expenses", json={
        "contact_id": tres["id"], "supplier_invoice_number": "FLT-SUP-3",
        "subtotal": "80.00", "tax_total": "3.60", "total": "83.60",
    })
    assert dup.status_code == 409

    # Neither contact_id nor new_supplier_name → invalid state
    missing = client.post("/api/expenses", json={
        "subtotal": "1.00", "tax_total": "0", "total": "1.00",
    })
    assert missing.status_code == 422


def test_expense_list_filters_and_sums(client, admin):
    data = client.get("/api/expenses", params={"q": "Proveedor Filtros"}).json()
    assert data["total"] == 3
    assert data["sum_subtotal"] == "180.00"
    assert data["sum_tax"] == "8.10"
    assert data["sum_total"] == "188.10"

    first = next(i for i in data["items"] if i["internal_number"] == "PUR00001")
    assert first["contact_name"] == "Proveedor Filtros Uno SL"
    assert first["category_name"] == "Gestoría y profesionales"

    # q matches the internal PUR number too
    by_internal = client.get("/api/expenses", params={"q": "PUR00002"}).json()
    assert by_internal["total"] == 1
    assert by_internal["items"][0]["supplier_invoice_number"] == "FLT-SUP-2"

    # Date window on issue_date
    windowed = client.get("/api/expenses", params={
        "q": "Proveedor Filtros", "date_from": "2030-04-01", "date_to": "2030-04-30",
    }).json()
    assert windowed["total"] == 1
    assert windowed["items"][0]["internal_number"] == "PUR00002"
    assert windowed["sum_total"] == "62.70"

    # Tag filter (Python-side over the JSON list)
    tagged = client.get("/api/expenses", params={
        "q": "Proveedor Filtros", "tag": "oficina",
    }).json()
    assert tagged["total"] == 1
    assert tagged["items"][0]["internal_number"] == "PUR00003"


# ------------------------------------------------------- accounting side effects


def test_invoice_issue_posts_balanced_journal_entry(client, admin, flt_invoices):
    a, _b, _c = flt_invoices

    page = client.get("/api/accounting/journal", params={
        "date_from": "2030-03-01", "date_to": "2030-03-31", "source": "invoice",
    })
    assert page.status_code == 200, page.text
    entries = page.json()["items"]
    entry = next(e for e in entries if a["full_number"] in e["description"])
    assert entry["source"] == "invoice"

    debit = sum(Decimal(line["debit"]) for line in entry["lines"])
    credit = sum(Decimal(line["credit"]) for line in entry["lines"])
    assert debit == credit == Decimal("104.50")
    assert {line["account_code"] for line in entry["lines"]} == {
        "43000000", "70500000", "47700000",
    }


def test_expense_approval_posts_balanced_journal_entry(client, admin):
    # PUR00001 was approved with issue date 2030-03-15 (see numbering test)
    page = client.get("/api/accounting/journal", params={
        "date_from": "2030-03-01", "date_to": "2030-03-31", "source": "expense",
    })
    assert page.status_code == 200, page.text
    entry = next(e for e in page.json()["items"] if "PUR00001" in e["description"])

    debit = sum(Decimal(line["debit"]) for line in entry["lines"])
    credit = sum(Decimal(line["credit"]) for line in entry["lines"])
    assert debit == credit == Decimal("41.80")
    # Category "Gestoría y profesionales" maps to 62300000
    assert {line["account_code"] for line in entry["lines"]} == {
        "62300000", "47200000", "40000000",
    }


def test_void_reverses_invoice_postings(client, admin, flt_series, flt_contact):
    draft = client.post("/api/invoices", json={
        "contact_id": flt_contact["id"], "series_id": flt_series["id"],
        "lines": [{"description": "Anulable", "qty": "1", "unit_price": "50"}],
    }).json()
    issued = client.post(
        f"/api/invoices/{draft['id']}/issue", params={"issue_date": "2030-06-01"}
    ).json()

    voided = client.post(f"/api/invoices/{draft['id']}/void")
    assert voided.status_code == 200, voided.text
    assert voided.json()["status"] == "voided"

    page = client.get("/api/accounting/journal", params={
        "source": "invoice", "q": issued["full_number"],
    }).json()
    entries = [e for e in page["items"] if issued["full_number"] in e["description"]]
    assert len(entries) == 2
    original = next(e for e in entries if e["reverses_entry_id"] is None)
    reversal = next(e for e in entries if e["reverses_entry_id"] is not None)
    assert reversal["reverses_entry_id"] == original["id"]

    # Mirror entry: debit/credit swapped, still balanced
    by_code = {line["account_code"]: line for line in reversal["lines"]}
    assert (by_code["43000000"]["debit"], by_code["43000000"]["credit"]) == ("0.00", "50.00")
    assert (by_code["70500000"]["debit"], by_code["70500000"]["credit"]) == ("50.00", "0.00")


def test_unmatch_reverses_reconciliation_postings(client, admin):
    profiles = client.get("/api/banking/profiles").json()
    generic = next(p for p in profiles if p["name"].startswith("Genérico"))
    account = client.post("/api/banking/accounts", json={
        "name": "Banco Filtros", "currency": "EUR",
    }).json()
    csv_content = b"Fecha;Concepto;Importe\n01/03/2030;COMISION FILTROS;-7,77\n"
    result = client.post(
        f"/api/banking/accounts/{account['id']}/import",
        params={"profile_id": generic["id"]},
        files={"file": ("flt.csv", io.BytesIO(csv_content), "text/csv")},
    )
    assert result.status_code == 200, result.text

    txs = client.get(
        "/api/banking/transactions", params={"account_id": account["id"]}
    ).json()["items"]
    tx = txs[0]

    # Manual write-off posts a fee entry against the bank ledger account
    match = client.post(f"/api/recon/transactions/{tx['id']}/match", json={
        "target_type": "writeoff", "writeoff_kind": "bank_fee",
    })
    assert match.status_code == 200, match.text
    posted = client.get("/api/accounting/journal", params={
        "source": "reconciliation", "q": "Banco Filtros",
    }).json()
    assert posted["total"] == 1
    entry = posted["items"][0]
    assert {line["account_code"] for line in entry["lines"]} == {"62600000", "57200000"}
    assert sum(Decimal(line["debit"]) for line in entry["lines"]) == Decimal("7.77")

    # Unmatching creates the mirror reversal before dropping the link
    unmatched = client.post(f"/api/recon/transactions/{tx['id']}/unmatch")
    assert unmatched.status_code == 200, unmatched.text
    after = client.get("/api/accounting/journal", params={
        "source": "reconciliation", "q": "Banco Filtros",
    }).json()
    assert after["total"] == 2
    reversal = next(e for e in after["items"] if e["reverses_entry_id"] is not None)
    assert reversal["reverses_entry_id"] == entry["id"]


def test_transactions_uncategorized_filter(client, admin):
    profiles = client.get("/api/banking/profiles").json()
    generic = next(p for p in profiles if p["name"].startswith("Genérico"))
    account = client.post("/api/banking/accounts", json={
        "name": "Banco Sin Categoría", "currency": "EUR",
    }).json()
    csv_content = (
        b"Fecha;Concepto;Importe\n"
        b"01/03/2031;SUSCRIPCION FLT;-10,00\n"
        b"02/03/2031;VARIOS FLT;-20,00\n"
    )
    result = client.post(
        f"/api/banking/accounts/{account['id']}/import",
        params={"profile_id": generic["id"]},
        files={"file": ("flt-uncat.csv", io.BytesIO(csv_content), "text/csv")},
    )
    assert result.status_code == 200, result.text

    txs = client.get(
        "/api/banking/transactions", params={"account_id": account["id"]}
    ).json()["items"]
    assert len(txs) == 2
    category = client.get("/api/catalog/categories", params={"kind": "expense"}).json()[0]
    patched = client.patch(
        f"/api/banking/transactions/{txs[0]['id']}",
        json={"category_id": category["id"]},
    )
    assert patched.status_code == 200, patched.text

    uncat = client.get("/api/banking/transactions", params={
        "account_id": account["id"], "uncategorized": True,
    }).json()
    assert uncat["total"] == 1
    assert uncat["items"][0]["id"] == txs[1]["id"]

    by_cat = client.get("/api/banking/transactions", params={
        "account_id": account["id"], "category_id": category["id"],
    }).json()
    assert by_cat["total"] == 1
    assert by_cat["items"][0]["id"] == txs[0]["id"]
