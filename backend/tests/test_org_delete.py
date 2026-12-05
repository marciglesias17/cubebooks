"""Organization deletion: full purge + guards."""


def test_delete_org_purges_everything(client, admin):
    created = client.post("/api/orgs", json={"name": "Borrable SL"}).json()
    org_id = created["id"]
    # Some data inside the doomed org (it is now active after creation)
    created_contact = client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Cliente Efimero", "payment_terms_days": 30,
    })
    assert created_contact.status_code == 201, created_contact.text
    assert client.get("/api/contacts").json()

    response = client.delete(f"/api/orgs/{org_id}")
    assert response.status_code == 200, response.text
    assert response.json()["deleted"] == "Borrable SL"

    # The org is gone from listings; switching back is forbidden; the session
    # heals onto the remaining bootstrap org.
    orgs = client.get("/api/orgs").json()
    assert all(o["id"] != org_id for o in orgs)
    assert client.post(f"/api/orgs/{org_id}/switch").status_code == 403
    me = client.get("/api/auth/me").json()
    assert me["active_organization_id"] != org_id
    # And the ephemeral contact did not leak into the surviving org
    names = [c["legal_name"] for c in client.get("/api/contacts").json()]
    assert "Cliente Efimero" not in names


def test_cannot_delete_only_org(client, admin):
    me = client.get("/api/auth/me").json()
    # Ensure we're down to enumerating the user's orgs and try to delete all
    orgs = me["organizations"]
    if len(orgs) > 1:
        # Guard only fires for the last one — delete is refused when a user
        # would end with zero memberships, so pick a fresh single-org user.
        invite = client.post("/api/orgs/current/invitations", json={
            "email": "solo-org@example.com", "role": "admin",
        }).json()
        client.post(f"/api/orgs/invitations/{invite['token']}/accept", json={
            "name": "Solo Org", "password": "password-123456",
        })
        solo = client.post("/api/auth/login", json={
            "email": "solo-org@example.com", "password": "password-123456",
        })
        assert solo.status_code == 200
        active = client.get("/api/auth/me").json()["active_organization_id"]
        response = client.delete(f"/api/orgs/{active}")
        assert response.status_code == 422
        # restore the admin session for later test files
        client.post("/api/auth/login", json={
            "email": "admin@example.com", "password": "test-password-123",
        })
