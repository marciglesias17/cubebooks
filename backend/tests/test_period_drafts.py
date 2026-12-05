"""Documents without an issue date (drafts, expenses not yet dated) belong to
the period in which they were created: the list, its footer sums and the
export must all include them under a period filter, and leave them out of
other periods."""

import csv
import io
from datetime import UTC, datetime, timedelta

import pytest

TODAY = datetime.now(UTC).date()
THIS_PERIOD = {"date_from": f"{TODAY.year}-01-01", "date_to": f"{TODAY.year}-12-31"}
YEAR = TODAY.year - 5
OTHER_PERIOD = {"date_from": f"{YEAR}-01-01", "date_to": f"{YEAR}-12-31"}
AROUND_TODAY = {
    "date_from": (TODAY - timedelta(days=1)).isoformat(),
    "date_to": (TODAY + timedelta(days=1)).isoformat(),
}


@pytest.fixture(scope="module")
def pd_contact(client, admin):
    return client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Cliente Borradores Periodo SL",
    }).json()


@pytest.fixture(scope="module")
def pd_series(client, admin):
    created = client.post("/api/catalog/series", json={
        "doc_type": "invoice", "prefix": "PDP", "format": "%YYYY%-%NNNN%",
        "year_reset": True, "is_default": False,
    })
    assert created.status_code == 201, created.text
    return created.json()


def _line(unit_price):
    return [{"description": "Servicio", "qty": "1", "unit_price": unit_price}]


def test_draft_invoice_shows_in_the_period_it_was_created(client, admin, pd_contact):
    draft = client.post("/api/invoices", json={
        "contact_id": pd_contact["id"], "lines": _line("100"),
    })
    assert draft.status_code == 201, draft.text
    assert draft.json()["issue_date"] is None

    params = {"q": "Cliente Borradores Periodo"}
    inside = client.get("/api/invoices", params={**params, **THIS_PERIOD}).json()
    assert [i["id"] for i in inside["items"]] == [draft.json()["id"]]
    assert inside["total"] == 1
    assert inside["sum_total"] == draft.json()["total"]

    outside = client.get("/api/invoices", params={**params, **OTHER_PERIOD}).json()
    assert outside["items"] == []
    assert outside["total"] == 0

    # Half-open ranges behave the same
    assert client.get("/api/invoices", params={
        **params, "date_from": TODAY.isoformat()}).json()["total"] == 1
    assert client.get("/api/invoices", params={
        **params, "date_to": (TODAY - timedelta(days=2)).isoformat()}).json()["total"] == 0


def test_issued_invoice_uses_its_issue_date_not_creation_day(
    client, admin, pd_contact, pd_series
):
    draft = client.post("/api/invoices", json={
        "contact_id": pd_contact["id"], "lines": _line("50"),
        "series_id": pd_series["id"],
        "tags": ["periodo-emitida"],
    }).json()
    issued = client.post(f"/api/invoices/{draft['id']}/issue",
                         params={"issue_date": f"{YEAR}-06-15"})
    assert issued.status_code == 200, issued.text

    params = {"tag": "periodo-emitida"}
    assert client.get("/api/invoices", params={**params, **OTHER_PERIOD}).json()["total"] == 1
    assert client.get("/api/invoices", params={**params, **AROUND_TODAY}).json()["total"] == 0


def test_invoice_export_includes_the_draft_in_its_period(client, admin, pd_contact):
    response = client.get("/api/exports/invoices.csv", params={
        "q": "Cliente Borradores Periodo", **THIS_PERIOD,
    })
    assert response.status_code == 200, response.text
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig")), delimiter=";"))
    assert any(row[1] == "" for row in rows[1:])  # the draft: no number yet
    empty = client.get("/api/exports/invoices.csv", params={
        "q": "Cliente Borradores Periodo", **OTHER_PERIOD,
    })
    erows = list(csv.reader(io.StringIO(empty.content.decode("utf-8-sig")), delimiter=";"))
    assert all(row[1] != "" for row in erows[1:])  # only numbered, issued ones


def test_draft_quote_shows_in_the_period_it_was_created(client, admin, pd_contact):
    draft = client.post("/api/quotes", json={
        "contact_id": pd_contact["id"], "lines": _line("70"),
    })
    assert draft.status_code == 201, draft.text
    params = {"q": "Cliente Borradores Periodo"}
    inside = client.get("/api/quotes", params={**params, **THIS_PERIOD}).json()
    assert draft.json()["id"] in [q["id"] for q in inside["items"]]
    assert inside["sum_total"] != "0.00"
    outside = client.get("/api/quotes", params={**params, **OTHER_PERIOD}).json()
    assert outside["items"] == []


def test_undated_expense_shows_in_the_period_it_was_created(client, admin):
    created = client.post("/api/expenses", json={
        "new_supplier_name": "Proveedor Sin Fecha Periodo SL",
        "supplier_invoice_number": "PD-1",
        "subtotal": "40.00", "tax_total": "1.80", "total": "41.80",
    })
    assert created.status_code == 201, created.text
    assert created.json()["issue_date"] is None

    params = {"q": "Proveedor Sin Fecha Periodo"}
    inside = client.get("/api/expenses", params={**params, **THIS_PERIOD}).json()
    assert [e["id"] for e in inside["items"]] == [created.json()["id"]]
    assert inside["sum_total"] == "41.80"
    outside = client.get("/api/expenses", params={**params, **OTHER_PERIOD}).json()
    assert outside["items"] == []

    export = client.get("/api/exports/expenses.csv", params={**params, **THIS_PERIOD})
    assert export.status_code == 200, export.text
    rows = list(csv.reader(io.StringIO(export.content.decode("utf-8-sig")), delimiter=";"))
    assert len(rows) == 2
