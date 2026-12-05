"""Personal expense flow end-to-end.

Covers: merchant-only expenses (no supplier contact, no journal postings in
personal organizations while business organizations keep posting), direct
categorization of bank movements (PATCH + list filter), "set_category"
reconciliation rules and the /reports/spending analytics.

Runs inside a dedicated personal organization created for this module. If
POST /orgs does not accept "kind" yet, the organization is created directly
via async_session + seed_organization. The admin's original active
organization is restored on teardown. Categorize tests use fixed 2024 dates
so they stay outside the rolling 12-month window and the date-filtered
ranges that the spending-report tests rely on.
"""

import asyncio
import io
import uuid
from datetime import date
from decimal import Decimal

import pytest

ADMIN = {"email": "admin@example.com", "password": "test-password-123"}
PERSONAL_ORG_NAME = "Personal Flow 2026"


def _months_ago(base: date, months: int) -> date:
    """First day of the month `months` before `base`'s month."""
    year, month = base.year, base.month - months
    while month <= 0:
        month += 12
        year -= 1
    return date(year, month, 1)


def _login(client, creds):
    response = client.post("/api/auth/login", json=creds)
    assert response.status_code == 200, response.text
    return response.json()


def _switch(client, org_id):
    response = client.post(f"/api/orgs/{org_id}/switch")
    assert response.status_code == 200, response.text


def _category_id(client, name):
    categories = client.get("/api/catalog/categories").json()
    return next(c["id"] for c in categories if c["name"] == name)


async def _create_personal_org_directly(name: str) -> str:
    """Fallback until POST /orgs accepts "kind": insert the organization and
    the admin membership by hand, run the personal seeds inside its tenant
    context and point the admin's active organization at it."""
    from sqlalchemy import select

    from app.db.models.orgs import Organization, OrganizationKind, OrganizationMember
    from app.db.models.users import User, UserRole
    from app.db.session import async_session
    from app.db.tenancy import tenant_context
    from app.seeds import seed_organization

    async with async_session() as db:
        org = Organization(name=name, kind=OrganizationKind.personal)
        db.add(org)
        await db.flush()
        admin_user = (await db.execute(
            select(User).where(User.email == ADMIN["email"])
        )).scalar_one()
        db.add(OrganizationMember(
            organization_id=org.id, user_id=admin_user.id, role=UserRole.admin,
        ))
        admin_user.active_organization_id = org.id
        with tenant_context(org.id):
            await seed_organization(db, kind=OrganizationKind.personal)
            await db.flush()
        await db.commit()
        return str(org.id)


@pytest.fixture(scope="module")
def personal_org(client, admin):
    """Personal organization for the whole module + the admin's original
    (business) organization; the original one is restored on teardown."""
    from app.modules.orgs.schemas import OrgCreate

    _login(client, ADMIN)
    original_org = next(o for o in client.get("/api/orgs").json() if o["is_active"])["id"]

    if "kind" in OrgCreate.model_fields:
        created = client.post(
            "/api/orgs", json={"name": PERSONAL_ORG_NAME, "kind": "personal"}
        )
        assert created.status_code == 201, created.text
        org_id = created.json()["id"]
    else:
        org_id = asyncio.run(_create_personal_org_directly(PERSONAL_ORG_NAME))

    # Personal seeds present, business-only seeds absent
    category_names = {c["name"] for c in client.get("/api/catalog/categories").json()}
    assert {"Supermercado", "Suscripciones", "Restaurantes"} <= category_names
    assert client.get("/api/catalog/taxes").json() == []
    assert client.get("/api/catalog/series").json() == []

    yield {"personal": org_id, "business": original_org}

    _login(client, ADMIN)
    _switch(client, original_org)


@pytest.fixture(scope="module")
def personal_bank(client, personal_org):
    """Bank account + import profile with counterparty mapping (the seeded
    generic profile has no counterparty column, which subscriptions need)."""
    _switch(client, personal_org["personal"])
    account = client.post("/api/banking/accounts", json={"name": "Cuenta Personal"})
    assert account.status_code == 201, account.text
    profile = client.post("/api/banking/profiles", json={
        "name": "Personal flow CSV",
        "column_mapping": {
            "booking_date": "Date", "amount": "Amount",
            "description": "Desc", "counterparty_name": "Payee",
        },
        "date_format": "%Y-%m-%d", "decimal_separator": ".", "delimiter": ",",
    })
    assert profile.status_code == 201, profile.text
    return {"account": account.json(), "profile": profile.json()}


def _import_csv(client, bank, filename, rows):
    content = ("\n".join(["Date,Amount,Desc,Payee"] + rows) + "\n").encode()
    result = client.post(
        f"/api/banking/accounts/{bank['account']['id']}/import",
        params={"profile_id": bank["profile"]["id"]},
        files={"file": (filename, io.BytesIO(content), "text/csv")},
    )
    assert result.status_code == 200, result.text
    return result.json()


def _upload_doc(client, payload: bytes):
    result = client.post(
        "/api/expenses/documents/upload",
        files={"files": ("ticket.pdf", io.BytesIO(payload), "application/pdf")},
    )
    assert result.status_code == 201, result.text
    return result.json()[0]


async def _journal_entry_count(org_id: str) -> int:
    """Direct DB count — the accounting API itself is gated for personal orgs."""
    from sqlalchemy import func, select

    from app.db.models.accounting import JournalEntry
    from app.db.session import async_session
    from app.db.tenancy import tenant_context

    with tenant_context(uuid.UUID(org_id)):
        async with async_session() as db:
            return (await db.execute(
                select(func.count()).select_from(JournalEntry)
            )).scalar() or 0


# --------------------------------------------------- merchant-only expenses


def test_merchant_only_expense_create_and_list_fallback(client, personal_org):
    _switch(client, personal_org["personal"])
    restaurantes = _category_id(client, "Restaurantes")

    created = client.post("/api/expenses", json={
        "merchant": "Cafeteria Pas de la Casa",
        "issue_date": "2026-05-20",
        "subtotal": "18.50", "tax_total": "0", "total": "18.50",
        "category_id": restaurantes,
        "payment_method": "card",
    })
    assert created.status_code == 201, created.text
    expense = created.json()
    assert expense["merchant"] == "Cafeteria Pas de la Casa"
    assert expense["contact_id"] is None
    assert expense["internal_number"] is None  # personal orgs have no PUR series
    assert expense["status"] == "pending"

    # No supplier contact was created on the fly
    assert client.get("/api/contacts", params={"kind": "supplier"}).json() == []

    # Listing: contact_name falls back to the merchant and q matches it
    listing = client.get("/api/expenses", params={"q": "Pas de la Casa"}).json()
    assert listing["total"] == 1
    item = listing["items"][0]
    assert item["contact_name"] == "Cafeteria Pas de la Casa"
    assert item["merchant"] == "Cafeteria Pas de la Casa"
    assert item["category_name"] == "Restaurantes"
    assert listing["sum_total"] == "18.50"

    # None of contact_id / new_supplier_name / merchant -> invalid state
    missing = client.post("/api/expenses", json={
        "subtotal": "1.00", "tax_total": "0", "total": "1.00",
    })
    assert missing.status_code == 422


def test_personal_approve_posts_no_journal_entry_business_still_posts(client, personal_org):
    _switch(client, personal_org["personal"])

    # Approve a document with just a merchant: no contact, no journal entry
    doc = _upload_doc(client, b"%PDF-1.4 personal flow ticket one")
    approved = client.post(f"/api/expenses/documents/{doc['id']}/approve", json={
        "merchant": "Amazon", "issue_date": "2026-05-21",
        "subtotal": "30.00", "tax_total": "0", "total": "30.00",
    })
    assert approved.status_code == 200, approved.text
    assert approved.json()["merchant"] == "Amazon"
    assert approved.json()["contact_id"] is None

    # The accounting module is gated off for personal organizations, and the
    # underlying journal stays completely empty (the manual expense from the
    # previous test posted nothing either)
    journal = client.get("/api/accounting/journal")
    assert journal.status_code == 403, journal.text
    assert asyncio.run(_journal_entry_count(personal_org["personal"])) == 0

    # Business organization: the same manual flow still posts to the journal
    _switch(client, personal_org["business"])
    manual = client.post("/api/expenses", json={
        "new_supplier_name": "Proveedor PersonalFlow SL",
        "supplier_invoice_number": "PFL-1",
        "issue_date": "2042-03-01",
        "subtotal": "100.00", "tax_total": "4.50", "total": "104.50",
    })
    assert manual.status_code == 201, manual.text
    entries = client.get("/api/accounting/journal", params={
        "source": "expense", "q": "PersonalFlow",
    }).json()
    assert entries["total"] == 1
    entry = entries["items"][0]
    debit = sum(Decimal(line["debit"]) for line in entry["lines"])
    credit = sum(Decimal(line["credit"]) for line in entry["lines"])
    assert debit == credit == Decimal("104.50")

    _switch(client, personal_org["personal"])


# ------------------------------------------- bank movement categorization


def test_patch_categorize_and_filter(client, personal_org, personal_bank):
    _switch(client, personal_org["personal"])
    supermercado = _category_id(client, "Supermercado")

    batch = _import_csv(client, personal_bank, "cat-2024.csv", [
        "2024-03-05,-45.60,MERCADONA COMPRA,MERCADONA",
        "2024-03-07,-9.99,PARKING MENSUAL,COMU",
    ])
    assert batch["rows_imported"] == 2

    txs = client.get("/api/banking/transactions", params={
        "account_id": personal_bank["account"]["id"], "date_to": "2024-12-31",
    }).json()["items"]
    mercadona = next(t for t in txs if "MERCADONA" in t["description"])
    assert mercadona["category_id"] is None
    assert mercadona["category_name"] is None

    patched = client.patch(
        f"/api/banking/transactions/{mercadona['id']}",
        json={"category_id": supermercado},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["category_id"] == supermercado
    assert patched.json()["category_name"] == "Supermercado"

    # Listing carries the category and ?category_id narrows to the tagged tx
    filtered = client.get(
        "/api/banking/transactions", params={"category_id": supermercado}
    ).json()
    assert filtered["total"] == 1
    assert filtered["items"][0]["id"] == mercadona["id"]
    assert filtered["items"][0]["category_name"] == "Supermercado"

    # Unknown and foreign (other-org) category ids are unfindable -> 404
    bogus = client.patch(
        f"/api/banking/transactions/{mercadona['id']}",
        json={"category_id": str(uuid.uuid4())},
    )
    assert bogus.status_code == 404
    _switch(client, personal_org["business"])
    foreign_category = client.get("/api/catalog/categories").json()[0]["id"]
    _switch(client, personal_org["personal"])
    foreign = client.patch(
        f"/api/banking/transactions/{mercadona['id']}",
        json={"category_id": foreign_category},
    )
    assert foreign.status_code == 404

    # {"category_id": null} clears it again
    cleared = client.patch(
        f"/api/banking/transactions/{mercadona['id']}", json={"category_id": None}
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["category_id"] is None
    assert client.get(
        "/api/banking/transactions", params={"category_id": supermercado}
    ).json()["total"] == 0


# ------------------------------------------------- set_category rule action


def test_rule_set_category_autocategorizes_on_recon_run(client, personal_org, personal_bank):
    _switch(client, personal_org["personal"])
    suscripciones = _category_id(client, "Suscripciones")

    rule = client.post("/api/recon/rules", json={
        "name": "Netflix -> Suscripciones", "priority": 10,
        "conditions": {"description_regex": "NETFLIX", "sign": "debit"},
        "actions": {"set_category": suscripciones},
    })
    assert rule.status_code == 201, rule.text

    today = date.today()
    current_month = today.replace(day=1)
    last_month = _months_ago(today, 1)
    batch = _import_csv(client, personal_bank, "recent.csv", [
        f"{last_month.isoformat()},-12.99,NETFLIX PAYMENT,NETFLIX",
        f"{current_month.isoformat()},-12.99,NETFLIX PAYMENT,NETFLIX",
        f"{current_month.isoformat()},-52.30,MERCADONA MES,MERCADONA",
        f"{current_month.isoformat()},2000.00,NOMINA MENSUAL,EMPRESA XYZ",
    ])
    assert batch["rows_imported"] == 4

    run = client.post("/api/recon/run")
    assert run.status_code == 200, run.text

    netflix_txs = client.get(
        "/api/banking/transactions", params={"q": "NETFLIX"}
    ).json()["items"]
    assert len(netflix_txs) == 2
    for tx in netflix_txs:
        assert tx["category_id"] == suscripciones
        assert tx["category_name"] == "Suscripciones"
        assert tx["status"] == "unmatched"  # category only: no match was forced

    # Untouched by the rule: the salary credit and the MERCADONA debit
    salary = client.get("/api/banking/transactions", params={"q": "NOMINA"}).json()["items"][0]
    assert salary["category_id"] is None


# ------------------------------------------------------- spending report


def test_spending_report_shapes(client, personal_org, personal_bank):
    _switch(client, personal_org["personal"])
    supermercado = _category_id(client, "Supermercado")
    suscripciones = _category_id(client, "Suscripciones")

    today = date.today()
    current_month = today.replace(day=1)
    last_month = _months_ago(today, 1)

    # Categorize the current-month groceries movement
    groceries = client.get(
        "/api/banking/transactions", params={"q": "MERCADONA MES"}
    ).json()["items"][0]
    assert client.patch(
        f"/api/banking/transactions/{groceries['id']}",
        json={"category_id": supermercado},
    ).status_code == 200

    report = client.get("/api/reports/spending", params={
        "date_from": last_month.isoformat(), "date_to": today.isoformat(),
    })
    assert report.status_code == 200, report.text
    data = report.json()

    # by_category: positive totals per category, filtered to the window
    by_name = {row["category_name"]: row for row in data["by_category"]}
    assert by_name["Suscripciones"]["total"] == "25.98"
    assert by_name["Suscripciones"]["category_id"] == suscripciones
    assert by_name["Supermercado"]["total"] == "52.30"
    assert None not in by_name  # every debit in the window is categorized

    # monthly: exactly the last 12 months, chronological, in/out split
    monthly = data["monthly"]
    assert len(monthly) == 12
    assert [m["month"] for m in monthly] == sorted(m["month"] for m in monthly)
    assert monthly[-1]["month"] == today.strftime("%Y-%m")
    current = monthly[-1]
    assert current["in"] == "2000.00"
    assert current["out"] == "65.29"  # 12.99 + 52.30
    previous = next(m for m in monthly if m["month"] == last_month.strftime("%Y-%m"))
    assert previous["in"] == "0.00"
    assert previous["out"] == "12.99"

    # subscriptions: same counterparty + amount in two distinct months
    subs = data["subscriptions"]
    netflix = next(s for s in subs if s["counterparty_name"] == "NETFLIX")
    assert netflix["amount"] == "12.99"
    assert netflix["occurrences"] == 2
    assert netflix["last_date"] == current_month.isoformat()
    assert all(s["counterparty_name"] != "MERCADONA" for s in subs)

    # The uncategorized bucket shows up (category_name null) once the window
    # includes the 2024 movements left uncategorized by the categorize test
    full = client.get("/api/reports/spending", params={
        "date_from": "2024-01-01", "date_to": today.isoformat(),
    }).json()
    uncategorized = next(r for r in full["by_category"] if r["category_name"] is None)
    assert uncategorized["category_id"] is None
    assert uncategorized["total"] == "55.59"  # 45.60 + 9.99 from 2024


def test_spending_report_available_for_business_orgs(client, personal_org):
    _switch(client, personal_org["business"])
    report = client.get("/api/reports/spending")
    assert report.status_code == 200, report.text
    data = report.json()
    assert set(data) == {
        "by_category", "series", "granularity", "period", "totals",
        "monthly", "subscriptions",
    }
    # monthly is the fixed 12-month view; series follows the (here absent) filter
    assert len(data["monthly"]) == 12
    assert data["granularity"] == "month"
    _switch(client, personal_org["personal"])
