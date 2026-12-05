"""Platform admin panel (/admin, superadmin only): bootstrap superadmin flag,
guards for regular users, org-less account creation with a one-time generated
password, the onboarding flow (login without memberships -> /auth/me shows no
organizations -> create the first one), superadmin-driven organization
provisioning with an assigned owner, and the deactivate-self guard."""

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "test-password-123"

REGULAR = {"email": "admin-panel-regular@example.com", "password": "regular-pass-123"}
ORGLESS_EMAIL = "admin-panel-orgless@example.com"
OWNER = {"email": "admin-panel-owner@example.com", "password": "owner-pass-1234"}

FIRST_ORG_NAME = "Orgless First SL"
PROVISIONED_ORG_NAME = "Provisioned SL"

# Cross-test state within this module (tests run in file order).
_state: dict = {}


def _login(client, email, password):
    response = client.post("/api/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return response.json()


def _me(client):
    response = client.get("/api/auth/me")
    assert response.status_code == 200, response.text
    return response.json()


def test_bootstrap_admin_is_superadmin(client, admin):
    _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    me = _me(client)
    assert me["is_superadmin"] is True
    assert me["organizations"], "bootstrap admin belongs to the default org"
    assert me["active_organization_id"] is not None
    _state["admin_active_org"] = me["active_organization_id"]

    # The admin surface answers for the superadmin
    listing = client.get("/api/admin/users")
    assert listing.status_code == 200, listing.text
    entry = next(u for u in listing.json() if u["email"] == ADMIN_EMAIL)
    assert entry["is_superadmin"] is True
    assert any(o["role"] == "admin" for o in entry["organizations"])
    orgs = client.get("/api/admin/organizations")
    assert orgs.status_code == 200, orgs.text
    assert any(o["id"] == me["active_organization_id"] for o in orgs.json())


def test_non_superadmin_gets_403_on_admin_surface(client, admin):
    _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    # Create the regular user org-less via the admin surface so the shared
    # bootstrap organization keeps a single admin — adding one through
    # POST /api/users would join the bootstrap org and break test_orgs'
    # last-admin protection assumption.
    created = client.post("/api/admin/users", json={
        "email": REGULAR["email"], "name": "Regular",
        "password": REGULAR["password"],
    })
    assert created.status_code == 201, created.text
    _state["regular_id"] = created.json()["id"]

    # Even an org admin is NOT a platform superadmin
    _login(client, **REGULAR)
    assert _me(client)["is_superadmin"] is False
    for method, path, body in [
        ("get", "/api/admin/users", None),
        ("post", "/api/admin/users", {"email": "x@example.com", "name": "X"}),
        ("patch", f"/api/admin/users/{_state['regular_id']}", {"name": "Nope"}),
        ("get", "/api/admin/organizations", None),
        ("post", "/api/admin/organizations",
         {"name": "Nope SL", "kind": "business",
          "owner_user_id": _state["regular_id"]}),
    ]:
        response = getattr(client, method)(path, json=body) if body is not None \
            else getattr(client, method)(path)
        assert response.status_code == 403, f"{method} {path}: {response.text}"
        assert response.json()["detail"] == "Solo superadministradores"


def test_admin_creates_orgless_user_with_generated_password(client, admin):
    _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    created = client.post("/api/admin/users", json={
        "email": ORGLESS_EMAIL, "name": "Orgless",
    })
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["organizations"] == []
    assert body["is_superadmin"] is False
    password = body["generated_password"]
    assert isinstance(password, str) and len(password) >= 8
    _state["orgless_id"] = body["id"]
    _state["orgless_password"] = password

    # Duplicate email conflicts
    duplicate = client.post("/api/admin/users", json={
        "email": ORGLESS_EMAIL, "name": "Duplicate",
    })
    assert duplicate.status_code == 409, duplicate.text


def test_orgless_user_login_onboarding_and_first_org(client, admin):
    _login(client, ORGLESS_EMAIL, _state["orgless_password"])

    # /auth/me works without any membership (no 403) — onboarding state
    me = _me(client)
    assert me["is_superadmin"] is False
    assert me["organizations"] == []
    assert me["active_organization_id"] is None
    assert me["active_organization_kind"] is None

    # ...and so does the org listing (empty)
    orgs = client.get("/api/orgs")
    assert orgs.status_code == 200, orgs.text
    assert orgs.json() == []

    # Business endpoints still require a membership
    invoices = client.get("/api/invoices")
    assert invoices.status_code == 403, invoices.text
    assert invoices.json()["detail"] == "No organization membership"

    # The admin surface is also forbidden: org-less but not superadmin
    assert client.get("/api/admin/users").status_code == 403

    # Creating the first organization works with no prior tenant context
    created = client.post("/api/orgs", json={
        "name": FIRST_ORG_NAME, "kind": "business",
    })
    assert created.status_code == 201, created.text
    org = created.json()
    assert org["role"] == "admin" and org["is_active"] is True

    me = _me(client)
    assert [o["name"] for o in me["organizations"]] == [FIRST_ORG_NAME]
    assert me["active_organization_id"] == org["id"]
    assert me["active_organization_kind"] == "business"

    # Business endpoints open up and the org got its seeded defaults
    assert client.get("/api/invoices").status_code == 200
    taxes = client.get("/api/catalog/taxes")
    assert taxes.status_code == 200, taxes.text
    assert any(t["name"].startswith("IGI general") for t in taxes.json())


def test_admin_provisions_org_for_owner_who_can_switch(client, admin):
    _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    created = client.post("/api/admin/users", json={
        "email": OWNER["email"], "name": "Owner", "password": OWNER["password"],
    })
    assert created.status_code == 201, created.text
    assert created.json()["generated_password"] is None  # only set when generated
    owner_id = created.json()["id"]

    # Unknown owner is rejected
    missing = client.post("/api/admin/organizations", json={
        "name": "Ghost SL", "kind": "business",
        "owner_user_id": "00000000-0000-0000-0000-000000000000",
    })
    assert missing.status_code == 404, missing.text

    provisioned = client.post("/api/admin/organizations", json={
        "name": PROVISIONED_ORG_NAME, "kind": "business", "owner_user_id": owner_id,
    })
    assert provisioned.status_code == 201, provisioned.text
    org = provisioned.json()
    assert org["members"] == 1
    listing = client.get("/api/admin/organizations").json()
    assert any(o["id"] == org["id"] and o["members"] == 1 for o in listing)

    # The owner logs in already pointed at the new org (active was null)...
    _login(client, **OWNER)
    me = _me(client)
    assert me["active_organization_id"] == org["id"]
    assert [o["name"] for o in me["organizations"]] == [PROVISIONED_ORG_NAME]
    assert me["organizations"][0]["role"] == "admin"

    # ...can (re)switch into it and use business endpoints (defaults seeded)
    switched = client.post(f"/api/orgs/{org['id']}/switch")
    assert switched.status_code == 200, switched.text
    assert client.get("/api/invoices").status_code == 200
    taxes = client.get("/api/catalog/taxes").json()
    assert any(t["name"].startswith("IGI general") for t in taxes)


def test_admin_user_updates_and_deactivate_self_guard(client, admin):
    _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    admin_id = _me(client)["id"]

    # Cannot deactivate your own account
    suicide = client.patch(f"/api/admin/users/{admin_id}", json={"is_active": False})
    assert suicide.status_code == 422, suicide.text

    # Unknown user
    missing = client.patch("/api/admin/users/00000000-0000-0000-0000-000000000000",
                           json={"name": "Ghost"})
    assert missing.status_code == 404, missing.text

    # Deactivating someone else blocks their login; reactivation restores it
    off = client.patch(f"/api/admin/users/{_state['regular_id']}",
                       json={"is_active": False})
    assert off.status_code == 200 and off.json()["is_active"] is False
    denied = client.post("/api/auth/login", json=REGULAR)
    assert denied.status_code == 401
    on = client.patch(f"/api/admin/users/{_state['regular_id']}",
                      json={"is_active": True})
    assert on.status_code == 200 and on.json()["is_active"] is True

    # Password reset from the panel: the new password works, memberships shown
    reset = client.patch(f"/api/admin/users/{_state['orgless_id']}",
                         json={"password": "rotated-pass-123", "name": "Orgless v2"})
    assert reset.status_code == 200, reset.text
    assert reset.json()["name"] == "Orgless v2"
    assert [o["name"] for o in reset.json()["organizations"]] == [FIRST_ORG_NAME]
    _login(client, ORGLESS_EMAIL, "rotated-pass-123")

    # /admin/users reflects org-memberships per user
    _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    users = {u["email"]: u for u in client.get("/api/admin/users").json()}
    assert [o["name"] for o in users[ORGLESS_EMAIL]["organizations"]] == [FIRST_ORG_NAME]
    assert [o["name"] for o in users[OWNER["email"]]["organizations"]] == [PROVISIONED_ORG_NAME]


def test_leave_session_as_bootstrap_admin(client, admin):
    """Later test files expect the shared client logged in as the bootstrap
    admin with their original active organization."""
    _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    me = _me(client)
    if me["active_organization_id"] != _state["admin_active_org"]:
        switched = client.post(f"/api/orgs/{_state['admin_active_org']}/switch")
        assert switched.status_code == 200, switched.text
    assert _me(client)["active_organization_id"] == _state["admin_active_org"]
