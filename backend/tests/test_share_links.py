"""Public share-link tests: an accountant mints a token for an issued
document, anyone with the link reads the JSON/PDF without authentication,
revoking kills the link and drafts are never shareable nor visible.

Uses a dedicated organization and fiscal year 2085 (untouched by other test
modules) so numbering, settings and journal side effects stay isolated in the
shared session-scoped database. The admin's original active organization is
restored on teardown.
"""

import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

ADMIN = {"email": "admin@example.com", "password": "test-password-123"}
ORG_NAME = "Share Links 2085 SL"
ISSUE_DATE = "2085-01-15"


@pytest.fixture(scope="module")
def anon(client):
    """A client with an empty cookie jar: every request is unauthenticated."""
    from app.main import app

    return TestClient(app)


@pytest.fixture(scope="module")
def ctx(client, admin):
    """Fresh organization with a contact and the seeded default tax/series."""
    login = client.post("/api/auth/login", json=ADMIN)
    assert login.status_code == 200, login.text
    original_org = next(o for o in client.get("/api/orgs").json() if o["is_active"])["id"]

    created = client.post("/api/orgs", json={"name": ORG_NAME})
    assert created.status_code == 201, created.text

    taxes = client.get("/api/catalog/taxes").json()
    series = client.get("/api/catalog/series").json()
    contact = client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Cliente Compartido 2085 SL",
    })
    assert contact.status_code in (200, 201), contact.text

    yield {
        "org": created.json()["id"],
        "tax": next(t["id"] for t in taxes if t["is_default"]),
        "series": next(
            s["id"] for s in series if s["doc_type"] == "invoice" and s["is_default"]
        ),
        "contact": contact.json()["id"],
    }

    restored = client.post(f"/api/orgs/{original_org}/switch")
    assert restored.status_code == 200, restored.text


def _create_invoice(client, ctx, description="Consultoría compartida"):
    response = client.post("/api/invoices", json={
        "contact_id": ctx["contact"],
        "series_id": ctx["series"],
        "due_date": "2085-02-15",
        "payment_method": "Transferencia",
        "notes": "Enlace público de prueba",
        "lines": [
            {"description": description, "qty": "1", "unit_price": "1000",
             "tax_id": ctx["tax"]},
            {"description": "Horas extra", "qty": "2", "unit_price": "150",
             "tax_id": ctx["tax"]},
        ],
    })
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture(scope="module")
def issued_invoice(client, ctx):
    draft = _create_invoice(client, ctx)
    issued = client.post(
        f"/api/invoices/{draft['id']}/issue", params={"issue_date": ISSUE_DATE}
    )
    assert issued.status_code == 200, issued.text
    data = issued.json()
    assert data["status"] == "issued"
    assert data["full_number"] is not None
    return data


@pytest.fixture(scope="module")
def share(client, issued_invoice):
    response = client.post(f"/api/invoices/{issued_invoice['id']}/share")
    assert response.status_code == 200, response.text
    return response.json()


# ---- Minting ----


def test_share_requires_auth(anon, issued_invoice):
    assert anon.post(f"/api/invoices/{issued_invoice['id']}/share").status_code == 401


def test_share_returns_token_and_public_url(share):
    from app.core.config import get_infra

    assert share["token"]
    assert share["url"] == f"{get_infra().public_url}/share/{share['token']}"


def test_token_stable_across_repeat_shares(client, issued_invoice, share):
    for _ in range(2):
        again = client.post(f"/api/invoices/{issued_invoice['id']}/share")
        assert again.status_code == 200, again.text
        assert again.json() == share


def test_draft_cannot_be_shared(client, ctx):
    draft = _create_invoice(client, ctx, description="Borrador no compartible")
    refused = client.post(f"/api/invoices/{draft['id']}/share")
    assert refused.status_code == 422, refused.text


# ---- Public JSON ----


def test_public_json_without_cookies(anon, issued_invoice, share):
    assert not anon.cookies  # truly anonymous
    response = anon.get(f"/api/public/documents/{share['token']}")
    assert response.status_code == 200, response.text
    doc = response.json()

    assert doc["kind"] == "invoice"
    assert doc["full_number"] == issued_invoice["full_number"]
    assert doc["issue_date"] == ISSUE_DATE
    assert doc["due_date"] == "2085-02-15"
    assert doc["status"] == "issued"
    assert doc["currency"] == "EUR"
    assert doc["subtotal"] == "1300.00"
    assert doc["tax_total"] == "58.50"        # seeded default IGI 4.5%
    assert doc["total"] == "1358.50"
    # Fresh org without saved settings → registry defaults for the company
    assert doc["company"] == {"legal_name": "Mi Empresa", "tax_id": "", "address": ""}
    assert doc["contact_name"] == "Cliente Compartido 2085 SL"
    assert doc["payment_method"] == "Transferencia"
    assert doc["notes"] == "Enlace público de prueba"

    assert [line["description"] for line in doc["lines"]] == [
        "Consultoría compartida", "Horas extra",
    ]
    first, second = doc["lines"]
    assert Decimal(first["unit_price"]) == Decimal("1000")
    assert Decimal(second["qty"]) == Decimal("2")
    assert Decimal(second["tax_rate_snapshot"]) == Decimal("4.5")
    assert Decimal(first["line_total"]) + Decimal(second["line_total"]) == Decimal("1358.50")


def test_unknown_token_404(anon):
    assert anon.get("/api/public/documents/no-such-token-2085").status_code == 404
    assert anon.get("/api/public/documents/no-such-token-2085/pdf").status_code == 404


async def test_draft_with_token_stays_hidden(client, anon, ctx):
    """Defense in depth: even a draft carrying a token (never mintable through
    the API) stays invisible on the public endpoints."""
    from app.db.models.invoicing import Invoice
    from app.db.session import async_session
    from app.db.tenancy import untenanted

    draft = _create_invoice(client, ctx, description="Borrador con token manual")
    async with async_session() as db:
        with untenanted():
            invoice = await db.get(Invoice, uuid.UUID(draft["id"]))
            invoice.share_token = "manually-planted-draft-token-2085"
            await db.commit()

    assert anon.get(
        "/api/public/documents/manually-planted-draft-token-2085"
    ).status_code == 404
    assert anon.get(
        "/api/public/documents/manually-planted-draft-token-2085/pdf"
    ).status_code == 404


# ---- Public PDF ----


def test_public_pdf_smoke(anon, share):
    """WeasyPrint needs pango/cairo: in Docker the endpoint returns the PDF,
    on a bare laptop it degrades to the usual 422."""
    response = anon.get(f"/api/public/documents/{share['token']}/pdf")
    assert response.status_code in (200, 422), response.text
    if response.status_code == 200:
        assert response.headers["content-type"].startswith("application/pdf")
        assert response.content.startswith(b"%PDF")
    else:
        assert "PDF engine unavailable" in response.json()["detail"]


# ---- Revocation ----


def test_revoke_kills_link_and_reshare_mints_new_token(client, anon, issued_invoice, share):
    revoked = client.delete(f"/api/invoices/{issued_invoice['id']}/share")
    assert revoked.status_code == 200, revoked.text
    assert revoked.json() == {"ok": True}

    assert anon.get(f"/api/public/documents/{share['token']}").status_code == 404
    assert anon.get(f"/api/public/documents/{share['token']}/pdf").status_code == 404

    # Revoking again is idempotent
    assert client.delete(f"/api/invoices/{issued_invoice['id']}/share").status_code == 200

    # A new share mints a fresh token; the old link stays dead
    reshared = client.post(f"/api/invoices/{issued_invoice['id']}/share").json()
    assert reshared["token"] != share["token"]
    assert anon.get(f"/api/public/documents/{share['token']}").status_code == 404
    assert anon.get(f"/api/public/documents/{reshared['token']}").status_code == 200


# ---- Quotes ----


def test_quote_shareable(client, anon, ctx):
    quote = client.post("/api/quotes", json={
        "contact_id": ctx["contact"],
        "due_date": "2085-03-01",
        "lines": [{"description": "Propuesta 2085", "qty": "1", "unit_price": "500",
                   "tax_id": ctx["tax"]}],
    })
    assert quote.status_code == 201, quote.text
    issued = client.post(
        f"/api/quotes/{quote.json()['id']}/issue", params={"issue_date": "2085-02-01"}
    )
    assert issued.status_code == 200, issued.text

    shared = client.post(f"/api/invoices/{quote.json()['id']}/share")
    assert shared.status_code == 200, shared.text

    doc = anon.get(f"/api/public/documents/{shared.json()['token']}")
    assert doc.status_code == 200, doc.text
    data = doc.json()
    assert data["kind"] == "quote"
    assert data["full_number"] == issued.json()["full_number"]
    assert data["subtotal"] == "500.00"
    assert data["contact_name"] == "Cliente Compartido 2085 SL"
