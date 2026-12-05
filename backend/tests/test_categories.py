"""Category management from the panel: stricter create/update, usage counts,
delete and merge.

The suite shares one database and other modules read `categories[0]` of the
bootstrap organization, so almost everything here runs inside two scratch
organizations (one business, one personal) that are purged when the module
ends. The only rows created in the bootstrap organization are named
`ZZ Cat …` and removed by the test that creates them (with the module teardown
as a safety net). Every test leaves the session logged in as the bootstrap
admin on its original organization.
"""

import asyncio
import io
import json
import os
import uuid
from decimal import Decimal

import pytest

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "test-password-123"
READONLY = {"email": "zz-cat-readonly@example.com", "password": "zz-cat-password-123"}

BUSINESS_ORG_NAME = "ZZ Cat Pruebas SL"
PERSONAL_ORG_NAME = "ZZ Cat Personal"

# Same value the other MCP modules export; the endpoint reads it per request
DEV_TOKEN = "test-mcp-dev-token-please-do-not-use-in-prod"
os.environ["CUBEBOOKS_MCP_DEV_TOKEN"] = DEV_TOKEN

CATEGORY_KEYS = {"id", "parent_id", "name", "kind", "account_code"}
USAGE_KEYS = {
    "transactions", "rules", "expenses", "contacts", "services",
    "recon_rules", "reconciliations", "total",
}
NO_MOVES = {
    "transactions": 0, "rules": 0, "expenses": 0, "contacts": 0,
    "services": 0, "recon_rules": 0, "reconciliations": 0,
}


def _login(client, email=ADMIN_EMAIL, password=ADMIN_PASSWORD):
    response = client.post("/api/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text


def _switch(client, org_id):
    response = client.post(f"/api/orgs/{org_id}/switch")
    assert response.status_code == 200, response.text


def _delete_zz_categories(client):
    for row in client.get("/api/catalog/categories").json():
        if row["name"].startswith("ZZ Cat"):
            client.delete(f"/api/catalog/categories/{row['id']}")


@pytest.fixture(scope="module")
def orgs(client, admin):
    """Scratch organizations, purged on teardown."""
    _login(client)
    bootstrap = next(o for o in client.get("/api/orgs").json() if o["is_active"])["id"]

    business = client.post("/api/orgs", json={"name": BUSINESS_ORG_NAME})
    assert business.status_code == 201, business.text
    personal = client.post("/api/orgs", json={"name": PERSONAL_ORG_NAME, "kind": "personal"})
    assert personal.status_code == 201, personal.text
    _switch(client, bootstrap)

    ids = {
        "bootstrap": bootstrap,
        "business": business.json()["id"],
        "personal": personal.json()["id"],
    }
    yield ids

    client.cookies.clear()
    _login(client)
    _switch(client, bootstrap)
    _delete_zz_categories(client)
    for key in ("business", "personal"):
        client.delete(f"/api/orgs/{ids[key]}")
    _switch(client, bootstrap)


@pytest.fixture
def business(client, orgs):
    """Run the test inside the scratch business organization."""
    _login(client)
    _switch(client, orgs["business"])
    yield orgs["business"]
    client.cookies.clear()
    _login(client)
    _switch(client, orgs["bootstrap"])


@pytest.fixture
def personal(client, orgs):
    """Run the test inside the scratch personal organization."""
    _login(client)
    _switch(client, orgs["personal"])
    yield orgs["personal"]
    client.cookies.clear()
    _login(client)
    _switch(client, orgs["bootstrap"])


def _create(client, name, kind="expense", **extra):
    response = client.post("/api/catalog/categories", json={"name": name, "kind": kind, **extra})
    assert response.status_code == 201, response.text
    return response.json()


def _put(client, row, **changes):
    body = {
        "name": row["name"], "kind": row["kind"],
        "account_code": row["account_code"], "parent_id": row["parent_id"],
        **changes,
    }
    return client.put(f"/api/catalog/categories/{row['id']}", json=body)


def _usage(client, category_id):
    rows = client.get("/api/catalog/categories/usage")
    assert rows.status_code == 200, rows.text
    return next((r for r in rows.json() if r["id"] == category_id), None)


def _names(client):
    return {c["name"] for c in client.get("/api/catalog/categories").json()}


def _account(client, name):
    response = client.post("/api/banking/accounts", json={"name": name, "currency": "EUR"})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _import(client, account_id, rows):
    """Import movements through the seeded generic CSV profile and return them
    keyed by description."""
    profiles = client.get("/api/banking/profiles").json()
    generic = next(p for p in profiles if p["name"].startswith("Genérico"))
    content = ("Fecha;Concepto;Importe\n" + "\n".join(rows) + "\n").encode()
    result = client.post(
        f"/api/banking/accounts/{account_id}/import",
        params={"profile_id": generic["id"]},
        files={"file": (f"zz-cat-{uuid.uuid4().hex[:8]}.csv", io.BytesIO(content), "text/csv")},
    )
    assert result.status_code == 200, result.text
    items = client.get(
        "/api/banking/transactions", params={"account_id": account_id, "limit": 500}
    ).json()["items"]
    return {tx["description"]: tx for tx in items}


def _categorize(client, tx_id, category_id):
    response = client.patch(
        f"/api/banking/transactions/{tx_id}", json={"category_id": category_id}
    )
    assert response.status_code == 200, response.text


def _tx_category(tx_id):
    """Stored category of a movement, soft-deleted ones included (the API hides them)."""
    from sqlalchemy import select

    from app.db.models.banking import BankTransaction
    from app.db.session import async_session
    from app.db.tenancy import untenanted

    async def _go():
        with untenanted():
            async with async_session() as db:
                value = (await db.execute(
                    select(BankTransaction.category_id)
                    .where(BankTransaction.id == uuid.UUID(tx_id))
                )).scalar_one()
        return str(value) if value is not None else None

    return asyncio.run(_go())


def _add_writeoff(org_id, tx_id, category_id):
    """A write-off reconciliation pointing at a category (no cheap API path)."""
    from app.db.models.recon import MatchedBy, Reconciliation, ReconTargetType, WriteoffKind
    from app.db.session import async_session
    from app.db.tenancy import tenant_context

    async def _go():
        with tenant_context(uuid.UUID(org_id)):
            async with async_session() as db:
                row = Reconciliation(
                    bank_transaction_id=uuid.UUID(tx_id),
                    target_type=ReconTargetType.writeoff,
                    writeoff_kind=WriteoffKind.bank_fee,
                    writeoff_category_id=uuid.UUID(category_id),
                    amount_applied=Decimal("1.00"),
                    matched_by=MatchedBy.manual,
                )
                db.add(row)
                await db.commit()
                return str(row.id)

    return asyncio.run(_go())


def _writeoff_category(reconciliation_id):
    from sqlalchemy import select

    from app.db.models.recon import Reconciliation
    from app.db.session import async_session
    from app.db.tenancy import untenanted

    async def _go():
        with untenanted():
            async with async_session() as db:
                return str((await db.execute(
                    select(Reconciliation.writeoff_category_id)
                    .where(Reconciliation.id == uuid.UUID(reconciliation_id))
                )).scalar_one())

    return asyncio.run(_go())


def _audit(client, action):
    response = client.get(
        "/api/audit", params={"entity": "category", "action": action, "limit": 200}
    )
    assert response.status_code == 200, response.text
    return response.json()["items"]


# ------------------------------------------------------------------ create


def test_create_trims_name_and_refuses_duplicates(client, business):
    created = client.post("/api/catalog/categories", json={
        "name": "  ZZ Cat   Café  ", "kind": "expense", "account_code": "",
    })
    assert created.status_code == 201, created.text
    row = created.json()
    assert set(row) == CATEGORY_KEYS
    assert row["name"] == "ZZ Cat Café"       # trimmed, inner whitespace collapsed
    assert row["account_code"] is None        # empty string is no account

    # Same name once case and accents are ignored
    duplicate = client.post("/api/catalog/categories", json={
        "name": "zz cat cafe", "kind": "expense",
    })
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["detail"] == "Ya existe una categoría llamada «ZZ Cat Café»"

    # Income and expense share one namespace
    cross_kind = client.post("/api/catalog/categories", json={
        "name": "ZZ CAT  CAFÉ", "kind": "income",
    })
    assert cross_kind.status_code == 409, cross_kind.text

    empty = client.post("/api/catalog/categories", json={"name": "   ", "kind": "expense"})
    assert empty.status_code == 422
    assert empty.json()["detail"] == "El nombre es obligatorio"

    reserved = client.post("/api/catalog/categories", json={
        "name": " sin  Categoría ", "kind": "expense",
    })
    assert reserved.status_code == 422
    assert reserved.json()["detail"] == "«Sin categoría» es un nombre reservado"

    too_long = client.post("/api/catalog/categories", json={
        "name": "ZZ Cat " + "x" * 100, "kind": "expense",
    })
    assert too_long.status_code == 422
    assert too_long.json()["detail"] == "El nombre no puede superar 100 caracteres"

    orphan = client.post("/api/catalog/categories", json={
        "name": "ZZ Cat Huérfana", "kind": "expense", "parent_id": str(uuid.uuid4()),
    })
    assert orphan.status_code == 404
    assert "ZZ Cat Huérfana" not in _names(client)

    entry = next(e for e in _audit(client, "create") if e["entity_id"] == row["id"])
    assert entry["after"] == {"name": "ZZ Cat Café", "kind": "expense", "account_code": None}


# ------------------------------------------------------------------ update


def test_update_rename_rules_and_audit(client, business):
    row = _create(client, "ZZ Cat Ñandú", account_code="6290")
    other = _create(client, "ZZ Cat Otra")

    # A case/accent variant of its own name is not a duplicate of itself
    renamed = _put(client, row, name=" zz cat nandu ")
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "zz cat nandu"
    assert renamed.json()["account_code"] == "6290"

    # ...but another category's name is
    clash = _put(client, row, name="ZZ CAT OTRA")
    assert clash.status_code == 409
    assert clash.json()["detail"] == "Ya existe una categoría llamada «ZZ Cat Otra»"

    assert _put(client, row, name="").status_code == 422
    assert _put(client, row, parent_id=row["id"]).status_code == 422
    assert _put(client, row, parent_id=str(uuid.uuid4())).status_code == 404

    missing = _put(client, {**row, "id": str(uuid.uuid4())})
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Category not found"

    # Nothing above changed the row
    current = next(
        c for c in client.get("/api/catalog/categories").json() if c["id"] == row["id"]
    )
    assert current == {**row, "name": "zz cat nandu"}

    entry = next(e for e in _audit(client, "update") if e["entity_id"] == row["id"])
    assert entry["before"] == {"name": "ZZ Cat Ñandú", "kind": "expense", "account_code": "6290"}
    assert entry["after"] == {"name": "zz cat nandu", "kind": "expense", "account_code": "6290"}

    for leftover in (row, other):
        assert client.delete(f"/api/catalog/categories/{leftover['id']}").status_code == 200


def test_kind_change_blocked_by_expenses_and_services(client, business):
    spend = _create(client, "ZZ Cat Tipo Gasto")
    earn = _create(client, "ZZ Cat Tipo Ingreso", kind="income")
    free = _create(client, "ZZ Cat Tipo Libre")

    expense = client.post("/api/expenses", json={
        "new_supplier_name": "ZZ Cat Proveedor Tipo SL",
        "supplier_invoice_number": "ZZCAT-TIPO-1",
        "issue_date": "2047-03-01",
        "subtotal": "10.00", "tax_total": "0", "total": "10.00",
        "category_id": spend["id"],
    })
    assert expense.status_code == 201, expense.text
    service = client.post("/api/services", json={
        "code": "ZZCATT", "name": "ZZ Cat Servicio Tipo", "unit_price": "10",
        "category_id": earn["id"],
    })
    assert service.status_code == 201, service.text

    to_income = _put(client, spend, kind="income")
    assert to_income.status_code == 409, to_income.text
    assert to_income.json()["detail"] == "No se puede cambiar a ingreso: la usa 1 gasto"

    to_expense = _put(client, earn, kind="expense")
    assert to_expense.status_code == 409, to_expense.text
    assert to_expense.json()["detail"] == "No se puede cambiar a gasto: la usa 1 servicio"

    # Bank movements do not block a kind change
    account = _account(client, "ZZ Cat Banco Tipo")
    txs = _import(client, account, ["01/02/2047;ZZCAT TIPO UNO;-5,00"])
    _categorize(client, txs["ZZCAT TIPO UNO"]["id"], free["id"])
    changed = _put(client, free, kind="income")
    assert changed.status_code == 200, changed.text
    assert changed.json()["kind"] == "income"


# ------------------------------------------------------------------- usage


def test_usage_counts_every_reference(client, business):
    row = _create(client, "ZZ Cat Uso")
    idle = _create(client, "ZZ Cat Uso Libre")
    account = _account(client, "ZZ Cat Banco Uso")
    txs = _import(client, account, [
        "01/03/2047;ZZCAT USO UNO;-5,00",
        "02/03/2047;ZZCAT USO DOS;-6,00",
        "03/03/2047;ZZCAT USO TRES;-7,00",
        "04/03/2047;ZZCAT USO SIN;-8,00",
    ])
    for name in ("ZZCAT USO UNO", "ZZCAT USO DOS", "ZZCAT USO TRES"):
        _categorize(client, txs[name]["id"], row["id"])
    # A soft-deleted movement no longer counts
    assert client.delete(
        f"/api/banking/transactions/{txs['ZZCAT USO TRES']['id']}"
    ).status_code == 200

    rule = client.post("/api/banking/rules", json={
        "pattern": "zzcat uso patron", "category_id": row["id"],
    })
    assert rule.status_code == 201, rule.text
    recon_rule = client.post("/api/recon/rules", json={
        "name": "ZZ Cat regla uso", "priority": 900,
        "conditions": {"description_regex": "ZZCAT-NEVER-MATCHES"},
        "actions": {"set_category": row["id"]},
    })
    assert recon_rule.status_code == 201, recon_rule.text
    contact = client.post("/api/contacts", json={
        "kind": "supplier", "legal_name": "ZZ Cat Contacto Uso",
        "default_category_id": row["id"],
    })
    assert contact.status_code in (200, 201), contact.text

    entry = _usage(client, row["id"])
    assert set(entry) == CATEGORY_KEYS | {"builtin", "usage"}
    assert set(entry["usage"]) == USAGE_KEYS
    assert entry["builtin"] is False
    assert entry["usage"] == {
        "transactions": 2, "rules": 1, "expenses": 0, "contacts": 1, "services": 0,
        "recon_rules": 1, "reconciliations": 0, "total": 5,
    }
    assert _usage(client, idle["id"])["usage"]["total"] == 0

    # Every category of the organization, ordered by name like the plain listing
    listing = client.get("/api/catalog/categories").json()
    usage = client.get("/api/catalog/categories/usage").json()
    assert [u["id"] for u in usage] == [c["id"] for c in listing]

    # In use: refused without a target, naming only the non-zero counters
    refused = client.delete(f"/api/catalog/categories/{row['id']}")
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == (
        "La categoría está en uso (2 movimientos, 1 regla, 1 contacto, "
        "1 regla de conciliación). Elige otra a la que mover todo."
    )
    assert "ZZ Cat Uso" in _names(client)


# ------------------------------------------------------------------ delete


def test_delete_unused(client, business):
    row = _create(client, "ZZ Cat Borrable", account_code="6000")
    child = _create(client, "ZZ Cat Borrable Hija", parent_id=row["id"])

    deleted = client.delete(f"/api/catalog/categories/{row['id']}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {"deleted": True, "merged_into": None, "moved": NO_MOVES}
    assert "ZZ Cat Borrable" not in _names(client)

    # The child survives without a parent
    assert _usage(client, child["id"])["parent_id"] is None

    again = client.delete(f"/api/catalog/categories/{row['id']}")
    assert again.status_code == 404
    assert again.json()["detail"] == "Category not found"

    entry = next(e for e in _audit(client, "delete") if e["entity_id"] == row["id"])
    assert entry["before"] == {
        "name": "ZZ Cat Borrable", "kind": "expense", "account_code": "6000",
    }
    assert entry["after"] == {"merged_into": None, "target_name": None, "moved": NO_MOVES}


def test_delete_with_only_soft_deleted_movements(client, business):
    row = _create(client, "ZZ Cat Papelera")
    account = _account(client, "ZZ Cat Banco Papelera")
    txs = _import(client, account, ["01/04/2047;ZZCAT PAPELERA UNO;-5,00"])
    tx_id = txs["ZZCAT PAPELERA UNO"]["id"]
    _categorize(client, tx_id, row["id"])
    assert client.delete(f"/api/banking/transactions/{tx_id}").status_code == 200
    assert _tx_category(tx_id) == row["id"]
    assert _usage(client, row["id"])["usage"]["total"] == 0

    deleted = client.delete(f"/api/catalog/categories/{row['id']}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["moved"] == NO_MOVES
    # The hidden row no longer points at a category that does not exist
    assert _tx_category(tx_id) is None


def test_merge_moves_every_reference(client, business):
    # No account code on the source: posting the expense below would need it in
    # the chart of accounts, which is beside the point here
    source = _create(client, "ZZ Cat Origen")
    # The target hangs from the source: it must not end up as its own parent
    target = _create(client, "ZZ Cat Destino", account_code="6290", parent_id=source["id"])
    child = _create(client, "ZZ Cat Origen Hija", parent_id=source["id"])
    income = _create(client, "ZZ Cat Origen Ingreso", kind="income")

    account = _account(client, "ZZ Cat Banco Fusión")
    txs = _import(client, account, [
        "01/05/2047;ZZCAT FUSION UNO;-5,00",
        "02/05/2047;ZZCAT FUSION DOS;-6,00",
        "03/05/2047;ZZCAT FUSION BORRADO;-7,00",
        "04/05/2047;ZZCAT FUSION AJENO;-8,00",
    ])
    for name in ("ZZCAT FUSION UNO", "ZZCAT FUSION DOS", "ZZCAT FUSION BORRADO"):
        _categorize(client, txs[name]["id"], source["id"])
    _categorize(client, txs["ZZCAT FUSION AJENO"]["id"], child["id"])
    deleted_tx = txs["ZZCAT FUSION BORRADO"]["id"]
    assert client.delete(f"/api/banking/transactions/{deleted_tx}").status_code == 200

    rule = client.post("/api/banking/rules", json={
        "pattern": "zzcat fusion patron", "category_id": source["id"],
    })
    assert rule.status_code == 201, rule.text
    expense = client.post("/api/expenses", json={
        "new_supplier_name": "ZZ Cat Proveedor Fusión SL",
        "supplier_invoice_number": "ZZCAT-FUS-1",
        "issue_date": "2047-05-01",
        "subtotal": "10.00", "tax_total": "0", "total": "10.00",
        "category_id": source["id"],
    })
    assert expense.status_code == 201, expense.text
    contact = client.post("/api/contacts", json={
        "kind": "supplier", "legal_name": "ZZ Cat Contacto Fusión",
        "default_category_id": source["id"],
    })
    assert contact.status_code in (200, 201), contact.text
    service = client.post("/api/services", json={
        "code": "ZZCATF", "name": "ZZ Cat Servicio Fusión", "unit_price": "10",
        "category_id": source["id"],
    })
    assert service.status_code == 201, service.text
    # Both JSON keys: the one the panel writes and the legacy write-off one
    # (stored upper-case to prove the comparison is case-insensitive)
    current_rule = client.post("/api/recon/rules", json={
        "name": "ZZ Cat regla fusión", "priority": 901,
        "conditions": {"description_regex": "ZZCAT-NEVER-MATCHES-1"},
        "actions": {"set_category": source["id"], "auto_exclude": False},
    })
    assert current_rule.status_code == 201, current_rule.text
    legacy_rule = client.post("/api/recon/rules", json={
        "name": "ZZ Cat regla fusión antigua", "priority": 902,
        "conditions": {"description_regex": "ZZCAT-NEVER-MATCHES-2"},
        "actions": {"set_category_id": source["id"].upper(), "writeoff_kind": "bank_fee"},
    })
    assert legacy_rule.status_code == 201, legacy_rule.text
    untouched_rule = client.post("/api/recon/rules", json={
        "name": "ZZ Cat regla ajena", "priority": 903,
        "conditions": {"description_regex": "ZZCAT-NEVER-MATCHES-3"},
        "actions": {"set_category": child["id"]},
    })
    assert untouched_rule.status_code == 201, untouched_rule.text
    writeoff = _add_writeoff(business, txs["ZZCAT FUSION UNO"]["id"], source["id"])

    expected_moved = {
        "transactions": 2, "rules": 1, "expenses": 1, "contacts": 1,
        "services": 1, "recon_rules": 2, "reconciliations": 1,
    }
    assert _usage(client, source["id"])["usage"] == {**expected_moved, "total": 9}

    url = f"/api/catalog/categories/{source['id']}"
    itself = client.delete(url, params={"merge_into": source["id"]})
    assert itself.status_code == 422
    assert itself.json()["detail"] == "No se puede fusionar una categoría consigo misma"

    unknown = client.delete(url, params={"merge_into": str(uuid.uuid4())})
    assert unknown.status_code == 404
    assert unknown.json()["detail"] == "La categoría de destino no existe"

    cross_kind = client.delete(url, params={"merge_into": income["id"]})
    assert cross_kind.status_code == 409
    assert cross_kind.json()["detail"] == (
        "Solo se puede fusionar con una categoría del mismo tipo. Cambia antes el tipo."
    )
    # None of the refusals moved anything
    assert _usage(client, source["id"])["usage"]["total"] == 9

    merged = client.delete(url, params={"merge_into": target["id"]})
    assert merged.status_code == 200, merged.text
    assert merged.json() == {
        "deleted": True, "merged_into": target["id"], "moved": expected_moved,
    }

    assert "ZZ Cat Origen" not in _names(client)
    assert _usage(client, source["id"]) is None
    after = _usage(client, target["id"])
    assert after["usage"] == {**expected_moved, "total": 9}
    # Target keeps its own identity; only its (former) parent goes away
    assert (after["name"], after["kind"], after["account_code"]) == (
        "ZZ Cat Destino", "expense", "6290",
    )
    assert after["parent_id"] is None
    assert _usage(client, child["id"])["parent_id"] == target["id"]

    listed = {
        tx["description"]: tx["category_id"]
        for tx in client.get(
            "/api/banking/transactions", params={"account_id": account, "limit": 500}
        ).json()["items"]
    }
    assert listed == {
        "ZZCAT FUSION UNO": target["id"],
        "ZZCAT FUSION DOS": target["id"],
        "ZZCAT FUSION AJENO": child["id"],     # another category's movement stays put
    }
    assert _tx_category(deleted_tx) == target["id"]  # soft-deleted rows follow too

    moved_rule = next(
        r for r in client.get("/api/banking/rules").json() if r["id"] == rule.json()["id"]
    )
    assert moved_rule["category_id"] == target["id"]
    assert moved_rule["pattern"] == "zzcat fusion patron"
    assert moved_rule["enabled"] is True

    assert client.get(f"/api/expenses/{expense.json()['id']}").json()["category_id"] == target["id"]
    assert client.get(
        f"/api/contacts/{contact.json()['id']}"
    ).json()["default_category_id"] == target["id"]
    services = {s["id"]: s for s in client.get("/api/services").json()}
    assert services[service.json()["id"]]["category_id"] == target["id"]
    assert _writeoff_category(writeoff) == target["id"]

    recon_rules = {r["id"]: r["actions"] for r in client.get("/api/recon/rules").json()}
    assert recon_rules[current_rule.json()["id"]] == {
        "set_category": target["id"], "auto_exclude": False,
    }
    assert recon_rules[legacy_rule.json()["id"]] == {
        "set_category_id": target["id"], "writeoff_kind": "bank_fee",
    }
    assert recon_rules[untouched_rule.json()["id"]] == {"set_category": child["id"]}

    entry = next(e for e in _audit(client, "merge") if e["entity_id"] == source["id"])
    assert entry["before"] == {
        "name": "ZZ Cat Origen", "kind": "expense", "account_code": None,
    }
    assert entry["after"] == {
        "merged_into": target["id"], "target_name": "ZZ Cat Destino", "moved": expected_moved,
    }


# ------------------------------------------------------------ personal org


def test_personal_org_owner_manages_categories(client, personal):
    # Seeded names the merchant dictionary assigns on its own are flagged
    usage = {row["name"]: row for row in client.get("/api/catalog/categories/usage").json()}
    assert usage["Suscripciones"]["builtin"] is True
    assert usage["Suscripciones"]["kind"] == "expense"

    first = _create(client, "ZZ Cat Mascotas")
    assert _usage(client, first["id"])["builtin"] is False
    second = _create(client, "ZZ Cat Veterinario")

    renamed = _put(client, first, name="ZZ Cat Mascotas y más")
    assert renamed.status_code == 200, renamed.text

    account = _account(client, "ZZ Cat Banco Personal")
    txs = _import(client, account, ["01/06/2047;ZZCAT PERSONAL UNO;-5,00"])
    tx_id = txs["ZZCAT PERSONAL UNO"]["id"]
    _categorize(client, tx_id, first["id"])

    assert client.delete(f"/api/catalog/categories/{first['id']}").status_code == 409
    merged = client.delete(
        f"/api/catalog/categories/{first['id']}", params={"merge_into": second["id"]}
    )
    assert merged.status_code == 200, merged.text
    assert merged.json()["moved"] == {**NO_MOVES, "transactions": 1}
    assert _tx_category(tx_id) == second["id"]

    # Renaming a dictionary category is allowed; it just stops being built-in
    vehicle = usage["Vehículo"]
    assert vehicle["builtin"] is True
    plain = _put(client, vehicle, name="Vehiculo")
    assert plain.status_code == 200, plain.text
    assert _usage(client, vehicle["id"])["builtin"] is False

    _categorize(client, tx_id, None)
    assert client.delete(f"/api/catalog/categories/{second['id']}").status_code == 200
    assert not any(name.startswith("ZZ Cat") for name in _names(client))


# ----------------------------------------------------------------- tenancy


def test_category_of_another_organization_is_not_found(client, admin, orgs):
    _login(client)
    _switch(client, orgs["bootstrap"])
    foreign = _create(client, "ZZ Cat Ajena")
    try:
        _switch(client, orgs["business"])
        own = _create(client, "ZZ Cat Propia")

        assert _usage(client, foreign["id"]) is None
        assert _put(client, foreign, name="ZZ Cat Robada").status_code == 404
        assert client.delete(f"/api/catalog/categories/{foreign['id']}").status_code == 404
        as_target = client.delete(
            f"/api/catalog/categories/{own['id']}", params={"merge_into": foreign["id"]}
        )
        assert as_target.status_code == 404
        assert as_target.json()["detail"] == "La categoría de destino no existe"
        as_parent = client.post("/api/catalog/categories", json={
            "name": "ZZ Cat Colgada", "kind": "expense", "parent_id": foreign["id"],
        })
        assert as_parent.status_code == 404
        assert _put(client, own, parent_id=foreign["id"]).status_code == 404

        # The duplicate guard is per organization
        twin = _create(client, "zz cat ajena")
        assert client.delete(f"/api/catalog/categories/{twin['id']}").status_code == 200
        assert client.delete(f"/api/catalog/categories/{own['id']}").status_code == 200
    finally:
        client.cookies.clear()
        _login(client)
        _switch(client, orgs["bootstrap"])

    # Untouched in its own organization, then removed
    mine = next(
        c for c in client.get("/api/catalog/categories").json() if c["id"] == foreign["id"]
    )
    assert mine == foreign
    assert client.delete(f"/api/catalog/categories/{foreign['id']}").status_code == 200


# -------------------------------------------------------------- role guard


def test_readonly_member_reads_but_cannot_write(client, business):
    row = _create(client, "ZZ Cat Solo Lectura")
    other = _create(client, "ZZ Cat Solo Lectura Dos")
    invitation = client.post("/api/orgs/current/invitations", json={
        "email": READONLY["email"], "role": "readonly",
    })
    assert invitation.status_code in (200, 201), invitation.text

    client.cookies.clear()
    accepted = client.post(
        f"/api/orgs/invitations/{invitation.json()['token']}/accept",
        json={"name": "ZZ Cat Lectora", "password": READONLY["password"]},
    )
    assert accepted.status_code == 200, accepted.text
    _login(client, **READONLY)

    assert client.get("/api/catalog/categories").status_code == 200
    assert _usage(client, row["id"])["usage"]["total"] == 0

    assert client.post("/api/catalog/categories", json={
        "name": "ZZ Cat Prohibida", "kind": "expense",
    }).status_code == 403
    assert _put(client, row, name="ZZ Cat Cambiada").status_code == 403
    assert client.delete(f"/api/catalog/categories/{row['id']}").status_code == 403
    assert client.delete(
        f"/api/catalog/categories/{row['id']}", params={"merge_into": other["id"]}
    ).status_code == 403

    client.cookies.clear()
    _login(client)
    _switch(client, business)
    names = _names(client)
    assert {"ZZ Cat Solo Lectura", "ZZ Cat Solo Lectura Dos"} <= names
    assert "ZZ Cat Prohibida" not in names


def test_writes_require_a_session(client, business):
    row = _create(client, "ZZ Cat Anónima")
    client.cookies.clear()
    assert client.get("/api/catalog/categories/usage").status_code == 401
    assert client.delete(f"/api/catalog/categories/{row['id']}").status_code == 401


# ------------------------------------------------------------- concurrency


def _race(org_id, *calls):
    """Run catalog handlers at the same time, each on its own session, the way
    two requests would. Returns "ok" or the conflict detail per call."""
    from sqlalchemy import select

    from app.core.errors import ConflictError
    from app.db.models.users import User
    from app.db.session import async_session
    from app.db.tenancy import tenant_context

    async def _one(call, user):
        async with async_session() as db:
            try:
                await call(db, user)
            except ConflictError as exc:
                return exc.detail
        return "ok"

    async def _go():
        async with async_session() as db:
            user = (await db.execute(
                select(User).where(User.email == ADMIN_EMAIL)
            )).scalar_one()
        with tenant_context(uuid.UUID(org_id)):
            return await asyncio.gather(*(_one(call, user) for call in calls))

    return asyncio.run(_go())


def test_concurrent_creates_store_the_name_once(client, business):
    from app.db.models.catalog import CategoryKind
    from app.modules.catalog import router as catalog

    async def create(db, user):
        body = catalog.CategoryIn(name="ZZ Cat Carrera", kind=CategoryKind.expense)
        await catalog.create_category(body=body, user=user, db=db)

    results = _race(business, create, create)
    assert sorted(results) == ["Ya existe una categoría llamada «ZZ Cat Carrera»", "ok"]
    names = [c["name"] for c in client.get("/api/catalog/categories").json()]
    assert names.count("ZZ Cat Carrera") == 1


def test_concurrent_renames_to_the_same_name(client, business):
    from app.db.models.catalog import CategoryKind
    from app.modules.catalog import router as catalog

    one = _create(client, "ZZ Cat Carrera Uno")
    two = _create(client, "ZZ Cat Carrera Dos")

    def rename(row):
        async def call(db, user):
            body = catalog.CategoryIn(name="ZZ Cat Carrera Meta", kind=CategoryKind.expense)
            await catalog.update_category(
                category_id=uuid.UUID(row["id"]), body=body, user=user, db=db
            )
        return call

    results = _race(business, rename(one), rename(two))
    assert sorted(results) == ["Ya existe una categoría llamada «ZZ Cat Carrera Meta»", "ok"]
    names = [c["name"] for c in client.get("/api/catalog/categories").json()]
    assert names.count("ZZ Cat Carrera Meta") == 1


def _lock_timeout(code=1205, message="Lock wait timeout exceeded; try restarting transaction"):
    from sqlalchemy.exc import OperationalError

    async def _raise(*args, **kwargs):
        raise OperationalError("UPDATE bank_transactions", {}, Exception(code, message))

    return _raise


def test_lock_wait_timeout_is_a_retryable_conflict(client, business, monkeypatch):
    """The post-import categorizer can hold locks on a category's movements for
    longer than MySQL waits: that is a 409 to retry, never a 500."""
    from sqlalchemy.exc import OperationalError

    row = _create(client, "ZZ Cat Ocupada")
    busy = "Las categorías se están modificando ahora mismo; vuelve a intentarlo"

    with monkeypatch.context() as patch:
        patch.setattr("app.modules.catalog.router.audit", _lock_timeout())
        deleted = client.delete(f"/api/catalog/categories/{row['id']}")
        assert deleted.status_code == 409, deleted.text
        assert deleted.json()["detail"] == busy
        created = client.post(
            "/api/catalog/categories", json={"name": "ZZ Cat Ocupada Dos", "kind": "expense"}
        )
        assert created.status_code == 409, created.text
        assert created.json()["detail"] == busy
        assert _put(client, row, name="ZZ Cat Ocupada Tres").status_code == 409

    # Nothing was half-applied
    names = _names(client)
    assert "ZZ Cat Ocupada" in names
    assert not {"ZZ Cat Ocupada Dos", "ZZ Cat Ocupada Tres"} & names

    # Any other database failure is not disguised as a conflict
    with monkeypatch.context() as patch:
        patch.setattr(
            "app.modules.catalog.router.audit", _lock_timeout(2013, "Lost connection")
        )
        with pytest.raises(OperationalError):
            client.delete(f"/api/catalog/categories/{row['id']}")
    assert "ZZ Cat Ocupada" in _names(client)


def test_category_deleted_during_the_ai_pass_is_skipped(client, business, monkeypatch):
    """A category removed while the AI answers must not be assigned from the
    stale name map: that breaks the foreign key and loses the whole pass."""
    gone = _create(client, "ZZ Cat Fugaz")
    kept = _create(client, "ZZ Cat Estable")
    account = _account(client, "ZZ Cat Banco Fugaz")
    txs = _import(client, account, [
        "01/05/2047;ZZCAT FUGAZ UNO;-5,00",
        "02/05/2047;ZZCAT FUGAZ DOS;-6,00",
    ])

    async def fake_ai(db, items, categories):
        from sqlalchemy import delete

        from app.db.models.catalog import Category

        # Stands for the delete another request commits in the meantime
        await db.execute(
            delete(Category).where(Category.id == uuid.UUID(gone["id"]))
            .execution_options(synchronize_session=False)
        )
        by_description = {item["description"]: item["i"] for item in items}
        return {
            by_description["ZZCAT FUGAZ UNO"]: "ZZ Cat Fugaz",
            by_description["ZZCAT FUGAZ DOS"]: "ZZ Cat Estable",
        }

    async def no_budget_check(db):
        return None

    monkeypatch.setattr("app.modules.banking.categorize.ai_categorize", fake_ai)
    monkeypatch.setattr("app.modules.ai.extractor.check_budget", no_budget_check)

    result = client.post("/api/banking/transactions/auto-categorize", json={
        "account_id": account, "use_ai": True, "ai_limit": 300,
    })
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["ai_error"] is None
    assert body["categorized_ai"] == 1
    assert body["remaining"] == 1
    assert _tx_category(txs["ZZCAT FUGAZ UNO"]["id"]) is None
    assert _tx_category(txs["ZZCAT FUGAZ DOS"]["id"]) == kept["id"]
    assert "ZZ Cat Fugaz" not in _names(client)


# ------------------------------------------------------------------- seeds


def test_restart_does_not_bring_deleted_defaults_back(client, admin, orgs):
    """Per-boot seeding must not read "no categories" as "never seeded"."""
    from app.seeds import run_seeds

    _login(client)
    created = client.post("/api/orgs", json={"name": "ZZ Cat Sin Categorías", "kind": "personal"})
    assert created.status_code == 201, created.text
    org_id = created.json()["id"]
    try:
        _switch(client, org_id)
        defaults = client.get("/api/catalog/categories").json()
        assert defaults, "a new organization still gets the default list"
        for row in defaults:
            deleted = client.delete(f"/api/catalog/categories/{row['id']}")
            assert deleted.status_code == 200, deleted.text
        assert client.get("/api/catalog/categories").json() == []

        asyncio.run(run_seeds())

        assert client.get("/api/catalog/categories").json() == []
    finally:
        _switch(client, orgs["bootstrap"])
        client.delete(f"/api/orgs/{org_id}")
        _switch(client, orgs["bootstrap"])


# --------------------------------------------------------------------- MCP


def test_mcp_catalog_list_keeps_its_shape(client, admin, orgs):
    _login(client)
    _switch(client, orgs["bootstrap"])
    payload = client.post(
        "/api/mcp",
        json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {
                "name": "cubebooks_catalog_list", "arguments": {"kind": "categories"},
            },
        },
        headers={"Authorization": f"Bearer {DEV_TOKEN}"},
    ).json()["result"]
    assert payload["isError"] is False, payload
    rows = json.loads(payload["content"][0]["text"])
    assert rows
    # The tool serializes the ORM rows `list_categories` returns, so it carries
    # the table's columns: the catalog fields plus tenant and timestamps, and
    # none of the management-screen extras.
    assert {frozenset(row) for row in rows} == {
        frozenset(CATEGORY_KEYS | {"organization_id", "created_at", "updated_at"})
    }
    rest = client.get("/api/catalog/categories").json()
    assert [row["name"] for row in rows] == [row["name"] for row in rest]


def test_session_is_left_on_the_bootstrap_org(client, admin, orgs):
    me = client.get("/api/auth/me").json()
    assert me["email"] == ADMIN_EMAIL
    assert me["active_organization_id"] == orgs["bootstrap"]
    assert not any(name.startswith("ZZ Cat") for name in _names(client))
