"""Yearly numbering: a document dated in an earlier year than the series'
current year must not rewind the series counter."""

import pytest


@pytest.fixture(scope="module")
def yr_series(client, admin):
    created = client.post("/api/catalog/series", json={
        "doc_type": "invoice", "prefix": "YRS-", "format": "%YYYY%-%NNNN%",
        "year_reset": True, "is_default": False,
    })
    assert created.status_code == 201, created.text
    return created.json()


def _issue(client, series, contact_id, issue_date):
    tax = next(t for t in client.get("/api/catalog/taxes").json() if t["is_default"])
    draft = client.post("/api/invoices", json={
        "kind": "invoice", "contact_id": contact_id, "series_id": series["id"],
        "lines": [{"description": "Servicio", "qty": "1", "unit_price": "100", "tax_id": tax["id"]}],
    })
    assert draft.status_code == 201, draft.text
    issued = client.post(f"/api/invoices/{draft.json()['id']}/issue", params={"issue_date": issue_date})
    assert issued.status_code == 200, issued.text
    return issued.json()["full_number"]


def test_backdated_issue_keeps_numbering_unique(client, admin, yr_series):
    contact = client.post("/api/contacts", json={"kind": "customer", "legal_name": "Cliente Años SL"})
    assert contact.status_code == 201, contact.text
    cid = contact.json()["id"]

    assert _issue(client, yr_series, cid, "2026-03-01") == "YRS-2026-0001"
    assert _issue(client, yr_series, cid, "2027-01-10") == "YRS-2027-0001"
    # Late December invoice issued after January's: continues 2026, no collision
    assert _issue(client, yr_series, cid, "2026-12-28") == "YRS-2026-0002"
    assert _issue(client, yr_series, cid, "2026-12-29") == "YRS-2026-0003"
    # The current year keeps counting from where it was, it is not reset again
    assert _issue(client, yr_series, cid, "2027-01-11") == "YRS-2027-0002"
