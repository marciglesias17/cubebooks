"""Post-import automation: uploading a statement finishes the job by itself.

Importing enqueues `process_import`, which in a PERSONAL organization pairs
own-account transfers and categorizes the movements. Business organizations are
skipped on purpose — their reconciliation cascade posts journal entries, which
must stay a reviewed action.

The AI pass is stubbed everywhere here: these tests assert the free merchant
dictionary and must never reach Anthropic, even on a machine with a key set.
"""

import io
from datetime import date

import pytest

from app.workers.main import process_import
from tests.conftest import stub_queue

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "test-password-123"
PERSONAL_ORG_NAME = "Personal Automatizada"

BOOKING_DAY = date.today().replace(day=1)


def _csv(rows: list[tuple[str, str]]) -> bytes:
    body = "".join(
        f"{BOOKING_DAY.strftime('%d/%m/%Y')};{concept};{amount}\n" for concept, amount in rows
    )
    return ("Fecha;Concepto;Importe\n" + body).encode()


def _generic_profile(client) -> str:
    profiles = client.get("/api/banking/profiles").json()
    return next(p for p in profiles if p["name"].startswith("Genérico"))["id"]


def _import(client, account_id: str, profile_id: str, rows: list[tuple[str, str]]) -> dict:
    response = client.post(
        f"/api/banking/accounts/{account_id}/import",
        params={"profile_id": profile_id},
        files={"file": ("extracto.csv", io.BytesIO(_csv(rows)), "text/csv")},
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture()
def no_ai(monkeypatch):
    """Neutralize the AI pass so only the merchant dictionary runs."""
    async def _stub(db, items, categories):
        return {}

    monkeypatch.setattr("app.modules.banking.categorize.ai_categorize", _stub)


def test_import_enqueues_post_processing(client, admin):
    account = client.post("/api/banking/accounts", json={
        "name": "Cuenta Encolado", "currency": "EUR",
    }).json()
    before = len(stub_queue.jobs)

    _import(client, account["id"], _generic_profile(client), [("COMPRA VARIOS", "-10,00")])

    new_jobs = stub_queue.jobs[before:]
    assert [name for name, _ in new_jobs] == ["process_import"]
    _, args = new_jobs[0]
    # (org_id, account_id) as strings — the worker re-enters the tenant context
    assert args[1] == account["id"]


async def test_business_org_is_skipped(client, admin):
    """The engine posts journal entries on document matches; that must never
    fire off an upload."""
    bootstrap = client.get("/api/orgs").json()[0]
    assert bootstrap["kind"] == "business"

    assert await process_import({}, bootstrap["id"]) == "skipped: business organization"


async def test_unknown_org_is_skipped(client, admin):
    assert await process_import(
        {}, "00000000-0000-0000-0000-000000000000"
    ) == "skipped: organization not found"


async def test_personal_org_pairs_transfers_and_categorizes(client, admin, no_ai):
    """End to end: two accounts, a -300/+300 pair and a supermarket charge.
    After the job the pair is reconciled and the charge has a category, with
    nobody having pressed a button."""
    bootstrap = client.get("/api/orgs").json()[0]
    personal = client.post("/api/orgs", json={
        "name": PERSONAL_ORG_NAME, "kind": "personal",
    }).json()
    client.post(f"/api/orgs/{personal['id']}/switch")
    try:
        profile_id = _generic_profile(client)
        source = client.post("/api/banking/accounts", json={
            "name": "Nómina", "currency": "EUR",
        }).json()
        destination = client.post("/api/banking/accounts", json={
            "name": "Ahorro", "currency": "EUR",
        }).json()

        _import(client, source["id"], profile_id, [
            ("TRASPASO A AHORRO", "-300,00"),
            ("COMPRA MERCADONA", "-45,00"),
        ])
        _import(client, destination["id"], profile_id, [("INGRESO DESDE NOMINA", "300,00")])

        result = await process_import({}, personal["id"])
        assert "transfers=1" in result, result
        assert "ambiguous=0" in result, result
        # Categorization loops until it stops placing movements, so a backlog
        # larger than one pass does not need a second manual run.
        assert "passes=" in result, result

        # Both legs settled as a transfer, and nothing was posted to a journal
        # (personal orgs have no chart of accounts at all).
        out_leg = next(
            t for t in client.get(
                "/api/banking/transactions", params={"account_id": source["id"]}
            ).json()["items"] if t["amount"] == "-300.00"
        )
        assert out_leg["status"] == "matched_auto"
        in_leg = client.get(
            "/api/banking/transactions", params={"account_id": destination["id"]}
        ).json()["items"][0]
        assert in_leg["status"] == "matched_auto"

        # The supermarket charge was categorized by the dictionary, not by hand
        grocery = next(
            t for t in client.get(
                "/api/banking/transactions", params={"account_id": source["id"]}
            ).json()["items"] if t["amount"] == "-45.00"
        )
        assert grocery["category_name"] == "Supermercado"
    finally:
        # Shared session client: later files expect the bootstrap organization.
        client.post(f"/api/orgs/{bootstrap['id']}/switch")
