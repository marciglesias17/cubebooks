"""Personal organizations: `kind` exposed through /orgs and /auth/me,
kind-branched seeding (spending categories, card-first payment methods, NO
taxes/series/chart) and module gating — business-only routers answer 403 in a
personal organization while the expense-tracking surface stays available."""

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "test-password-123"

PERSONAL_ORG_NAME = "Finanzas Personales"
FORBIDDEN_MESSAGE = "Módulo no disponible en organizaciones personales"

# Router-level guarded modules (one representative GET per router)
BUSINESS_ONLY_URLS = [
    "/api/invoices",
    "/api/quotes",
    "/api/services",
    "/api/recurring-invoices",
    "/api/payroll/employees",
    "/api/accounting/journal",
]

# Expense-tracking surface that must keep working for personal organizations
PERSONAL_ALLOWED_URLS = [
    "/api/expenses",
    "/api/banking/accounts",
    "/api/catalog/categories",
    "/api/catalog/payment-methods",
    "/api/contacts",
]


def _login(client, email=ADMIN_EMAIL, password=ADMIN_PASSWORD):
    response = client.post("/api/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return response.json()


def _my_orgs(client):
    response = client.get("/api/orgs")
    assert response.status_code == 200, response.text
    return response.json()


def _org_by_name(client, name):
    return next(o for o in _my_orgs(client) if o["name"] == name)


def _bootstrap_org(client):
    """The seeded default organization (first membership, kind=business)."""
    return _my_orgs(client)[0]


def _switch(client, org_id):
    response = client.post(f"/api/orgs/{org_id}/switch")
    assert response.status_code == 200, response.text


def test_create_personal_org_kind_in_api(client, admin):
    _login(client)
    bootstrap = _bootstrap_org(client)
    assert bootstrap["kind"] == "business"  # seeded default org

    created = client.post("/api/orgs", json={
        "name": PERSONAL_ORG_NAME, "kind": "personal",
    })
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["kind"] == "personal"
    assert body["role"] == "admin"
    assert body["is_active"] is True

    # /orgs listing carries kind for every membership
    orgs = _my_orgs(client)
    assert _org_by_name(client, PERSONAL_ORG_NAME)["kind"] == "personal"
    assert all("kind" in o for o in orgs)

    # /auth/me: kind on each organization entry + the active org's kind
    me = client.get("/api/auth/me")
    assert me.status_code == 200, me.text
    data = me.json()
    by_name = {o["name"]: o for o in data["organizations"]}
    assert by_name[PERSONAL_ORG_NAME]["kind"] == "personal"
    assert data["active_organization_id"] == body["id"]
    assert data["active_organization_kind"] == "personal"

    _switch(client, bootstrap["id"])


def test_create_org_defaults_to_business_kind(client, admin):
    _login(client)
    bootstrap = _bootstrap_org(client)

    created = client.post("/api/orgs", json={"name": "Empresa Sin Kind"})
    assert created.status_code == 201, created.text
    assert created.json()["kind"] == "business"

    me = client.get("/api/auth/me").json()
    assert me["active_organization_kind"] == "business"

    # Business kind → full seed (taxes present), no gating anywhere
    taxes = client.get("/api/catalog/taxes")
    assert taxes.status_code == 200 and len(taxes.json()) > 0
    for url in BUSINESS_ONLY_URLS:
        assert client.get(url).status_code == 200, url

    _switch(client, bootstrap["id"])


def test_personal_org_seed_set(client, admin):
    _login(client)
    bootstrap = _bootstrap_org(client)
    _switch(client, _org_by_name(client, PERSONAL_ORG_NAME)["id"])

    categories = client.get("/api/catalog/categories")
    assert categories.status_code == 200, categories.text
    names = {c["name"] for c in categories.json()}
    assert {"Supermercado", "Vivienda", "Suscripciones", "Nómina"} <= names
    # Business base categories must not leak into the personal seed
    assert "Ventas" not in names

    methods = client.get("/api/catalog/payment-methods")
    assert methods.status_code == 200, methods.text
    by_name = {m["name"]: m for m in methods.json()}
    assert "Bizum" in by_name
    assert by_name["Tarjeta"]["is_default"] is True  # card-first for personal

    # No taxes seeded — but the endpoint still answers 200 with an empty list
    taxes = client.get("/api/catalog/taxes")
    assert taxes.status_code == 200, taxes.text
    assert taxes.json() == []

    # No number series either (nothing to invoice)
    series = client.get("/api/catalog/series")
    assert series.status_code == 200, series.text
    assert series.json() == []

    _switch(client, bootstrap["id"])


def test_personal_org_module_gating(client, admin):
    _login(client)
    bootstrap = _bootstrap_org(client)
    _switch(client, _org_by_name(client, PERSONAL_ORG_NAME)["id"])

    for url in BUSINESS_ONLY_URLS:
        response = client.get(url)
        assert response.status_code == 403, f"{url}: {response.status_code}"
        assert response.json()["detail"] == FORBIDDEN_MESSAGE

    for url in PERSONAL_ALLOWED_URLS:
        response = client.get(url)
        assert response.status_code == 200, f"{url}: {response.status_code} {response.text}"

    _switch(client, bootstrap["id"])


def test_business_org_keeps_full_access(client, admin):
    """Regression guard: the gate must never fire for business organizations.
    Leaves the shared session client on the bootstrap org for later files."""
    _login(client)
    bootstrap = _bootstrap_org(client)
    _switch(client, bootstrap["id"])

    me = client.get("/api/auth/me").json()
    assert me["active_organization_kind"] == "business"

    for url in BUSINESS_ONLY_URLS + PERSONAL_ALLOWED_URLS:
        response = client.get(url)
        assert response.status_code == 200, f"{url}: {response.status_code} {response.text}"
