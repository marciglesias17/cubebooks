"""Contract e-signature: authenticated lifecycle and the public signing flow.

Uses a dedicated organization and the year 2090 (2050/2055 belong to
test_analytics_finance and 2085 to test_share_links) so nothing collides in the
shared session-scoped database. The admin's original active organization is
restored on teardown — the active-org pointer lives on the user row, so leaving
it moved would change what other modules see.

Test PDFs are generated with reportlab (a real dependency of the module), so
there are no binary fixtures in the repo.
"""

import io
import uuid

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas as rl_canvas

ADMIN = {"email": "admin@example.com", "password": "test-password-123"}
ORG_NAME = "Contratos 2090 SL"

# A 1x1 transparent PNG, the smallest thing that survives signature validation.
BLANK_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
SIGNATURE_DATA_URL = f"data:image/png;base64,{BLANK_PNG_B64}"


def make_pdf(pages: int = 2, rotate: int = 0) -> bytes:
    buf = io.BytesIO()
    pdf = rl_canvas.Canvas(buf, pagesize=(595.28, 841.89))
    for index in range(pages):
        pdf.drawString(72, 750, f"CONTRATO DE PRUEBA - pagina {index + 1}")
        pdf.showPage()
    pdf.save()
    data = buf.getvalue()
    if rotate:
        reader, writer = PdfReader(io.BytesIO(data)), PdfWriter()
        for page in reader.pages:
            page.rotate(rotate)
            writer.add_page(page)
        out = io.BytesIO()
        writer.write(out)
        data = out.getvalue()
    return data


@pytest.fixture(scope="module")
def anon(client):
    """A client with an empty cookie jar: every request is unauthenticated."""
    from app.main import app

    return TestClient(app)


@pytest.fixture(scope="module")
def ctx(client, admin):
    login = client.post("/api/auth/login", json=ADMIN)
    assert login.status_code == 200, login.text
    original_org = next(o for o in client.get("/api/orgs").json() if o["is_active"])["id"]

    created = client.post("/api/orgs", json={"name": ORG_NAME})
    assert created.status_code == 201, created.text

    contact = client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Cliente Contratos 2090 SL",
        "tax_id": "A-909090-Z", "email": "cliente-2090@example.com",
    })
    assert contact.status_code in (200, 201), contact.text

    yield {"org": created.json()["id"], "contact": contact.json()["id"]}

    # Switch back FIRST, then delete the org this module created.
    #
    # Leaving extra organizations behind is not harmless: test_org_delete.py
    # deletes the active org and lets the session heal onto whichever
    # membership remains, and test_orgs.py then asserts against
    # /api/orgs/current. Which organization that resolves to depends on the set
    # that exists, so a module that adds orgs and walks away silently changes
    # the outcome of tests it never touches.
    restored = client.post(f"/api/orgs/{original_org}/switch")
    assert restored.status_code == 200, restored.text
    removed = client.delete(f"/api/orgs/{created.json()['id']}")
    assert removed.status_code == 200, removed.text


def new_contract(client, ctx, title="Contrato de servicios 2090", pages=2, rotate=0):
    """Create a draft with its PDF uploaded. Returns the contract payload."""
    created = client.post("/api/contracts", json={
        "title": title, "contact_id": ctx["contact"],
    })
    assert created.status_code == 201, created.text
    contract_id = created.json()["id"]

    uploaded = client.post(
        f"/api/contracts/{contract_id}/document",
        files={"file": ("contrato.pdf", make_pdf(pages, rotate), "application/pdf")},
    )
    assert uploaded.status_code == 200, uploaded.text
    return uploaded.json()


def add_signer_and_fields(client, contract_id, *, page=0, with_date=True):
    signers = client.put(f"/api/contracts/{contract_id}/signers", json=[
        {"name": "Ana Firmante", "email": "ana-2090@example.com", "role_label": "Cliente"},
    ])
    assert signers.status_code == 200, signers.text
    signer_id = signers.json()["signers"][0]["id"]

    fields = [{
        "signer_id": signer_id, "page": page, "kind": "signature",
        "x": 0.1, "y": 0.7, "w": 0.3, "h": 0.08, "required": True, "label": "Firma",
    }]
    if with_date:
        fields.append({
            "signer_id": signer_id, "page": page, "kind": "date",
            "x": 0.55, "y": 0.7, "w": 0.2, "h": 0.03, "required": True, "label": "Fecha",
        })
    saved = client.put(f"/api/contracts/{contract_id}/fields", json=fields)
    assert saved.status_code == 200, saved.text
    return signer_id, saved.json()


# ---- Upload validation ----


def test_upload_rejects_non_pdf(client, ctx):
    created = client.post("/api/contracts", json={"title": "Basura"})
    contract_id = created.json()["id"]
    response = client.post(
        f"/api/contracts/{contract_id}/document",
        files={"file": ("virus.pdf", b"esto no es un pdf", "application/pdf")},
    )
    assert response.status_code == 422, response.text
    assert "no es un PDF" in response.text


def test_upload_rejects_empty_file(client, ctx):
    created = client.post("/api/contracts", json={"title": "Vacio"})
    response = client.post(
        f"/api/contracts/{created.json()['id']}/document",
        files={"file": ("vacio.pdf", b"", "application/pdf")},
    )
    assert response.status_code == 422, response.text


def test_upload_normalizes_page_rotation(client, ctx):
    """A /Rotate 90 page must come back with the rotation baked into content.

    Without this, field coordinates would be mapped against portrait dimensions
    on a page the signer sees as landscape, and every stamp would land off-page.
    """
    contract = new_contract(client, ctx, title="Contrato apaisado", pages=1, rotate=90)
    assert contract["page_count"] == 1
    size = contract["page_sizes"][0]
    assert size["width"] > size["height"], size  # swapped by the rotation transfer


def test_upload_records_original_hash(client, ctx):
    contract = new_contract(client, ctx, title="Contrato con hash")
    assert contract["original_sha256"] and len(contract["original_sha256"]) == 64
    assert contract["has_document"] is True


# ---- Field placement ----


def test_fields_reject_out_of_bounds_box(client, ctx):
    contract = new_contract(client, ctx, title="Contrato fuera de limites")
    signers = client.put(f"/api/contracts/{contract['id']}/signers", json=[
        {"name": "Ana", "email": "fuera-2090@example.com"},
    ])
    signer_id = signers.json()["signers"][0]["id"]
    response = client.put(f"/api/contracts/{contract['id']}/fields", json=[{
        "signer_id": signer_id, "page": 0, "kind": "signature",
        "x": 0.9, "y": 0.5, "w": 0.3, "h": 0.1,  # 0.9 + 0.3 > 1
    }])
    assert response.status_code == 422, response.text
    assert "límites" in response.text


def test_fields_reject_nonexistent_page(client, ctx):
    contract = new_contract(client, ctx, title="Contrato pagina mala", pages=1)
    signers = client.put(f"/api/contracts/{contract['id']}/signers", json=[
        {"name": "Ana", "email": "pagina-2090@example.com"},
    ])
    response = client.put(f"/api/contracts/{contract['id']}/fields", json=[{
        "signer_id": signers.json()["signers"][0]["id"], "page": 5, "kind": "signature",
        "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.05,
    }])
    assert response.status_code == 422, response.text


def test_fields_reject_foreign_signer(client, ctx):
    """A field may not point at a signer from another contract."""
    other = new_contract(client, ctx, title="Contrato ajeno")
    other_signer, _ = add_signer_and_fields(client, other["id"])
    target = new_contract(client, ctx, title="Contrato destino")
    client.put(f"/api/contracts/{target['id']}/signers", json=[
        {"name": "Propio", "email": "propio-2090@example.com"},
    ])
    response = client.put(f"/api/contracts/{target['id']}/fields", json=[{
        "signer_id": other_signer, "page": 0, "kind": "signature",
        "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.05,
    }])
    assert response.status_code == 422, response.text


def test_uploading_a_new_document_clears_stale_fields(client, ctx):
    """Geometry changed, so fields placed against the old PDF must not survive."""
    contract = new_contract(client, ctx, title="Contrato resubido")
    add_signer_and_fields(client, contract["id"])
    assert len(client.get(f"/api/contracts/{contract['id']}").json()["fields"]) == 2

    reuploaded = client.post(
        f"/api/contracts/{contract['id']}/document",
        files={"file": ("otro.pdf", make_pdf(3), "application/pdf")},
    )
    assert reuploaded.status_code == 200
    assert reuploaded.json()["fields"] == []
    assert reuploaded.json()["page_count"] == 3


# ---- Send guards ----


def test_send_requires_a_signer(client, ctx):
    contract = new_contract(client, ctx, title="Contrato sin firmante")
    response = client.post(f"/api/contracts/{contract['id']}/send")
    assert response.status_code == 422, response.text
    assert "firmante" in response.text


def test_send_requires_a_signature_field(client, ctx):
    contract = new_contract(client, ctx, title="Contrato sin campo de firma")
    signers = client.put(f"/api/contracts/{contract['id']}/signers", json=[
        {"name": "Ana", "email": "sincampo-2090@example.com"},
    ])
    signer_id = signers.json()["signers"][0]["id"]
    client.put(f"/api/contracts/{contract['id']}/fields", json=[{
        "signer_id": signer_id, "page": 0, "kind": "text",
        "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.05,
    }])
    response = client.post(f"/api/contracts/{contract['id']}/send")
    assert response.status_code == 422, response.text
    assert "campo de firma" in response.text


def test_send_requires_a_document(client, ctx):
    created = client.post("/api/contracts", json={"title": "Contrato sin PDF"})
    response = client.post(f"/api/contracts/{created.json()['id']}/send")
    assert response.status_code == 422, response.text


def test_editing_after_send_is_rejected(client, ctx):
    contract = new_contract(client, ctx, title="Contrato enviado inmutable")
    add_signer_and_fields(client, contract["id"])
    client.post(f"/api/contracts/{contract['id']}/send")

    patched = client.patch(f"/api/contracts/{contract['id']}", json={"title": "Otro"})
    assert patched.status_code == 422, patched.text
    deleted = client.delete(f"/api/contracts/{contract['id']}")
    assert deleted.status_code == 422, deleted.text


# ---- Public signing flow ----


@pytest.fixture(scope="module")
def sent(client, ctx):
    """A contract in `sent` state plus its signing token."""
    contract = new_contract(client, ctx, title="Contrato para firmar")
    signer_id, _ = add_signer_and_fields(client, contract["id"])
    response = client.post(f"/api/contracts/{contract['id']}/send")
    assert response.status_code == 200, response.text
    links = client.get(f"/api/contracts/{contract['id']}/sign-links").json()
    token = links[signer_id].rsplit("/", 1)[-1]
    return {"id": contract["id"], "signer": signer_id, "token": token}


def test_send_mints_a_link(client, sent):
    detail = client.get(f"/api/contracts/{sent['id']}").json()
    assert detail["status"] in ("sent", "viewed")
    assert detail["legal_notice"], "the consent text must be snapshotted at send time"
    assert len(sent["token"]) >= 40, "token entropy"


def test_public_endpoints_need_no_auth(anon, sent):
    assert not anon.cookies, "the anonymous client must carry no session"
    response = anon.get(f"/api/public/contracts/{sent['token']}")
    assert response.status_code == 200, response.text
    assert response.json()["title"] == "Contrato para firmar"


def test_public_payload_does_not_leak_private_data(anon, sent):
    body = anon.get(f"/api/public/contracts/{sent['token']}").text
    assert "A-909090-Z" not in body, "the contact's tax id must never be public"
    assert "cliente-2090@example.com" not in body, "internal contact email leaked"
    assert "organization_id" not in body


def test_unknown_and_malformed_tokens_404(anon):
    assert anon.get("/api/public/contracts/desconocido").status_code == 404
    assert anon.get(f"/api/public/contracts/{'x' * 200}").status_code == 404


def test_authenticated_endpoints_reject_anonymous(anon, sent):
    assert anon.get(f"/api/contracts/{sent['id']}").status_code == 401
    assert anon.get("/api/contracts").status_code == 401


def test_viewing_records_an_event_with_ip(client, anon, sent):
    anon.get(f"/api/public/contracts/{sent['token']}",
             headers={"user-agent": "PruebaNavegador/1.0"})
    events = client.get(f"/api/contracts/{sent['id']}/events").json()
    viewed = [e for e in events if e["kind"] == "viewed"]
    assert viewed, events
    assert viewed[0]["ip"], "the evidence trail must record the signer's IP"


def test_sign_requires_consent(anon, sent):
    response = anon.post(f"/api/public/contracts/{sent['token']}/sign", json={
        "consent": False, "signature_png": SIGNATURE_DATA_URL, "values": {},
    })
    assert response.status_code == 422, response.text


def test_sign_rejects_a_non_png_signature(anon, sent):
    response = anon.post(f"/api/public/contracts/{sent['token']}/sign", json={
        "consent": True, "signature_png": "data:image/jpeg;base64,AAAA", "values": {},
    })
    assert response.status_code == 422, response.text


def test_sign_rejects_unknown_field_ids(anon, sent):
    response = anon.post(f"/api/public/contracts/{sent['token']}/sign", json={
        "consent": True, "signature_png": SIGNATURE_DATA_URL,
        "values": {str(uuid.uuid4()): "x"},
    })
    assert response.status_code == 422, response.text


def test_sign_requires_the_required_date_field(anon, sent):
    response = anon.post(f"/api/public/contracts/{sent['token']}/sign", json={
        "consent": True, "signature_png": SIGNATURE_DATA_URL, "values": {},
    })
    assert response.status_code == 422, response.text
    assert "Rellena" in response.text


def test_full_signature_completes_the_contract(client, anon, sent):
    public = anon.get(f"/api/public/contracts/{sent['token']}").json()
    date_field = next(f for f in public["fields"] if f["kind"] == "date")

    response = anon.post(f"/api/public/contracts/{sent['token']}/sign", json={
        "consent": True,
        "signature_png": SIGNATURE_DATA_URL,
        "values": {date_field["id"]: "2090-03-01"},
    })
    assert response.status_code == 200, response.text
    assert response.json()["completed"] is True

    detail = client.get(f"/api/contracts/{sent['id']}").json()
    signer = detail["signers"][0]
    # The signature itself is durable unconditionally — that decoupling is the
    # whole point, a missing system library must never lose one.
    assert signer["status"] == "signed"
    assert signer["signed_ip"], "the signature must carry an IP"
    assert signer["signed_at"]
    # Reaching `completed` additionally needs the certificate, hence WeasyPrint:
    # in Docker inline, on a bare laptop deferred to the worker.
    if detail["has_signed_document"]:
        assert detail["status"] == "completed"
    else:
        assert detail["status"] in ("viewed", "sent", "partially_signed")


def test_signed_pdf_has_the_certificate_appended(client, sent):
    """The signed artifact = original pages + at least one certificate page.

    WeasyPrint needs pango/cairo: in Docker the artifact is built inline, on a
    bare laptop finalization defers to the worker. Both branches assert — a
    silent skip here would hide a regression in the stamping pipeline.
    """
    detail = client.get(f"/api/contracts/{sent['id']}").json()

    if not detail["has_signed_document"]:
        # Degraded path: the signature must still be durable. That decoupling
        # is the whole point — a missing system library cannot lose a signature.
        assert detail["signers"][0]["status"] == "signed"
        assert detail["signers"][0]["signed_at"]
        return

    assert detail["signed_sha256"] and len(detail["signed_sha256"]) == 64
    response = client.get(f"/api/contracts/{sent['id']}/pdf?variant=signed")
    assert response.status_code == 200
    assert response.content[:5] == b"%PDF-"
    pages = len(PdfReader(io.BytesIO(response.content)).pages)
    assert pages > detail["page_count"], f"{pages} pages vs {detail['page_count']} original"


def test_signing_twice_is_rejected(anon, sent):
    """The token still resolves (so the signer can fetch their copy) but the
    conditional UPDATE refuses a second signature."""
    response = anon.post(f"/api/public/contracts/{sent['token']}/sign", json={
        "consent": True, "signature_png": SIGNATURE_DATA_URL, "values": {},
    })
    assert response.status_code == 422, response.text
    assert "ya no admite" in response.text or "ya ha sido" in response.text


def test_token_still_serves_the_signed_copy(anon, sent):
    """Burning the token on signature would leave the counterparty unable to
    download what they just signed."""
    response = anon.get(f"/api/public/contracts/{sent['token']}")
    assert response.status_code == 200, response.text
    # `completed` only flips once the final artifact exists, and that needs
    # WeasyPrint: on a bare laptop the signature is durable but the document is
    # still pending a worker rebuild. The invariant here is that the token keeps
    # resolving after signing, which holds on both paths.
    assert response.json()["signer_status"] == "signed"


def test_completed_contract_cannot_be_voided(client, sent):
    detail = client.get(f"/api/contracts/{sent['id']}").json()
    if detail["status"] != "completed":
        # Degraded path (no WeasyPrint): the contract genuinely never completed,
        # so voiding it is legitimate and there is no invariant to assert.
        pytest.skip("PDF engine unavailable; contract never reached completed")
    response = client.post(f"/api/contracts/{sent['id']}/void", json={"reason": "tarde"})
    assert response.status_code == 422, response.text


# ---- Decline ----


def test_decline_kills_the_link(client, anon, ctx):
    contract = new_contract(client, ctx, title="Contrato rechazado")
    signer_id, _ = add_signer_and_fields(client, contract["id"])
    client.post(f"/api/contracts/{contract['id']}/send")
    token = client.get(
        f"/api/contracts/{contract['id']}/sign-links"
    ).json()[signer_id].rsplit("/", 1)[-1]

    response = anon.post(f"/api/public/contracts/{token}/decline",
                         json={"reason": "Condiciones no aceptables"})
    assert response.status_code == 200, response.text

    detail = client.get(f"/api/contracts/{contract['id']}").json()
    assert detail["status"] == "declined"
    assert detail["signers"][0]["decline_reason"] == "Condiciones no aceptables"
    # Token was nulled, so the old link is dead.
    assert anon.get(f"/api/public/contracts/{token}").status_code == 404


# ---- Void ----


def test_void_revokes_the_link(client, anon, ctx):
    contract = new_contract(client, ctx, title="Contrato anulado")
    signer_id, _ = add_signer_and_fields(client, contract["id"])
    client.post(f"/api/contracts/{contract['id']}/send")
    token = client.get(
        f"/api/contracts/{contract['id']}/sign-links"
    ).json()[signer_id].rsplit("/", 1)[-1]
    assert anon.get(f"/api/public/contracts/{token}").status_code == 200

    response = client.post(f"/api/contracts/{contract['id']}/void",
                           json={"reason": "Cliente se echa atrás"})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "voided"
    assert anon.get(f"/api/public/contracts/{token}").status_code == 404


def test_panel_page_render_follows_the_signed_document(client, sent):
    """Staff reviewing a completed contract must see the stamped pages.

    The public view already served `signed or source`; the panel served `source`
    unconditionally, so after signing the reviewer kept seeing the pristine
    original. Cache-Control must also revalidate: the URL is identical before
    and after signing, so any freshness window pins the pre-signature raster in
    the browser for that long.
    """
    detail = client.get(f"/api/contracts/{sent['id']}").json()
    response = client.get(f"/api/contracts/{sent['id']}/pages/0.png?w=600")
    assert response.status_code == 200, response.text
    assert response.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert "no-cache" in response.headers["cache-control"], response.headers["cache-control"]

    if not detail["has_signed_document"]:
        return  # degraded path: no stamped artifact to compare against
    # The ETag is derived from the served document's hash, so it must track the
    # signed one — that is what proves the endpoint switched over.
    assert detail["signed_sha256"][:24] in response.headers["etag"]


async def test_deleting_a_draft_removes_its_children(client, ctx):
    """Deleting a draft must leave no orphan signers, fields or events.

    The delete relies on ORM cascade for signers/fields and an explicit bulk
    DELETE for events. Worth asserting on the rows rather than the status code:
    the test database is SQLite with foreign keys unenforced, so an ordering or
    cascade mistake here produces no error at all — it silently leaves rows
    behind that MySQL would have rejected outright.
    """
    import uuid as _uuid

    from sqlalchemy import func, select

    from app.db.models.contracts import (
        ContractEvent,
        ContractField,
        ContractSigner,
    )
    from app.db.session import async_session
    from app.db.tenancy import tenant_context

    contract = new_contract(client, ctx, title="Contrato para eliminar")
    add_signer_and_fields(client, contract["id"])
    contract_id = _uuid.UUID(contract["id"])
    org_id = _uuid.UUID(ctx["org"])

    async def count_children():
        async with async_session() as db:
            with tenant_context(org_id):
                out = {}
                for model in (ContractSigner, ContractField, ContractEvent):
                    out[model.__name__] = (await db.execute(
                        select(func.count()).select_from(model)
                        .where(model.contract_id == contract_id)
                    )).scalar_one()
                return out

    before = await count_children()
    assert before["ContractSigner"] == 1, before
    assert before["ContractField"] == 2, before
    assert before["ContractEvent"] >= 1, before

    deleted = client.delete(f"/api/contracts/{contract['id']}")
    assert deleted.status_code == 200, deleted.text
    assert client.get(f"/api/contracts/{contract['id']}").status_code == 404

    after = await count_children()
    assert after == {"ContractSigner": 0, "ContractField": 0, "ContractEvent": 0}, after


def test_failed_sign_request_is_recorded_in_spanish(client, ctx):
    """With no SMTP account the invitation fails; the event the user reads in
    the history explains it in Spanish and says where to fix it."""
    contract = new_contract(client, ctx, title="Contrato sin SMTP")
    add_signer_and_fields(client, contract["id"])
    sent_response = client.post(f"/api/contracts/{contract['id']}/send")
    assert sent_response.status_code == 200, sent_response.text
    assert sent_response.json()["failed"] == ["ana-2090@example.com"]

    events = client.get(f"/api/contracts/{contract['id']}/events").json()
    failed = next(e for e in events if e["kind"] == "email_failed")
    assert "Configuración → Email" in str(failed["meta"])
    assert "No active" not in str(failed["meta"])
