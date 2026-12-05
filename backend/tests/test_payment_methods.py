"""Payment-method catalog: seeded defaults, CRUD, archive + active filter,
per-org name uniqueness (409) and single-default semantics; a second
organization gets its own seeded set with zero leakage from the first."""

import uuid

ADMIN = {"email": "admin@example.com", "password": "test-password-123"}

# name -> (kind, is_default) as installed by seed_organization
SEEDED = {
    "Transferencia bancaria": ("transfer", True),
    "Tarjeta": ("card", False),
    "Domiciliación bancaria": ("direct_debit", False),
    "PayPal": ("paypal", False),
    "Efectivo": ("cash", False),
}


def _login_admin(client):
    response = client.post("/api/auth/login", json=ADMIN)
    assert response.status_code == 200, response.text


def _methods(client, **params):
    response = client.get("/api/catalog/payment-methods", params=params or None)
    assert response.status_code == 200, response.text
    return response.json()


def _by_name(listing, name):
    return next(m for m in listing if m["name"] == name)


def _set_default(client, method):
    """PUT the row back unchanged except is_default=True."""
    response = client.put(f"/api/catalog/payment-methods/{method['id']}", json={
        "name": method["name"], "kind": method["kind"],
        "instructions": method["instructions"], "is_default": True,
        "active": method["active"],
    })
    assert response.status_code == 200, response.text
    return response.json()


def test_seeded_methods_present(client, admin):
    listing = _methods(client)
    for name, (kind, is_default) in SEEDED.items():
        row = _by_name(listing, name)
        assert row["kind"] == kind
        assert row["is_default"] is is_default
        assert row["active"] is True

    # Exactly one default, and the (is_default desc, name) ordering puts it first
    defaults = [m for m in listing if m["is_default"]]
    assert [m["name"] for m in defaults] == ["Transferencia bancaria"]
    assert listing[0]["name"] == "Transferencia bancaria"


def test_payment_method_crud(client, admin):
    created = client.post("/api/catalog/payment-methods", json={
        "name": "Bizum", "instructions": "Enviar al +376 000 000",
    })
    assert created.status_code == 201, created.text
    method = created.json()
    assert method["kind"] == "other"  # default kind
    assert method["instructions"] == "Enviar al +376 000 000"
    assert method["is_default"] is False
    assert method["active"] is True

    # Listed, ordered by (is_default desc, name)
    listing = _methods(client)
    assert method["id"] in [m["id"] for m in listing]
    expected = sorted(listing, key=lambda m: (not m["is_default"], m["name"]))
    assert [m["id"] for m in listing] == [m["id"] for m in expected]

    # Update persists every field
    updated = client.put(f"/api/catalog/payment-methods/{method['id']}", json={
        "name": "Bizum empresa", "kind": "transfer",
        "instructions": None, "is_default": False, "active": True,
    })
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "Bizum empresa"
    assert updated.json()["kind"] == "transfer"
    assert updated.json()["instructions"] is None
    assert _by_name(_methods(client), "Bizum empresa")["id"] == method["id"]

    # Unknown ids -> 404
    missing = client.put(f"/api/catalog/payment-methods/{uuid.uuid4()}", json={"name": "Nada"})
    assert missing.status_code == 404
    assert client.post(f"/api/catalog/payment-methods/{uuid.uuid4()}/archive").status_code == 404


def test_duplicate_name_conflict(client, admin):
    # Duplicate of a seeded method on create
    dup = client.post("/api/catalog/payment-methods", json={"name": "Tarjeta"})
    assert dup.status_code == 409, dup.text

    # Renaming onto an existing name via update
    mine = client.post("/api/catalog/payment-methods", json={"name": "Cheque nominativo"})
    assert mine.status_code == 201, mine.text
    collide = client.put(f"/api/catalog/payment-methods/{mine.json()['id']}", json={
        "name": "PayPal",
    })
    assert collide.status_code == 409, collide.text

    # Keeping its own name is not a conflict
    keep = client.put(f"/api/catalog/payment-methods/{mine.json()['id']}", json={
        "name": "Cheque nominativo", "kind": "other",
    })
    assert keep.status_code == 200, keep.text


def test_default_uniqueness(client, admin):
    # A new default on create clears the previous one (seeded transfer)
    created = client.post("/api/catalog/payment-methods", json={
        "name": "Pagaré", "kind": "other", "is_default": True,
    })
    assert created.status_code == 201, created.text
    assert created.json()["is_default"] is True
    listing = _methods(client)
    assert [m["name"] for m in listing if m["is_default"]] == ["Pagaré"]
    assert _by_name(listing, "Transferencia bancaria")["is_default"] is False

    # Moving the flag via update clears it from the rest too
    moved = _set_default(client, _by_name(listing, "Efectivo"))
    assert moved["is_default"] is True
    listing = _methods(client)
    assert [m["name"] for m in listing if m["is_default"]] == ["Efectivo"]

    # Restore the seeded default so later tests see a sane state
    _set_default(client, _by_name(listing, "Transferencia bancaria"))
    listing = _methods(client)
    assert [m["name"] for m in listing if m["is_default"]] == ["Transferencia bancaria"]


def test_archive_and_active_filter(client, admin):
    method = client.post("/api/catalog/payment-methods", json={"name": "Contra reembolso"})
    assert method.status_code == 201, method.text
    method = method.json()

    archived = client.post(f"/api/catalog/payment-methods/{method['id']}/archive")
    assert archived.status_code == 200, archived.text
    assert archived.json()["active"] is False

    # ?active=true|false filters; omitted returns everything
    active_ids = [m["id"] for m in _methods(client, active=True)]
    assert method["id"] not in active_ids
    inactive_ids = [m["id"] for m in _methods(client, active=False)]
    assert method["id"] in inactive_ids
    all_ids = [m["id"] for m in _methods(client)]
    assert method["id"] in all_ids and set(active_ids) <= set(all_ids)


def test_second_org_gets_own_seeds_and_no_leakage(client, admin):
    _login_admin(client)
    original = next(o for o in client.get("/api/orgs").json() if o["is_active"])["id"]

    custom = client.post("/api/catalog/payment-methods", json={
        "name": "Método privado bootstrap", "kind": "other",
    })
    assert custom.status_code == 201, custom.text
    custom = custom.json()
    bootstrap_ids = {m["id"] for m in _methods(client)}

    try:
        created = client.post("/api/orgs", json={"name": "Pagos Segunda Org SL"})
        assert created.status_code == 201, created.text

        # The new (now active) org has its OWN seeded copies...
        listing = _methods(client)
        names = {m["name"] for m in listing}
        assert set(SEEDED) <= names
        assert [m["name"] for m in listing if m["is_default"]] == ["Transferencia bancaria"]
        assert bootstrap_ids.isdisjoint({m["id"] for m in listing})

        # ...and none of the first org's custom rows
        assert "Método privado bootstrap" not in names

        # Uniqueness is per organization: the same name is free here
        twin = client.post("/api/catalog/payment-methods", json={
            "name": "Método privado bootstrap",
        })
        assert twin.status_code == 201, twin.text
        assert twin.json()["id"] != custom["id"]
    finally:
        # Leave the shared session on the bootstrap org for later test modules
        switched = client.post(f"/api/orgs/{original}/switch")
        assert switched.status_code == 200, switched.text

    # Back home: our custom method is intact and org 2's twin stayed there
    listing = _methods(client)
    twins = [m for m in listing if m["name"] == "Método privado bootstrap"]
    assert [m["id"] for m in twins] == [custom["id"]]
