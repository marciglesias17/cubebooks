"""Learned categorization rules: creation from a manual categorization,
retroactive application, precedence over the built-in merchant dictionary,
and the management endpoints.

Uses a dedicated bank account and far-off dates (2032) so assertions stay
isolated from movements created by other test modules sharing the
session-scoped database.
"""

import io

import pytest


@pytest.fixture(scope="module")
def rules_account(client, admin):
    return client.post("/api/banking/accounts", json={
        "name": "Banco Reglas", "currency": "EUR",
    }).json()


@pytest.fixture(autouse=True, scope="module")
def _cleanup_rules(client, admin):
    """Delete every rule this module created: the suite shares one database and
    an enabled leftover (e.g. "netflix" pointing at a deliberately wrong
    category) would leak into any later module that auto-categorizes."""
    yield
    for rule in client.get("/api/banking/rules").json():
        client.delete(f"/api/banking/rules/{rule['id']}")


def _import(client, account_id, rows):
    profiles = client.get("/api/banking/profiles").json()
    generic = next(p for p in profiles if p["name"].startswith("Genérico"))
    csv_content = ("Fecha;Concepto;Importe\n" + "\n".join(rows) + "\n").encode()
    result = client.post(
        f"/api/banking/accounts/{account_id}/import",
        params={"profile_id": generic["id"]},
        files={"file": (f"rules-{len(rows)}.csv", io.BytesIO(csv_content), "text/csv")},
    )
    assert result.status_code == 200, result.text
    return result.json()


def _txs(client, account_id):
    return client.get(
        "/api/banking/transactions", params={"account_id": account_id, "limit": 500}
    ).json()["items"]


def test_rule_create_applies_to_existing_and_future(client, admin, rules_account):
    account_id = rules_account["id"]
    _import(client, account_id, [
        "01/02/2032;PAGO ACME TOOLING SL REF 1;-15,00",
        "01/03/2032;PAGO ACME TOOLING SL REF 2;-15,00",
    ])
    categories = client.get("/api/catalog/categories", params={"kind": "expense"}).json()
    category = categories[0]

    # Preview counts the two existing uncategorized matches (normalized input)
    preview = client.get("/api/banking/rules/preview", params={"pattern": "ACME Tóoling"})
    assert preview.status_code == 200
    # accent-normalized "acme tooling" must be what gets matched
    assert client.get(
        "/api/banking/rules/preview", params={"pattern": "acme tooling"}
    ).json()["matches"] == 2

    created = client.post("/api/banking/rules", json={
        "pattern": "ACME Tooling", "category_id": category["id"], "apply_existing": True,
    })
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["pattern"] == "acme tooling"          # stored normalized
    assert body["applied_existing"] == 2
    assert body["category_name"] == category["name"]

    for tx in _txs(client, account_id):
        assert tx["category_id"] == category["id"]

    # A future statement import + auto-categorize picks the rule up (no AI)
    _import(client, account_id, ["01/04/2032;PAGO ACME TOOLING SL REF 3;-15,00"])
    result = client.post("/api/banking/transactions/auto-categorize", json={
        "account_id": account_id, "use_ai": False,
    })
    assert result.status_code == 200, result.text
    assert result.json()["categorized_org_rules"] == 1
    assert all(tx["category_id"] == category["id"] for tx in _txs(client, account_id))

    # The rule accounted for the movements it categorized
    rules = client.get("/api/banking/rules").json()
    rule = next(r for r in rules if r["pattern"] == "acme tooling")
    assert rule["hits"] == 3


def test_org_rule_wins_over_builtin_dictionary(client, admin, rules_account):
    account_id = rules_account["id"]
    categories = client.get("/api/catalog/categories", params={"kind": "expense"}).json()
    # A category that is NOT what the dictionary would pick for "netflix"
    other = next(c for c in categories if c["name"] != "Suscripciones")

    created = client.post("/api/banking/rules", json={
        "pattern": "netflix", "category_id": other["id"],
    })
    assert created.status_code == 201, created.text

    _import(client, account_id, ["05/05/2032;NETFLIX.COM CARGO MENSUAL;-12,99"])
    result = client.post("/api/banking/transactions/auto-categorize", json={
        "account_id": account_id, "use_ai": False,
    })
    assert result.json()["categorized_org_rules"] >= 1
    tx = next(t for t in _txs(client, account_id) if "NETFLIX" in (t["description"] or ""))
    assert tx["category_id"] == other["id"]


def test_pattern_matching_semantics():
    """The shared matcher: per-field (no cross-boundary hits), accent-stripped,
    and literal — LIKE wildcards have no meaning."""
    from app.modules.banking.categorize import pattern_matches

    # Multi-word pattern must not straddle counterparty/description boundary
    assert not pattern_matches("banc sabadell", "TRANSF EL BANC", "SABADELL TALLERS SL")
    assert pattern_matches("banc sabadell", "BANC SABADELL SA", "TRANSFERENCIA")
    # Accents are stripped on both sides
    assert pattern_matches("telefonica", "Telefónica Móviles", None)
    # _ and % are literal characters, not wildcards
    assert pattern_matches("aws_emea", None, "CARGO AWS_EMEA 42")
    assert not pattern_matches("aws_emea", None, "CARGO AWS-EMEA 42")


def test_preview_is_literal_and_accent_insensitive(client, admin, rules_account):
    account_id = rules_account["id"]
    _import(client, account_id, [
        "01/06/2032;CARGO AWS_EMEA FACTURA;-30,00",
        "02/06/2032;CARGO AWS-EMEA FACTURA;-31,00",
        "03/06/2032;TELEFÓNICA MÓVIL JUNIO;-20,00",
    ])
    # "_" must not act as a single-char wildcard: only the literal row matches
    assert client.get(
        "/api/banking/rules/preview", params={"pattern": "aws_emea"}
    ).json()["matches"] == 1
    # Accented movements match their accent-stripped pattern
    assert client.get(
        "/api/banking/rules/preview", params={"pattern": "telefonica movil"}
    ).json()["matches"] == 1


def test_rule_recategorizes_wrongly_categorized(client, admin, rules_account):
    account_id = rules_account["id"]
    _import(client, account_id, [
        "01/07/2032;FIGMA MONTHLY RENEWAL A;-15,00",
        "02/07/2032;FIGMA MONTHLY RENEWAL B;-15,00",
    ])
    categories = client.get("/api/catalog/categories", params={"kind": "expense"}).json()
    wrong, right = categories[0], categories[1]

    txs = [t for t in _txs(client, account_id) if "FIGMA" in (t["description"] or "")]
    # One movement mis-filed (as the AI would), one left uncategorized
    misfiled = client.patch(
        f"/api/banking/transactions/{txs[0]['id']}", json={"category_id": wrong["id"]}
    )
    assert misfiled.status_code == 200

    preview = client.get("/api/banking/rules/preview", params={
        "pattern": "figma monthly", "category_id": right["id"],
    }).json()
    assert preview == {"matches": 1, "recategorizable": 1}

    # Without the opt-in, the mis-filed movement is untouched
    created = client.post("/api/banking/rules", json={
        "pattern": "figma monthly", "category_id": right["id"], "apply_existing": True,
    })
    assert created.status_code == 201
    assert created.json()["applied_existing"] == 1
    assert created.json()["applied_recategorized"] == 0
    by_id = {t["id"]: t for t in _txs(client, account_id)}
    assert by_id[txs[0]["id"]]["category_id"] == wrong["id"]
    assert by_id[txs[1]["id"]]["category_id"] == right["id"]

    # With the opt-in, it moves to the rule's category
    retaught = client.post("/api/banking/rules", json={
        "pattern": "figma monthly", "category_id": right["id"], "apply_categorized": True,
    })
    assert retaught.status_code == 201
    assert retaught.json()["applied_recategorized"] == 1
    by_id = {t["id"]: t for t in _txs(client, account_id)}
    assert by_id[txs[0]["id"]]["category_id"] == right["id"]


def test_rule_reteach_update_and_delete(client, admin, rules_account):
    categories = client.get("/api/catalog/categories", params={"kind": "expense"}).json()
    first, second = categories[0], categories[1]

    created = client.post("/api/banking/rules", json={
        "pattern": "gimnas vertical", "category_id": first["id"],
    })
    assert created.status_code == 201
    rule_id = created.json()["id"]

    # Re-creating the same pattern re-teaches (updates category), no duplicate
    again = client.post("/api/banking/rules", json={
        "pattern": "Gimnás Vertical", "category_id": second["id"],
    })
    assert again.status_code == 201
    assert again.json()["id"] == rule_id
    assert again.json()["category_id"] == second["id"]

    # Too-short patterns are rejected
    short = client.post("/api/banking/rules", json={
        "pattern": "ab", "category_id": first["id"],
    })
    assert short.status_code == 422

    patched = client.patch(f"/api/banking/rules/{rule_id}", json={"enabled": False})
    assert patched.status_code == 200
    assert patched.json()["enabled"] is False

    deleted = client.delete(f"/api/banking/rules/{rule_id}")
    assert deleted.status_code == 200
    assert rule_id not in {r["id"] for r in client.get("/api/banking/rules").json()}
