"""Quote (presupuesto) lifecycle tests: creation with the default P- series,
issuing without ledger postings, listing isolation from invoices, accept →
convert into a linked draft invoice, and normal accounting once the converted
invoice is issued.

Uses fiscal year 2032 (untouched by other test modules) so journal assertions
stay isolated in the shared session-scoped database.
"""

import uuid
from decimal import Decimal

import pytest


@pytest.fixture(scope="module")
def q_contact(client, admin):
    return client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Cliente Presupuestos SL",
        "email": "presupuestos@example.com",
    }).json()


@pytest.fixture(scope="module")
def q_tax(client, admin):
    taxes = client.get("/api/catalog/taxes").json()
    return next(t for t in taxes if t["is_default"])  # IGI general 4.5%


@pytest.fixture(scope="module")
def q_service(client, admin, q_tax):
    created = client.post("/api/services", json={
        "code": "QSRV-1", "name": "Mantenimiento mensual",
        "unit_price": "150", "tax_id": q_tax["id"],
    })
    assert created.status_code == 201, created.text
    return created.json()


@pytest.fixture(scope="module")
def issued_quote(client, admin, q_contact, q_tax, q_service):
    """A quote issued on 2032-03-10: 1000 + 2×150 = 1300 base, 58.50 IGI."""
    draft = client.post("/api/quotes", json={
        "contact_id": q_contact["id"],
        "due_date": "2032-04-10",       # validity date
        "tags": ["proyecto"],
        "payment_method": "Transferencia",
        "notes": "Validez 30 días",
        "lines": [
            {"description": "Implantación", "qty": "1", "unit_price": "1000",
             "tax_id": q_tax["id"]},
            {"description": "Mantenimiento mensual", "qty": "2", "unit_price": "150",
             "tax_id": q_tax["id"], "service_id": q_service["id"]},
        ],
    })
    assert draft.status_code == 201, draft.text
    data = draft.json()
    assert data["kind"] == "quote"
    assert data["status"] == "draft"
    assert data["series_id"] is not None   # default quote series applied

    issued = client.post(
        f"/api/quotes/{data['id']}/issue", params={"issue_date": "2032-03-10"}
    )
    assert issued.status_code == 200, issued.text
    return issued.json()


def test_create_and_issue_numbers_from_quote_series(client, admin, issued_quote):
    assert issued_quote["full_number"] == "P-2032-0001"   # seeded P- series
    assert issued_quote["status"] == "issued"
    assert issued_quote["issue_date"] == "2032-03-10"
    assert issued_quote["subtotal"] == "1300.00"
    assert issued_quote["tax_total"] == "58.50"           # 4.5% IGI
    assert issued_quote["total"] == "1358.50"
    assert len(issued_quote["lines"]) == 2


def test_issue_posts_no_journal_entry(client, admin, issued_quote):
    """Quotes never touch the ledger: nothing was posted in 2032."""
    page = client.get("/api/accounting/journal", params={
        "date_from": "2032-01-01", "date_to": "2032-12-31",
    })
    assert page.status_code == 200, page.text
    assert page.json()["total"] == 0


def test_quote_hidden_from_invoices_visible_in_quotes(client, admin, issued_quote):
    invoices = client.get("/api/invoices", params={"q": "Cliente Presupuestos"}).json()
    assert invoices["total"] == 0                # quotes never leak into invoices

    quotes = client.get("/api/quotes", params={"q": "Cliente Presupuestos"}).json()
    assert quotes["total"] == 1
    item = quotes["items"][0]
    assert item["full_number"] == issued_quote["full_number"]
    assert item["contact_name"] == "Cliente Presupuestos SL"
    assert item["tags"] == ["proyecto"]
    assert quotes["sum_subtotal"] == "1300.00"
    assert quotes["sum_tax"] == "58.50"
    assert quotes["sum_total"] == "1358.50"

    # Status and issue-date window filters
    windowed = client.get("/api/quotes", params={
        "q": "Cliente Presupuestos", "status": "issued",
        "date_from": "2032-03-01", "date_to": "2032-03-31",
    }).json()
    assert windowed["total"] == 1
    empty = client.get("/api/quotes", params={
        "q": "Cliente Presupuestos", "status": "accepted",
    }).json()
    assert empty["total"] == 0

    # q also matches the quote number
    by_number = client.get("/api/quotes", params={"q": "P-2032-0001"}).json()
    assert by_number["total"] == 1
    assert by_number["items"][0]["id"] == issued_quote["id"]


def test_quote_detail_and_isolation_from_invoice_endpoints(client, admin, issued_quote):
    detail = client.get(f"/api/quotes/{issued_quote['id']}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["full_number"] == "P-2032-0001"

    # Unknown id → 404 on the quotes endpoint
    missing = client.get(f"/api/quotes/{uuid.uuid4()}")
    assert missing.status_code == 404


def test_update_only_while_draft(client, admin, q_contact, q_tax, issued_quote):
    # Issued quotes are immutable
    frozen = client.put(f"/api/quotes/{issued_quote['id']}", json={
        "contact_id": q_contact["id"],
        "lines": [{"description": "x", "qty": "1", "unit_price": "1"}],
    })
    assert frozen.status_code == 422

    # Drafts can be reworked; totals are recomputed
    draft = client.post("/api/quotes", json={
        "contact_id": q_contact["id"],
        "lines": [{"description": "Borrador", "qty": "1", "unit_price": "50"}],
    }).json()
    updated = client.put(f"/api/quotes/{draft['id']}", json={
        "contact_id": q_contact["id"],
        "lines": [{"description": "Borrador v2", "qty": "1", "unit_price": "75",
                   "tax_id": q_tax["id"]}],
    })
    assert updated.status_code == 200, updated.text
    assert updated.json()["subtotal"] == "75.00"
    assert updated.json()["lines"][0]["description"] == "Borrador v2"

    # Accepting or converting a draft is refused
    assert client.post(f"/api/quotes/{draft['id']}/accept").status_code == 422
    assert client.post(f"/api/quotes/{draft['id']}/convert").status_code == 422


@pytest.fixture(scope="module")
def converted_invoice(client, admin, issued_quote):
    accepted = client.post(f"/api/quotes/{issued_quote['id']}/accept")
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "accepted"

    converted = client.post(f"/api/quotes/{issued_quote['id']}/convert")
    assert converted.status_code == 200, converted.text
    return converted.json()


def test_accept_and_convert_creates_linked_draft_invoice(
    client, admin, issued_quote, converted_invoice
):
    assert converted_invoice["kind"] == "invoice"
    assert converted_invoice["status"] == "draft"
    assert converted_invoice["full_number"] is None
    assert converted_invoice["source_quote_id"] == issued_quote["id"]

    # Same totals, rebuilt through fresh tax snapshots
    assert converted_invoice["subtotal"] == issued_quote["subtotal"]
    assert converted_invoice["tax_total"] == issued_quote["tax_total"]
    assert converted_invoice["total"] == issued_quote["total"]
    assert len(converted_invoice["lines"]) == 2
    assert converted_invoice["payment_method"] == "Transferencia"
    assert converted_invoice["tags"] == ["proyecto"]

    # Quote is closed as invoiced
    quote = client.get(f"/api/quotes/{issued_quote['id']}").json()
    assert quote["status"] == "invoiced"

    # The draft invoice lives on the invoices side, not on the quotes side
    invoices = client.get("/api/invoices", params={"q": "Cliente Presupuestos"}).json()
    assert invoices["total"] == 1
    assert invoices["items"][0]["id"] == converted_invoice["id"]
    assert client.get(f"/api/quotes/{converted_invoice['id']}").status_code == 404


def test_double_convert_rejected(client, admin, issued_quote, converted_invoice):
    again = client.post(f"/api/quotes/{issued_quote['id']}/convert")
    assert again.status_code == 422
    assert "already" in again.json()["detail"]


async def test_service_id_copied_onto_converted_lines(
    client, admin, issued_quote, converted_invoice, q_service
):
    """The catalog link survives both quote persistence and conversion."""
    from sqlalchemy import select

    from app.db.models.invoicing import InvoiceLine
    from app.db.session import async_session

    async with async_session() as db:
        for parent_id in (issued_quote["id"], converted_invoice["id"]):
            lines = (await db.execute(
                select(InvoiceLine)
                .where(InvoiceLine.invoice_id == uuid.UUID(parent_id))
                .order_by(InvoiceLine.position)
            )).scalars().all()
            assert [line.service_id for line in lines] == [
                None, uuid.UUID(q_service["id"]),
            ]


def test_issuing_converted_invoice_posts_accounting_normally(
    client, admin, q_contact, converted_invoice
):
    # Dedicated invoice series so default-series numbering stays untouched
    series = client.post("/api/catalog/series", json={
        "doc_type": "invoice", "prefix": "QCV", "format": "%YYYY%-%NNNN%",
        "year_reset": True, "is_default": False,
    })
    assert series.status_code == 201, series.text
    lines = [
        {"description": line["description"], "qty": line["qty"],
         "unit_price": line["unit_price"], "discount_pct": line["discount_pct"],
         "tax_id": line["tax_id"]}
        for line in converted_invoice["lines"]
    ]
    updated = client.put(f"/api/invoices/{converted_invoice['id']}", json={
        "contact_id": q_contact["id"], "series_id": series.json()["id"], "lines": lines,
    })
    assert updated.status_code == 200, updated.text

    issued = client.post(
        f"/api/invoices/{converted_invoice['id']}/issue", params={"issue_date": "2032-06-01"}
    )
    assert issued.status_code == 200, issued.text
    data = issued.json()
    assert data["full_number"] == "QCV2032-0001"
    assert data["total"] == "1358.50"

    # The real invoice posts to the ledger — the only 2032 entry
    page = client.get("/api/accounting/journal", params={
        "date_from": "2032-01-01", "date_to": "2032-12-31",
    }).json()
    assert page["total"] == 1
    entry = page["items"][0]
    assert entry["source"] == "invoice"
    assert data["full_number"] in entry["description"]
    debit = sum(Decimal(line["debit"]) for line in entry["lines"])
    credit = sum(Decimal(line["credit"]) for line in entry["lines"])
    assert debit == credit == Decimal("1358.50")
