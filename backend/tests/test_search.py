"""Unified /search endpoint: grouping, matching by number and by contact name,
organization isolation and the minimum-length guard.

Everything lives in two freshly created organizations (Search A / Search B) and
uses fiscal year 2090 plus the distinctive token "Busqueda" so it never
collides with the other modules sharing the session-scoped SQLite database.
Bank movements and expenses are seeded straight through the ORM (there is no
public create endpoint for a raw movement), scoped to org A with tenant_context.
"""

import asyncio
import re
import uuid
from datetime import date
from decimal import Decimal

import pytest

ADMIN = {"email": "admin@example.com", "password": "test-password-123"}
ORG_A_NAME = "Search A 2090 SL"
ORG_B_NAME = "Search B 2090 SL"
TOKEN = "Busqueda"
CONTACT_NAME = "Busqueda Cliente Comun 2090 SL"
MONEY_RE = re.compile(r"^-?\d+\.\d{2}$")


# ---- Helpers ----


def _login(client, creds=ADMIN):
    response = client.post("/api/auth/login", json=creds)
    assert response.status_code == 200, response.text


def _switch(client, org_id):
    assert client.post(f"/api/orgs/{org_id}/switch").status_code == 200


def _create_org(client, name):
    created = client.post("/api/orgs", json={"name": name})
    assert created.status_code == 201, created.text
    return created.json()["id"]


def _default_invoice_series(client):
    series = client.get("/api/catalog/series").json()
    return next(s["id"] for s in series if s["doc_type"] == "invoice" and s["is_default"])


def _default_tax(client):
    return next(t["id"] for t in client.get("/api/catalog/taxes").json() if t["is_default"])


def _create_contact(client, name):
    response = client.post("/api/contacts", json={"kind": "customer", "legal_name": name})
    assert response.status_code in (200, 201), response.text
    return response.json()["id"]


def _seed_direct(org_a_id, account_id, contact_id):
    """Insert the two expenses + one bank movement directly into org A.

    Runs on its own event loop (mirrors conftest's bootstrap query) and wraps
    the writes in tenant_context so organization_id lands on org A regardless of
    the process-wide default org.
    """
    from app.db.models.banking import BankTransaction, TxSourceFormat
    from app.db.models.expenses import Expense
    from app.db.session import async_session
    from app.db.tenancy import tenant_context

    async def _run():
        with tenant_context(uuid.UUID(org_a_id)):
            async with async_session() as db:
                expense = Expense(
                    contact_id=uuid.UUID(contact_id),
                    supplier_invoice_number="GASTO-BUSQ-2090",
                    issue_date=date(2090, 1, 20),
                    subtotal=Decimal("100.00"), tax_total=Decimal("0.00"),
                    total=Decimal("100.00"),
                )
                merchant_expense = Expense(
                    merchant="MerchanteBusqueda 2090",
                    supplier_invoice_number="TICKET-2090",
                    issue_date=date(2090, 1, 22),
                    subtotal=Decimal("30.00"), tax_total=Decimal("0.00"),
                    total=Decimal("30.00"),
                )
                tx = BankTransaction(
                    bank_account_id=uuid.UUID(account_id),
                    booking_date=date(2090, 1, 25),
                    amount=Decimal("-42.50"), currency="EUR",
                    counterparty_name="Contraparte Busqueda 2090",
                    description="Pago Busqueda 2090 concepto varios",
                    dedupe_hash=uuid.uuid4().hex,
                    source_format=TxSourceFormat.manual,
                )
                db.add_all([expense, merchant_expense, tx])
                await db.commit()
                return {
                    "expense": str(expense.id),
                    "merchant_expense": str(merchant_expense.id),
                    "tx": str(tx.id),
                }

    return asyncio.run(_run())


@pytest.fixture(scope="module")
def seeded(client, admin):
    """Two orgs; org A gets one of every searchable entity, org B a decoy
    contact carrying the same token to prove cross-org isolation."""
    _login(client)
    original_org = next(o for o in client.get("/api/orgs").json() if o["is_active"])["id"]

    data = {}

    # ---- Org A + its searchable data ----
    org_a = _create_org(client, ORG_A_NAME)  # creating an org switches into it
    data["org_a"] = org_a
    series = _default_invoice_series(client)
    tax = _default_tax(client)
    contact_id = _create_contact(client, CONTACT_NAME)
    data["contact"] = contact_id

    invoice = client.post("/api/invoices", json={
        "contact_id": contact_id, "series_id": series,
        "lines": [{"description": "Consultoria Busqueda", "qty": "1",
                   "unit_price": "100", "tax_id": tax}],
    })
    assert invoice.status_code == 201, invoice.text
    data["invoice"] = invoice.json()["id"]
    issued = client.post(f"/api/invoices/{data['invoice']}/issue",
                         params={"issue_date": "2090-01-15"})
    assert issued.status_code == 200, issued.text
    data["invoice_number"] = issued.json()["full_number"]
    data["invoice_total"] = issued.json()["total"]

    quote = client.post("/api/quotes", json={
        "contact_id": contact_id,
        "lines": [{"description": "Presupuesto Busqueda", "qty": "1", "unit_price": "50"}],
    })
    assert quote.status_code == 201, quote.text
    data["quote"] = quote.json()["id"]

    credit_note = client.post("/api/invoices", json={
        "kind": "credit_note", "contact_id": contact_id,
        "lines": [{"description": "Abono Busqueda", "qty": "1", "unit_price": "20"}],
    })
    assert credit_note.status_code == 201, credit_note.text
    data["credit_note"] = credit_note.json()["id"]

    service = client.post("/api/services", json={
        "code": "BUSCA1", "name": "Servicio Busqueda 2090", "unit_price": "10",
    })
    assert service.status_code == 201, service.text
    data["service"] = service.json()["id"]

    account = client.post("/api/banking/accounts", json={"name": "Cuenta Busqueda", "currency": "EUR"})
    assert account.status_code == 201, account.text
    data["account"] = account.json()["id"]

    # ---- Org B decoy (same token, must never leak into A's results) ----
    org_b = _create_org(client, ORG_B_NAME)  # now active in B
    data["org_b"] = org_b
    data["b_contact"] = _create_contact(client, "Busqueda Cliente Ajeno 2090 SL")

    # Back to A and seed the ORM-only entities directly into it
    _switch(client, org_a)
    data.update(_seed_direct(org_a, data["account"], contact_id))

    yield data

    _login(client)
    _switch(client, original_org)


def _search(client, q, **params):
    response = client.get("/api/search", params={"q": q, **params})
    assert response.status_code == 200, response.text
    return response.json()


def _by_type(body):
    return {g["type"]: g for g in body["groups"]}


# ---- Tests ----


def test_grouping_shape_and_all_entities(client, seeded):
    """The broad token hits every entity type: one group per type, correct
    Spanish labels, and the documented shape."""
    body = _search(client, TOKEN)
    assert body["query"] == TOKEN
    groups = _by_type(body)

    assert set(groups) == {
        "invoice", "quote", "credit_note", "expense", "contact", "service", "transaction",
    }
    assert {t: groups[t]["label"] for t in groups} == {
        "invoice": "Facturas",
        "quote": "Presupuestos",
        "credit_note": "Abonos",
        "expense": "Compras",
        "contact": "Contactos",
        "service": "Servicios",
        "transaction": "Movimientos",
    }

    # Every item carries the documented fields
    for group in body["groups"]:
        assert group["items"], group["type"]
        for item in group["items"]:
            assert item["type"] == group["type"]
            assert item["id"] and item["title"] and item["href"]

    # Seeded ids land in their groups
    assert seeded["invoice"] in [i["id"] for i in groups["invoice"]["items"]]
    assert seeded["quote"] in [i["id"] for i in groups["quote"]["items"]]
    assert seeded["credit_note"] in [i["id"] for i in groups["credit_note"]["items"]]
    assert seeded["service"] in [i["id"] for i in groups["service"]["items"]]
    assert seeded["contact"] in [i["id"] for i in groups["contact"]["items"]]
    assert seeded["tx"] in [i["id"] for i in groups["transaction"]["items"]]
    expense_ids = [i["id"] for i in groups["expense"]["items"]]
    assert {seeded["expense"], seeded["merchant_expense"]} <= set(expense_ids)


def test_hrefs_amounts_and_titles(client, seeded):
    body = _search(client, TOKEN)
    groups = _by_type(body)

    invoice = next(i for i in groups["invoice"]["items"] if i["id"] == seeded["invoice"])
    assert invoice["href"] == f"/invoices/{seeded['invoice']}"
    assert invoice["title"] == seeded["invoice_number"]
    assert invoice["subtitle"] == CONTACT_NAME
    assert invoice["date"] == "2090-01-15"
    assert MONEY_RE.match(invoice["amount"]) and invoice["amount"] == seeded["invoice_total"]

    # Credit notes deliberately open in the invoice editor
    credit = next(i for i in groups["credit_note"]["items"] if i["id"] == seeded["credit_note"])
    assert credit["href"] == f"/invoices/{seeded['credit_note']}"

    quote = next(i for i in groups["quote"]["items"] if i["id"] == seeded["quote"])
    assert quote["href"] == f"/quotes/{seeded['quote']}"
    assert quote["title"] == "Borrador"  # never issued

    # Expenses point at the list (no per-expense detail route in the frontend)
    for item in groups["expense"]["items"]:
        assert item["href"] == "/purchases"

    service = next(i for i in groups["service"]["items"] if i["id"] == seeded["service"])
    assert service["href"] == f"/services/{seeded['service']}"
    assert service["amount"] is None and service["date"] is None

    tx = next(i for i in groups["transaction"]["items"] if i["id"] == seeded["tx"])
    assert tx["href"] == "/recon"
    assert tx["amount"] == "-42.50" and MONEY_RE.match(tx["amount"])
    assert tx["date"] == "2090-01-25"
    assert tx["subtitle"] == "Contraparte Busqueda 2090"


def test_match_by_full_number(client, seeded):
    """Searching the invoice number returns exactly that invoice."""
    body = _search(client, seeded["invoice_number"])
    groups = _by_type(body)
    assert groups["invoice"]["items"][0]["id"] == seeded["invoice"]
    # The number is unique enough that no other document type matches it
    assert set(groups) == {"invoice"}


def test_match_by_contact_name(client, seeded):
    """The shared contact name pulls the contact plus every document that
    references it — but not the merchant-only expense or the bank movement."""
    body = _search(client, "Busqueda Cliente Comun")
    groups = _by_type(body)
    assert set(groups) == {"invoice", "quote", "credit_note", "expense", "contact"}

    expense = groups["expense"]["items"]
    assert [i["id"] for i in expense] == [seeded["expense"]]
    assert expense[0]["subtitle"] == CONTACT_NAME  # supplier name via the join


def test_merchant_only_expense_survives_outer_join(client, seeded):
    """A contact-less expense is still found by its merchant name (proves the
    outer join keeps NULL-contact rows under the tenant filter)."""
    body = _search(client, "MerchanteBusqueda")
    groups = _by_type(body)
    assert set(groups) == {"expense"}
    item = groups["expense"]["items"][0]
    assert item["id"] == seeded["merchant_expense"]
    assert item["subtitle"] == "MerchanteBusqueda 2090"


def test_organization_isolation(client, seeded):
    """Org B's decoy contact carries the same token yet never appears while
    searching from org A."""
    body = _search(client, TOKEN)
    all_ids = {item["id"] for group in body["groups"] for item in group["items"]}
    assert seeded["b_contact"] not in all_ids
    assert seeded["contact"] in all_ids  # A's own contact is present


def test_min_length_guard(client, seeded):
    for term in ("", "a", " "):
        body = _search(client, term)
        assert body["groups"] == []
    # No q parameter at all is also an empty result
    empty = client.get("/api/search").json()
    assert empty["groups"] == []


def test_limit_caps_each_group(client, seeded):
    """limit bounds every group independently."""
    body = _search(client, TOKEN, limit=1)
    for group in body["groups"]:
        assert len(group["items"]) <= 1
    # The expense group has two hits for TOKEN, so limit=1 must trim it
    expense = next(g for g in body["groups"] if g["type"] == "expense")
    assert len(expense["items"]) == 1
