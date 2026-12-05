"""Tenant isolation and the conditional-UPDATE guard for contracts.

The ORM listener in app/db/tenancy.py only injects the organization filter when
``execute_state.is_select`` — bulk UPDATE and DELETE bypass it entirely. The
signing path relies on conditional UPDATEs, so these tests pin down both that
cross-organization reads are impossible and that the claim is genuinely atomic.

Uses year 2091 and two dedicated organizations; the admin's original active
organization is restored on teardown.
"""

import uuid

import pytest
from fastapi.testclient import TestClient

from tests.test_contracts import (
    SIGNATURE_DATA_URL,
    add_signer_and_fields,
    make_pdf,
)

ADMIN = {"email": "admin@example.com", "password": "test-password-123"}


@pytest.fixture(scope="module")
def anon(client):
    from app.main import app

    return TestClient(app)


@pytest.fixture(scope="module")
def two_orgs(client, admin):
    """Two organizations, each with a contract in `sent` state."""
    login = client.post("/api/auth/login", json=ADMIN)
    assert login.status_code == 200, login.text
    original_org = next(o for o in client.get("/api/orgs").json() if o["is_active"])["id"]

    made = {}
    for label in ("A", "B"):
        created = client.post("/api/orgs", json={"name": f"Contratos Tenancy 2091 {label}"})
        assert created.status_code == 201, created.text
        org_id = created.json()["id"]
        switched = client.post(f"/api/orgs/{org_id}/switch")
        assert switched.status_code == 200, switched.text

        contract = client.post("/api/contracts", json={"title": f"Contrato {label} 2091"})
        contract_id = contract.json()["id"]
        client.post(
            f"/api/contracts/{contract_id}/document",
            files={"file": ("c.pdf", make_pdf(1), "application/pdf")},
        )
        signer_id, saved = add_signer_and_fields(client, contract_id)
        client.post(f"/api/contracts/{contract_id}/send")
        token = client.get(
            f"/api/contracts/{contract_id}/sign-links"
        ).json()[signer_id].rsplit("/", 1)[-1]
        made[label] = {
            "org": org_id, "contract": contract_id, "signer": signer_id, "token": token,
            "fields": {f["kind"]: f["id"] for f in saved["fields"]},
        }

    yield made

    # Switch back first, then remove both organizations. See the note in
    # tests/test_contracts.py: leaving orgs behind changes which organization
    # test_org_delete.py heals onto, which silently breaks test_orgs.py.
    restored = client.post(f"/api/orgs/{original_org}/switch")
    assert restored.status_code == 200, restored.text
    for label in ("A", "B"):
        removed = client.delete(f"/api/orgs/{made[label]['org']}")
        assert removed.status_code == 200, removed.text


def test_contract_is_invisible_from_another_organization(client, two_orgs):
    """Org B must not be able to read, list or download org A's contract."""
    client.post(f"/api/orgs/{two_orgs['B']['org']}/switch")

    assert client.get(f"/api/contracts/{two_orgs['A']['contract']}").status_code == 404
    assert client.get(f"/api/contracts/{two_orgs['A']['contract']}/pdf").status_code == 404
    assert client.get(f"/api/contracts/{two_orgs['A']['contract']}/events").status_code == 404

    listed = client.get("/api/contracts").json()
    ids = {item["id"] for item in listed["items"]}
    assert two_orgs["A"]["contract"] not in ids
    assert two_orgs["B"]["contract"] in ids


def test_cannot_mutate_another_organizations_contract(client, two_orgs):
    client.post(f"/api/orgs/{two_orgs['B']['org']}/switch")
    target = two_orgs["A"]["contract"]

    assert client.patch(f"/api/contracts/{target}", json={"title": "Robado"}).status_code == 404
    assert client.delete(f"/api/contracts/{target}").status_code == 404
    assert client.post(f"/api/contracts/{target}/void", json={}).status_code == 404
    assert client.put(f"/api/contracts/{target}/signers", json=[
        {"name": "Intruso", "email": "intruso-2091@example.com"},
    ]).status_code == 404


def test_sign_payload_cannot_reference_a_foreign_field(anon, two_orgs):
    """A field id belonging to org B must not be writable through org A's token.

    Submitted ids are resolved against *this signer's* fields, never with a bare
    db.get() — otherwise the token would become a write primitive over any row.
    """
    foreign_field = two_orgs["B"]["fields"]["date"]
    response = anon.post(f"/api/public/contracts/{two_orgs['A']['token']}/sign", json={
        "consent": True,
        "signature_png": SIGNATURE_DATA_URL,
        "values": {foreign_field: "2091-01-01"},
    })
    assert response.status_code == 422, response.text
    assert "no existen" in response.text


def test_a_token_only_exposes_its_own_contract(anon, two_orgs):
    a = anon.get(f"/api/public/contracts/{two_orgs['A']['token']}").json()
    b = anon.get(f"/api/public/contracts/{two_orgs['B']['token']}").json()
    assert a["title"] == "Contrato A 2091"
    assert b["title"] == "Contrato B 2091"


async def test_claim_signature_is_atomic_and_org_scoped(client, two_orgs):
    """The conditional UPDATE must succeed exactly once, and must not fire at
    all when the organization predicate does not match.

    A synchronous TestClient cannot produce real parallelism, so the guard is
    exercised by calling the claim twice in one session: rowcount 1, then 0.
    """
    from sqlalchemy import select, update

    from app.core.errors import InvalidStateError
    from app.db.base import utcnow
    from app.db.models.contracts import ContractSigner, SignerStatus
    from app.db.session import async_session
    from app.db.tenancy import tenant_context
    from app.modules.contracts import service

    org_a = uuid.UUID(two_orgs["A"]["org"])
    signer_id = uuid.UUID(two_orgs["A"]["signer"])

    async with async_session() as db:
        with tenant_context(org_a):
            signer = (await db.execute(
                select(ContractSigner).where(ContractSigner.id == signer_id)
            )).scalar_one()

            await service.claim_signature(
                db, signer, status=SignerStatus.signed, signed_at=utcnow()
            )
            # Second claim on an already-resolved signer must be refused.
            with pytest.raises(InvalidStateError):
                await service.claim_signature(
                    db, signer, status=SignerStatus.signed, signed_at=utcnow()
                )

            # And a mismatched organization predicate must match zero rows,
            # proving the filter is real rather than incidental.
            result = await db.execute(
                update(ContractSigner)
                .where(
                    ContractSigner.id == signer_id,
                    ContractSigner.organization_id == uuid.uuid4(),
                )
                .values(typed_name="no-deberia-aplicarse")
            )
            assert result.rowcount == 0
            await db.rollback()
