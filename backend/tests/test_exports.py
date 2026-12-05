"""Sales/purchases export tests: XLSX layout (Holded-style title rows, bold
headers, money formats, totals), CSV contract (BOM, ';' delimiter, no title
or totals rows), PDF smoke (tolerant of missing WeasyPrint system libs) and
list-filter parity.

Uses fiscal years 2037/2038, a dedicated XPT series and dedicated contact
names so assertions stay isolated from documents created by other test
modules sharing the session-scoped database. The default purchase series is
parked at 70001 while expenses are created (test_filters asserts absolute
PUR numbers; analytics uses 80001 and import_endpoints 90001).
"""

import csv
import io

import pytest
from openpyxl import load_workbook

RANGE_2037 = {"date_from": "2037-01-01", "date_to": "2037-12-31"}

SALES_HEADERS = [
    "Fecha", "Num", "Fecha operación", "Vencimiento", "Cliente", "Descripción",
    "Tags", "Cuenta", "F.Pago", "Subtotal", "IGI", "Total", "Cobrado",
]
PURCHASE_HEADERS = [
    "Fecha emisión", "Num", "Num interno", "Vencimiento", "Proveedor", "Descripción",
    "Tags", "Cuenta", "F.Pago", "Subtotal", "IGI", "Total", "Estado",
]


def _parse_csv(response) -> list[list[str]]:
    assert response.content[:3] == b"\xef\xbb\xbf"  # UTF-8 BOM for Excel
    text = response.content.decode("utf-8-sig")
    assert ";" in text.splitlines()[0]
    return list(csv.reader(io.StringIO(text), delimiter=";"))


def _sheet(response):
    return load_workbook(io.BytesIO(response.content)).active


# ------------------------------------------------------------------ fixtures


@pytest.fixture(scope="module")
def company_name(client, admin):
    response = client.get("/api/settings/values/company")
    assert response.status_code == 200, response.text
    return response.json()["value"]["legal_name"]


@pytest.fixture(scope="module")
def xpt_series(client, admin):
    created = client.post("/api/catalog/series", json={
        "doc_type": "invoice", "prefix": "XPT", "format": "XPT-%YYYY%-%NNNN%",
        "year_reset": True, "is_default": False,
    })
    assert created.status_code == 201, created.text
    return created.json()


@pytest.fixture(scope="module")
def xpt_contact(client, admin):
    created = client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Cliente Exportaciones SL",
    })
    assert created.status_code == 201, created.text
    return created.json()


@pytest.fixture(scope="module")
def xpt_invoices(client, admin, xpt_series, xpt_contact):
    """Sales documents:
    A: issued 2037-02-10, 100 + 4.50 IGI, tag export-consulting, unpaid
    B: imported (Holded migration) 2037-06-15, 200 + 9.00, fully paid
    C: issued 2038-01-15 (out of the 2037 range), 300 + 13.50
    plus a quote draft that must never appear in sales exports.
    """
    taxes = client.get("/api/catalog/taxes").json()
    tax = next(t for t in taxes if t["is_default"])

    def issue(unit_price, issue_date, **extra):
        draft = client.post("/api/invoices", json={
            "contact_id": xpt_contact["id"], "series_id": xpt_series["id"],
            "lines": [{"description": "Servicio export uno", "qty": "1",
                       "unit_price": unit_price, "tax_id": tax["id"]}],
            **extra,
        })
        assert draft.status_code == 201, draft.text
        issued = client.post(
            f"/api/invoices/{draft.json()['id']}/issue", params={"issue_date": issue_date}
        )
        assert issued.status_code == 200, issued.text
        return issued.json()

    a = issue("100", "2037-02-10", tags=["export-consulting"],
              payment_method="transferencia", due_date="2037-03-10")
    imported = client.post("/api/invoices/import", json={
        "full_number": "XPT-IMP-0001", "contact_id": xpt_contact["id"],
        "issue_date": "2037-06-15", "description": "Migración histórica",
        "subtotal": "200.00", "tax_total": "9.00", "total": "209.00",
        "paid_amount": "209.00",
    })
    assert imported.status_code == 201, imported.text
    b = imported.json()
    c = issue("300", "2038-01-15")

    quote = client.post("/api/invoices", json={
        "kind": "quote", "contact_id": xpt_contact["id"],
        "lines": [{"description": "Presupuesto export", "qty": "1",
                   "unit_price": "999", "tax_id": tax["id"]}],
    })
    assert quote.status_code == 201, quote.text
    return a, b, c


@pytest.fixture(scope="module")
def xpt_expenses(client, admin):
    """Purchases (default purchase series parked at 70001, then restored):
    E1: 2037-03-05, 50 + 2.25, categorized, tagged, pending
    E2: 2037-09-10, 30 + 1.35, patched to paid
    E3: 2038-02-02 (out of the 2037 range), 10 + 0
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
        json={**original, "next_number": 70001},
    )
    assert parked.status_code == 200, parked.text

    first = client.post("/api/expenses", json={
        "new_supplier_name": "Proveedor Exportaciones Uno SL",
        "supplier_invoice_number": "XPT-SUP-1", "issue_date": "2037-03-05",
        "due_date": "2037-04-05",
        "subtotal": "50.00", "tax_total": "2.25", "total": "52.25",
        "category_id": gestoria["id"], "tags": ["export-tag"],
        "payment_method": "card", "notes": "gasto uno",
    })
    assert first.status_code == 201, first.text
    second = client.post("/api/expenses", json={
        "new_supplier_name": "Proveedor Exportaciones Dos SL",
        "supplier_invoice_number": "XPT-SUP-2", "issue_date": "2037-09-10",
        "subtotal": "30.00", "tax_total": "1.35", "total": "31.35",
    })
    assert second.status_code == 201, second.text
    paid = client.patch(f"/api/expenses/{second.json()['id']}", json={"status": "paid"})
    assert paid.status_code == 200, paid.text
    third = client.post("/api/expenses", json={
        "new_supplier_name": "Proveedor Exportaciones Tres SL",
        "supplier_invoice_number": "XPT-SUP-3", "issue_date": "2038-02-02",
        "subtotal": "10.00", "tax_total": "0", "total": "10.00",
    })
    assert third.status_code == 201, third.text

    restored = client.put(f"/api/catalog/series/{purchase_series['id']}", json=original)
    assert restored.status_code == 200, restored.text
    return first.json(), paid.json(), third.json(), gestoria


# --------------------------------------------------------------- sales XLSX


def test_invoices_xlsx_layout_and_totals(client, admin, company_name, xpt_invoices):
    a, b, _c = xpt_invoices
    response = client.get("/api/exports/invoices.xlsx", params={
        "q": "Cliente Exportaciones", **RANGE_2037,
    })
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert "attachment" in response.headers["content-disposition"]
    assert "Ingresos 2037-01-01 a 2037-12-31.xlsx" in response.headers["content-disposition"]

    sheet = _sheet(response)
    # Title block: company / report title / range / blank
    assert sheet.cell(1, 1).value == company_name
    assert sheet.cell(1, 1).font.bold
    assert sheet.cell(2, 1).value == "Ingresos"
    assert sheet.cell(3, 1).value == "2037-01-01 a 2037-12-31"
    assert sheet.cell(4, 1).value is None
    # Bold headers on row 5
    headers = [sheet.cell(5, col).value for col in range(1, len(SALES_HEADERS) + 1)]
    assert headers == SALES_HEADERS
    assert all(sheet.cell(5, col).font.bold for col in range(1, len(SALES_HEADERS) + 1))

    # Two in-range documents (2038 invoice excluded), chronological order
    assert sheet.max_row == 8  # 4 title rows + headers + 2 data + totals
    row_a = [sheet.cell(6, col).value for col in range(1, len(SALES_HEADERS) + 1)]
    assert row_a[0] == "2037-02-10"
    assert row_a[1] == a["full_number"]
    assert row_a[2] == "2037-02-10"          # Fecha operación mirrors issue date
    assert row_a[3] == "2037-03-10"
    assert row_a[4] == "Cliente Exportaciones SL"
    assert row_a[5] == "Servicio export uno"
    assert row_a[6] == "export-consulting"
    assert row_a[7] in (None, "")            # Cuenta intentionally blank for sales
    assert row_a[8] == "transferencia"
    assert float(row_a[9]) == pytest.approx(100.0)
    assert float(row_a[10]) == pytest.approx(4.5)
    assert float(row_a[11]) == pytest.approx(104.5)
    assert float(row_a[12]) == pytest.approx(0.0)   # nothing collected yet

    row_b = [sheet.cell(7, col).value for col in range(1, len(SALES_HEADERS) + 1)]
    assert row_b[1] == b["full_number"] == "XPT-IMP-0001"
    assert row_b[5] == "Migración histórica"
    assert float(row_b[12]) == pytest.approx(209.0)  # paid → Cobrado = total

    # Totals row: computed sums over the money columns, bold, currency format
    totals = [sheet.cell(8, col).value for col in range(1, len(SALES_HEADERS) + 1)]
    assert totals[0] == "Total"
    assert sheet.cell(8, 1).font.bold
    assert float(totals[9]) == pytest.approx(300.0)
    assert float(totals[10]) == pytest.approx(13.5)
    assert float(totals[11]) == pytest.approx(313.5)
    assert float(totals[12]) == pytest.approx(209.0)
    assert sheet.cell(6, 10).number_format == "#,##0.00"
    assert sheet.cell(8, 12).number_format == "#,##0.00"
    # Column widths were sized to content
    assert (sheet.column_dimensions["A"].width or 0) >= len("2037-02-10")


# ---------------------------------------------------------------- sales CSV


def test_invoices_csv_bom_delimiter_and_rows(client, admin, xpt_invoices):
    a, _b, _c = xpt_invoices
    response = client.get("/api/exports/invoices.csv", params={
        "q": "Cliente Exportaciones", **RANGE_2037,
    })
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert "Ingresos 2037-01-01 a 2037-12-31.csv" in response.headers["content-disposition"]

    rows = _parse_csv(response)
    assert rows[0] == SALES_HEADERS
    assert len(rows) == 3                    # headers + 2 documents, no totals row
    assert rows[-1][0] != "Total"
    assert rows[1][1] == a["full_number"]
    assert rows[1][9:13] == ["100.00", "4.50", "104.50", "0.00"]
    assert rows[2][9:13] == ["200.00", "9.00", "209.00", "209.00"]


# ---------------------------------------------------------------- sales PDF


def test_invoices_pdf_smoke(client, admin, xpt_invoices):
    """WeasyPrint needs pango/cairo: in Docker the endpoint returns the PDF,
    locally it degrades to a clear 422 (no actual rendering is asserted)."""
    response = client.get("/api/exports/invoices.pdf", params={
        "q": "Cliente Exportaciones", **RANGE_2037,
    })
    assert response.status_code in (200, 422), response.text
    if response.status_code == 200:
        assert response.headers["content-type"].startswith("application/pdf")
        assert response.content.startswith(b"%PDF")
    else:
        assert "PDF engine unavailable" in response.json()["detail"]


# ------------------------------------------------------------ purchases XLSX


def test_expenses_xlsx_layout_and_totals(client, admin, company_name, xpt_expenses):
    e1, e2, _e3, gestoria = xpt_expenses
    response = client.get("/api/exports/expenses.xlsx", params={
        "q": "Proveedor Exportaciones", **RANGE_2037,
    })
    assert response.status_code == 200, response.text
    assert "Gastos 2037-01-01 a 2037-12-31.xlsx" in response.headers["content-disposition"]

    sheet = _sheet(response)
    assert sheet.cell(1, 1).value == company_name
    assert sheet.cell(2, 1).value == "Gastos"
    assert sheet.cell(3, 1).value == "2037-01-01 a 2037-12-31"
    headers = [sheet.cell(5, col).value for col in range(1, len(PURCHASE_HEADERS) + 1)]
    assert headers == PURCHASE_HEADERS

    assert sheet.max_row == 8                # 2 in-range expenses + totals
    row_1 = [sheet.cell(6, col).value for col in range(1, len(PURCHASE_HEADERS) + 1)]
    assert row_1[0] == "2037-03-05"
    assert row_1[1] == "XPT-SUP-1"
    assert row_1[2] == e1["internal_number"]
    assert row_1[3] == "2037-04-05"
    assert row_1[4] == "Proveedor Exportaciones Uno SL"
    assert row_1[5] == "gasto uno"
    assert row_1[6] == "export-tag"
    assert row_1[7] == gestoria["name"]      # Cuenta = category name
    assert row_1[8] == "card"
    assert float(row_1[9]) == pytest.approx(50.0)
    assert float(row_1[10]) == pytest.approx(2.25)
    assert float(row_1[11]) == pytest.approx(52.25)
    assert row_1[12] == "Pendiente"

    row_2 = [sheet.cell(7, col).value for col in range(1, len(PURCHASE_HEADERS) + 1)]
    assert row_2[1] == "XPT-SUP-2"
    assert row_2[2] == e2["internal_number"]
    assert row_2[12] == "Pagado"

    totals = [sheet.cell(8, col).value for col in range(1, len(PURCHASE_HEADERS) + 1)]
    assert totals[0] == "Total"
    assert float(totals[9]) == pytest.approx(80.0)
    assert float(totals[10]) == pytest.approx(3.6)
    assert float(totals[11]) == pytest.approx(83.6)
    assert totals[12] in (None, "")          # Estado column has no total
    assert sheet.cell(7, 12).number_format == "#,##0.00"


# ---------------------------------------------------------- purchases CSV/PDF


def test_expenses_csv_bom_delimiter_and_rows(client, admin, xpt_expenses):
    response = client.get("/api/exports/expenses.csv", params={
        "q": "Proveedor Exportaciones", **RANGE_2037,
    })
    assert response.status_code == 200, response.text

    rows = _parse_csv(response)
    assert rows[0] == PURCHASE_HEADERS
    assert len(rows) == 3                    # headers + 2 documents, no totals row
    assert rows[1][9:13] == ["50.00", "2.25", "52.25", "Pendiente"]
    assert rows[2][9:13] == ["30.00", "1.35", "31.35", "Pagado"]


def test_expenses_pdf_smoke(client, admin, xpt_expenses):
    response = client.get("/api/exports/expenses.pdf", params={
        "q": "Proveedor Exportaciones", **RANGE_2037,
    })
    assert response.status_code in (200, 422), response.text
    if response.status_code == 200:
        assert response.content.startswith(b"%PDF")
    else:
        assert "PDF engine unavailable" in response.json()["detail"]


# ------------------------------------------------------------- filter parity


def test_export_filters_match_list_semantics(client, admin, xpt_invoices, xpt_expenses):
    a, b, c, = xpt_invoices
    e1, _e2, _e3, _gestoria = xpt_expenses

    # No date range: filename falls back to "todo" and the 2038 invoice shows
    # up; the quote draft is still excluded (sales exports skip quotes).
    everything = client.get("/api/exports/invoices.csv", params={
        "q": "Cliente Exportaciones",
    })
    assert 'Ingresos todo.csv"' in everything.headers["content-disposition"]
    rows = _parse_csv(everything)
    assert len(rows) == 4                    # headers + A + B + C
    assert {row[1] for row in rows[1:]} == {
        a["full_number"], b["full_number"], c["full_number"],
    }

    # kind=quote surfaces quotes explicitly, mirroring the list endpoint
    quotes = _parse_csv(client.get("/api/exports/invoices.csv", params={
        "q": "Cliente Exportaciones", "kind": "quote",
    }))
    assert len(quotes) == 2
    assert quotes[1][5] == "Presupuesto export"

    # Tag filter (Python-side over the JSON list, like the list endpoints)
    tagged = _parse_csv(client.get("/api/exports/invoices.csv", params={
        "q": "Cliente Exportaciones", "tag": "export-consulting",
    }))
    assert len(tagged) == 2
    assert tagged[1][1] == a["full_number"]

    # Status filter
    paid_only = _parse_csv(client.get("/api/exports/invoices.csv", params={
        "q": "Cliente Exportaciones", "status": "paid",
    }))
    assert len(paid_only) == 2
    assert paid_only[1][1] == b["full_number"]

    # Expenses: date range excludes the 2038 document, dropping it shows all 3
    ranged = _parse_csv(client.get("/api/exports/expenses.csv", params={
        "q": "Proveedor Exportaciones", **RANGE_2037,
    }))
    unranged = _parse_csv(client.get("/api/exports/expenses.csv", params={
        "q": "Proveedor Exportaciones",
    }))
    assert len(ranged) == 3
    assert len(unranged) == 4
    assert "XPT-SUP-3" in {row[1] for row in unranged[1:]}

    # contact_id filter on expenses
    by_contact = _parse_csv(client.get("/api/exports/expenses.csv", params={
        "contact_id": e1["contact_id"],
    }))
    assert len(by_contact) == 2
    assert by_contact[1][1] == "XPT-SUP-1"
