"""Adversarial tenant-isolation suite over the HTTP API.

Two fresh organizations (Alpha and Beta) are created through the public API
and then attacked from every angle: list endpoints, direct-by-id lookups,
independent number series, per-org settings and PDF rendering, journal and
treasury reports, role walls and cross-organization object references. Every
test tries to make data leak between organizations and proves it does not.

Uses 2040 fiscal dates and iso-*-2040@example.com emails so it never collides
with the other test modules sharing the session-scoped database.
"""

import pytest

ADMIN = {"email": "admin@example.com", "password": "test-password-123"}
ORG_A_NAME = "Isolation Alpha 2040 SL"
ORG_B_NAME = "Isolation Beta 2040 SL"
ISSUE_DATE = "2040-01-15"
RANGE_2040 = {"date_from": "2040-01-01", "date_to": "2040-12-31"}

ALPHA_ACCOUNTANT = {"email": "iso-alpha-2040@example.com", "password": "alpha-pass-2040"}
BETA_READONLY = {"email": "iso-beta-2040@example.com", "password": "beta-pass-2040"}

try:  # WeasyPrint needs system libraries (pango/cairo); often absent locally
    from weasyprint import HTML as _HTML  # noqa: F401

    HAS_WEASYPRINT = True
except Exception:
    HAS_WEASYPRINT = False


# ---- Helpers ----


def _login(client, creds):
    response = client.post("/api/auth/login", json=creds)
    assert response.status_code == 200, response.text
    return response.json()


def _switch(client, org_id):
    response = client.post(f"/api/orgs/{org_id}/switch")
    assert response.status_code == 200, response.text


def _default_series_id(series_list):
    return next(
        s["id"] for s in series_list if s["doc_type"] == "invoice" and s["is_default"]
    )


def _default_tax_id(taxes_list):
    return next(t["id"] for t in taxes_list if t["is_default"])


def _create_contact(client, name):
    response = client.post("/api/contacts", json={"kind": "customer", "legal_name": name})
    assert response.status_code in (200, 201), response.text
    return response.json()["id"]


def _create_invoice(client, contact_id, series_id, tax_id, description):
    response = client.post("/api/invoices", json={
        "contact_id": contact_id,
        "series_id": series_id,
        "lines": [{
            "description": description, "qty": "1", "unit_price": "100", "tax_id": tax_id,
        }],
    })
    assert response.status_code == 201, response.text
    return response.json()


def _issue(client, invoice_id, issue_date=ISSUE_DATE):
    response = client.post(
        f"/api/invoices/{invoice_id}/issue", params={"issue_date": issue_date}
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture(scope="module")
def tenants(client, admin):
    """Two fresh organizations built through the API as the admin.

    Org A is populated first (contact, service, expense document, issued
    invoice); org B is created afterwards and its pristine state is captured
    in `b_initial` snapshots BEFORE anything is added to it, then gets its own
    contact and first-2040 issued invoice. The admin's original active
    organization is restored on teardown so later test modules are unaffected.
    """
    _login(client, ADMIN)
    original_org = next(
        o for o in client.get("/api/orgs").json() if o["is_active"]
    )["id"]

    t = {}

    # ---- Org A + private data ----
    created_a = client.post("/api/orgs", json={"name": ORG_A_NAME})
    assert created_a.status_code == 201, created_a.text
    t["org_a"] = created_a.json()["id"]
    t["a_series"] = _default_series_id(client.get("/api/catalog/series").json())
    t["a_tax"] = _default_tax_id(client.get("/api/catalog/taxes").json())
    t["a_contact"] = _create_contact(client, "Cliente Alpha 2040 SL")

    svc = client.post("/api/services", json={
        "name": "Servicio Alpha 2040", "unit_price": "100",
    })
    assert svc.status_code == 201, svc.text
    t["a_service"] = svc.json()["id"]

    upload = client.post(
        "/api/expenses/documents/upload",
        files={"files": ("gasto-alpha-2040.pdf",
                         b"%PDF-1.4 alpha tenant private document 2040",
                         "application/pdf")},
    )
    assert upload.status_code == 201, upload.text
    t["a_doc"] = upload.json()[0]["id"]

    invoice_a = _create_invoice(
        client, t["a_contact"], t["a_series"], t["a_tax"], "Consultoria Alpha enero"
    )
    t["a_invoice"] = invoice_a["id"]
    t["a_full_number"] = _issue(client, invoice_a["id"])["full_number"]

    # ---- Org B: snapshot its state right after creation, then populate ----
    created_b = client.post("/api/orgs", json={"name": ORG_B_NAME})
    assert created_b.status_code == 201, created_b.text
    t["org_b"] = created_b.json()["id"]
    t["b_initial"] = {
        "taxes": client.get("/api/catalog/taxes").json(),
        "series": client.get("/api/catalog/series").json(),
        "contacts": client.get("/api/contacts").json(),
        "services": client.get("/api/services").json(),
        "invoices": client.get("/api/invoices").json(),
        "expense_docs": client.get("/api/expenses/documents").json(),
    }
    t["b_series"] = _default_series_id(t["b_initial"]["series"])
    t["b_tax"] = _default_tax_id(t["b_initial"]["taxes"])
    t["b_contact"] = _create_contact(client, "Cliente Beta 2040 SL")

    invoice_b = _create_invoice(
        client, t["b_contact"], t["b_series"], t["b_tax"], "Consultoria Beta enero"
    )
    t["b_invoice"] = invoice_b["id"]
    t["b_full_number"] = _issue(client, invoice_b["id"])["full_number"]

    yield t

    _login(client, ADMIN)
    _switch(client, original_org)


# ---- 1. A new organization starts clean; foreign ids resolve to 404 ----


def test_new_org_seeded_but_empty_and_foreign_ids_hidden(client, tenants):
    initial = tenants["b_initial"]

    # Seeded defaults exist in B (own copies, not shared rows with A)
    assert any(t["name"].startswith("IGI general") for t in initial["taxes"])
    assert any(s["doc_type"] == "invoice" and s["is_default"] for s in initial["series"])
    assert tenants["b_series"] != tenants["a_series"]
    assert tenants["b_tax"] != tenants["a_tax"]

    # ...but zero business data leaked over from org A
    assert initial["contacts"] == []
    assert initial["services"] == []
    assert initial["invoices"]["total"] == 0 and initial["invoices"]["items"] == []
    assert initial["expense_docs"] == []

    # Direct lookups with org-A UUIDs while switched to B must 404: the ORM
    # tenant filter hides the rows even from primary-key fetches.
    _login(client, ADMIN)
    _switch(client, tenants["org_b"])
    assert client.get(f"/api/invoices/{tenants['a_invoice']}").status_code == 404
    assert client.get(f"/api/services/{tenants['a_service']}").status_code == 404
    assert client.get(f"/api/expenses/documents/{tenants['a_doc']}").status_code == 404
    assert client.get(f"/api/contacts/{tenants['a_contact']}").status_code == 404
    # The PDF of an org-A invoice is equally unreachable
    assert client.get(f"/api/invoices/{tenants['a_invoice']}/pdf").status_code == 404


# ---- 2. Numbering is independent per organization ----


def test_independent_numbering_same_full_number(client, tenants):
    # Both orgs issued their first 2040 invoice through their own default
    # series: the SAME full number, no unique-constraint error (the constraint
    # is (organization_id, full_number)).
    assert tenants["a_full_number"] == "2040-0001"
    assert tenants["b_full_number"] == "2040-0001"

    _login(client, ADMIN)
    _switch(client, tenants["org_b"])
    in_b = client.get("/api/invoices", params=RANGE_2040).json()
    assert [i["id"] for i in in_b["items"]] == [tenants["b_invoice"]]
    assert in_b["items"][0]["full_number"] == "2040-0001"
    assert in_b["items"][0]["contact_name"] == "Cliente Beta 2040 SL"

    _switch(client, tenants["org_a"])
    in_a = client.get("/api/invoices", params=RANGE_2040).json()
    assert [i["id"] for i in in_a["items"]] == [tenants["a_invoice"]]
    assert in_a["items"][0]["full_number"] == "2040-0001"
    assert in_a["items"][0]["contact_name"] == "Cliente Alpha 2040 SL"


# ---- 3. Settings are per-organization; PDFs render the active org's data ----


def test_settings_isolation_and_pdf_company_name(client, tenants, monkeypatch):
    _login(client, ADMIN)
    _switch(client, tenants["org_a"])
    put_a = client.put("/api/settings/values/company", json={"legal_name": "Alpha Legal 2040"})
    assert put_a.status_code == 200, put_a.text

    _switch(client, tenants["org_b"])
    put_b = client.put("/api/settings/values/company", json={"legal_name": "Beta Legal 2040"})
    assert put_b.status_code == 200, put_b.text
    assert client.get("/api/settings/values/company").json()["value"]["legal_name"] == "Beta Legal 2040"

    # B's write did not clobber A's company settings
    _switch(client, tenants["org_a"])
    assert client.get("/api/settings/values/company").json()["value"]["legal_name"] == "Alpha Legal 2040"

    # PDF of an org-B invoice. A draft renders on the fly (nothing persisted),
    # so the endpoint can be hit repeatedly.
    _switch(client, tenants["org_b"])
    draft = _create_invoice(
        client, tenants["b_contact"], tenants["b_series"], tenants["b_tax"], "Borrador PDF beta"
    )
    real = client.get(f"/api/invoices/{draft['id']}/pdf")
    if HAS_WEASYPRINT:
        assert real.status_code == 200, real.text
        assert real.headers["content-type"].startswith("application/pdf")
        assert real.content.startswith(b"%PDF")
    else:
        # Documented local behavior: a clear 422 instead of a boot failure
        assert real.status_code == 422, real.text
        body = real.json()
        assert body["title"] == "Invalid state"
        assert "WeasyPrint" in body["detail"]

    # Independently of WeasyPrint, prove the render context is built from the
    # ACTIVE org's settings by capturing what reaches the PDF engine.
    from app.modules.invoicing import pdf as pdf_module

    captured = {}

    def fake_render(html_src, css_src, context):
        captured["company"] = context["company"]
        captured["contact"] = context["contact"]
        return b"%PDF-1.4 tenancy-test"

    monkeypatch.setattr(pdf_module, "_render", fake_render)
    patched = client.get(f"/api/invoices/{draft['id']}/pdf")
    assert patched.status_code == 200, patched.text
    assert captured["company"].legal_name == "Beta Legal 2040"
    assert captured["contact"].legal_name == "Cliente Beta 2040 SL"


# ---- 4. Journal and treasury reports never mix organizations ----


def test_journal_and_treasury_isolation(client, tenants):
    _login(client, ADMIN)
    _switch(client, tenants["org_a"])
    before = client.get("/api/accounting/journal", params=RANGE_2040)
    assert before.status_code == 200, before.text
    journal_a_before = before.json()
    # Exactly A's own invoice posting; B's issue+post never surfaced here
    assert journal_a_before["total"] == 1
    assert journal_a_before["items"][0]["source"] == "invoice"
    assert journal_a_before["items"][0]["description"] == "Factura 2040-0001"
    summary_before = client.get("/api/treasury/summary").json()

    # Fresh accounting activity in org B (its invoice already posted at issue
    # time in the fixture; add a manual entry on top).
    _switch(client, tenants["org_b"])
    manual = client.post("/api/accounting/journal", json={
        "entry_date": "2040-02-01",
        "description": "Asiento privado Beta 2040",
        "lines": [
            {"account_code": "57200000", "debit": "500", "credit": "0"},
            {"account_code": "70500000", "debit": "0", "credit": "500"},
        ],
    })
    assert manual.status_code == 201, manual.text
    journal_b = client.get("/api/accounting/journal", params=RANGE_2040).json()
    assert journal_b["total"] == 2
    assert {e["description"] for e in journal_b["items"]} == {
        "Factura 2040-0001", "Asiento privado Beta 2040",
    }

    # Org A's journal is byte-identical to the snapshot and B's entry is
    # unfindable even by targeted search; treasury summary unchanged.
    _switch(client, tenants["org_a"])
    after = client.get("/api/accounting/journal", params=RANGE_2040).json()
    assert after == journal_a_before
    assert client.get(
        "/api/accounting/journal", params={"q": "Asiento privado Beta"}
    ).json()["total"] == 0
    assert client.get("/api/treasury/summary").json() == summary_before


# ---- 5. Permission walls ----


def test_permission_walls(client, tenants):
    # Invite an accountant into A only and a readonly member into B only
    _login(client, ADMIN)
    _switch(client, tenants["org_a"])
    invite_a = client.post("/api/orgs/current/invitations", json={
        "email": ALPHA_ACCOUNTANT["email"], "role": "accountant",
    })
    assert invite_a.status_code == 201, invite_a.text
    _switch(client, tenants["org_b"])
    invite_b = client.post("/api/orgs/current/invitations", json={
        "email": BETA_READONLY["email"], "role": "readonly",
    })
    assert invite_b.status_code == 201, invite_b.text

    client.cookies.clear()
    for invite, creds, name in (
        (invite_a, ALPHA_ACCOUNTANT, "Alpha Accountant"),
        (invite_b, BETA_READONLY, "Beta Readonly"),
    ):
        accepted = client.post(
            f"/api/orgs/invitations/{invite.json()['token']}/accept",
            json={"name": name, "password": creds["password"]},
        )
        assert accepted.status_code == 200, accepted.text

    # Member ONLY of A: cannot switch into B, cannot fetch B rows by id,
    # and (being accountant, not admin) cannot invite anybody.
    _login(client, ALPHA_ACCOUNTANT)
    me = client.get("/api/auth/me").json()
    assert {o["name"] for o in me["organizations"]} == {ORG_A_NAME}
    assert me["active_organization_id"] == tenants["org_a"]
    assert client.post(f"/api/orgs/{tenants['org_b']}/switch").status_code == 403
    assert client.get(f"/api/invoices/{tenants['b_invoice']}").status_code == 404
    assert client.post("/api/orgs/current/invitations", json={
        "email": "iso-mole-2040@example.com", "role": "admin",
    }).status_code == 403

    # Readonly member of B: reads fine, but every write is walled off
    _login(client, BETA_READONLY)
    listing = client.get("/api/invoices")
    assert listing.status_code == 200, listing.text
    listed_ids = {i["id"] for i in listing.json()["items"]}
    assert tenants["b_invoice"] in listed_ids
    assert tenants["a_invoice"] not in listed_ids
    assert client.post("/api/services", json={
        "name": "Sneaky RO 2040", "unit_price": "1",
    }).status_code == 403
    assert client.post("/api/invoices", json={
        "contact_id": tenants["b_contact"],
        "series_id": tenants["b_series"],
        "lines": [{"description": "denied", "qty": "1", "unit_price": "10"}],
    }).status_code == 403
    assert client.post("/api/orgs/current/invitations", json={
        "email": "iso-mole2-2040@example.com", "role": "readonly",
    }).status_code == 403

    _login(client, ADMIN)


# ---- 6. Cross-organization object references are rejected or scoped ----


def test_cross_org_references_rejected(client, tenants):
    _login(client, ADMIN)
    _switch(client, tenants["org_b"])

    # Foreign contact on create: the tenant filter makes the lookup miss
    poisoned = client.post("/api/invoices", json={
        "contact_id": tenants["a_contact"],
        "series_id": tenants["b_series"],
        "lines": [{"description": "cross-tenant", "qty": "1", "unit_price": "10"}],
    })
    assert poisoned.status_code in (404, 422), poisoned.text

    # Foreign catalog references on lines (service/tax from org A)
    for field, value in (("service_id", tenants["a_service"]), ("tax_id", tenants["a_tax"])):
        response = client.post("/api/invoices", json={
            "contact_id": tenants["b_contact"],
            "series_id": tenants["b_series"],
            "lines": [{
                "description": "cross-line", "qty": "1", "unit_price": "10", field: value,
            }],
        })
        assert response.status_code in (404, 422), (field, response.text)

    # Foreign number series: whether or not the raw id is accepted at draft
    # time, issuing must not find it (and must not consume A's counter).
    draft = client.post("/api/invoices", json={
        "contact_id": tenants["b_contact"],
        "series_id": tenants["a_series"],
        "lines": [{"description": "serie ajena", "qty": "1", "unit_price": "10"}],
    })
    if draft.status_code == 201:
        stolen = client.post(
            f"/api/invoices/{draft.json()['id']}/issue",
            params={"issue_date": "2040-03-01"},
        )
        assert stolen.status_code in (404, 422), stolen.text
    else:
        assert draft.status_code in (404, 422), draft.text

    # Updating an existing B draft to point at an org-A contact must fail too
    draft_b = _create_invoice(
        client, tenants["b_contact"], tenants["b_series"], tenants["b_tax"], "Borrador update"
    )
    hijack = client.put(f"/api/invoices/{draft_b['id']}", json={
        "contact_id": tenants["a_contact"],
        "series_id": tenants["b_series"],
        "lines": [{"description": "cross-update", "qty": "1", "unit_price": "10"}],
    })
    assert hijack.status_code in (404, 422), hijack.text
    # The draft still points at its own org's contact
    assert client.get(f"/api/invoices/{draft_b['id']}").json()["contact_id"] == tenants["b_contact"]

    # None of the attempts above consumed org A's numbering: the next invoice
    # issued in A is still number 2 of 2040.
    _switch(client, tenants["org_a"])
    second = _create_invoice(
        client, tenants["a_contact"], tenants["a_series"], tenants["a_tax"], "Segunda Alpha 2040"
    )
    assert _issue(client, second["id"], "2040-03-05")["full_number"] == "2040-0002"
