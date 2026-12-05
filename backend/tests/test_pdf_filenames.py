"""PDF responses carry a Content-Disposition filename: the document number
(inline, so the browser still shows it) instead of leaving a saved or shared
copy named after the URL's last segment, "pdf".

Uses a dedicated organization and fiscal year 2086 (untouched by other test
modules). The PDF engine is replaced with a stub, so the checks run with or
without WeasyPrint. The admin's original organization is restored on teardown.
"""

from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from app.modules.invoicing.router import pdf_inline_headers

ADMIN = {"email": "admin@example.com", "password": "test-password-123"}
ORG_NAME = "PDF Filenames 2086 SL"
ISSUE_DATE = "2086-01-15"


def test_header_names_the_document_number():
    header = pdf_inline_headers("F-2086-0001", "factura-borrador")["Content-Disposition"]
    assert header == (
        "inline; filename=\"F-2086-0001.pdf\"; filename*=UTF-8''F-2086-0001.pdf"
    )


def test_header_falls_back_for_drafts():
    header = pdf_inline_headers(None, "factura-borrador")["Content-Disposition"]
    assert 'filename="factura-borrador.pdf"' in header


def test_header_sanitizes_and_keeps_utf8_name():
    header = pdf_inline_headers('AÑO/2086\\7"\r\nX: y', "documento")["Content-Disposition"]
    # No path separators, quotes or line breaks; ASCII fallback drops the tilde.
    assert "\r" not in header and "\n" not in header
    assert 'filename="ANO-2086-7X: y.pdf"' in header
    assert f"filename*=UTF-8''{quote('AÑO-2086-7X: y.pdf')}" in header
    header.encode("latin-1")  # must be a valid HTTP header value


@pytest.fixture(scope="module")
def ctx(client, admin):
    login = client.post("/api/auth/login", json=ADMIN)
    assert login.status_code == 200, login.text
    original_org = next(o for o in client.get("/api/orgs").json() if o["is_active"])["id"]

    created = client.post("/api/orgs", json={"name": ORG_NAME})
    assert created.status_code == 201, created.text

    taxes = client.get("/api/catalog/taxes").json()
    series = client.get("/api/catalog/series").json()
    contact = client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Cliente PDF 2086 SL",
    })
    assert contact.status_code in (200, 201), contact.text

    yield {
        "tax": next(t["id"] for t in taxes if t["is_default"]),
        "series": next(
            s["id"] for s in series if s["doc_type"] == "invoice" and s["is_default"]
        ),
        "contact": contact.json()["id"],
    }

    restored = client.post(f"/api/orgs/{original_org}/switch")
    assert restored.status_code == 200, restored.text


@pytest.fixture
def stub_pdf_engine(monkeypatch):
    from app.modules.invoicing import pdf as pdf_module

    monkeypatch.setattr(
        pdf_module, "_render", lambda html_src, css_src, context: b"%PDF-1.4 filename-test"
    )


def _lines(ctx):
    return [{"description": "Servicio", "qty": "1", "unit_price": "100", "tax_id": ctx["tax"]}]


def _create_invoice(client, ctx):
    response = client.post("/api/invoices", json={
        "contact_id": ctx["contact"], "series_id": ctx["series"],
        "due_date": "2086-02-15", "lines": _lines(ctx),
    })
    assert response.status_code == 201, response.text
    return response.json()


def _disposition(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/pdf")
    return response.headers["content-disposition"]


def test_invoice_pdf_filename(client, ctx, stub_pdf_engine):
    draft = _create_invoice(client, ctx)
    header = _disposition(client.get(f"/api/invoices/{draft['id']}/pdf"))
    assert header.startswith("inline;")
    assert 'filename="factura-borrador.pdf"' in header

    issued = client.post(
        f"/api/invoices/{draft['id']}/issue", params={"issue_date": ISSUE_DATE}
    )
    assert issued.status_code == 200, issued.text
    number = issued.json()["full_number"]
    expected = pdf_inline_headers(number, "x")["Content-Disposition"]
    assert number.replace("/", "-") in expected

    assert _disposition(client.get(f"/api/invoices/{draft['id']}/pdf")) == expected

    # Public share link: rendered and stored on first access, served from the
    # stored copy afterwards. Both answers carry the same name.
    share = client.post(f"/api/invoices/{draft['id']}/share")
    assert share.status_code == 200, share.text
    from app.main import app

    anon = TestClient(app)
    url = f"/api/public/documents/{share.json()['token']}/pdf"
    assert _disposition(anon.get(url)) == expected
    assert _disposition(anon.get(url)) == expected


def test_quote_pdf_filename(client, ctx, stub_pdf_engine):
    quote_doc = client.post("/api/quotes", json={
        "contact_id": ctx["contact"], "due_date": "2086-03-15", "lines": _lines(ctx),
    })
    assert quote_doc.status_code == 201, quote_doc.text
    quote_id = quote_doc.json()["id"]
    header = _disposition(client.get(f"/api/quotes/{quote_id}/pdf"))
    assert 'filename="presupuesto-borrador.pdf"' in header

    issued = client.post(f"/api/quotes/{quote_id}/issue", params={"issue_date": ISSUE_DATE})
    assert issued.status_code == 200, issued.text
    expected = pdf_inline_headers(issued.json()["full_number"], "x")["Content-Disposition"]
    # Stored on first render, read back on the second.
    assert _disposition(client.get(f"/api/quotes/{quote_id}/pdf")) == expected
    assert _disposition(client.get(f"/api/quotes/{quote_id}/pdf")) == expected
