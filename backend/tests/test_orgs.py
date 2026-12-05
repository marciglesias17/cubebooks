"""Organizations module: creation + tenant seeding/isolation, switching,
member role management (last-admin guard) and the invitation flows
(existing user, new-user registration, revoked/expired tokens)."""

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "test-password-123"

SECOND_ORG_NAME = "Sucursal Andorra"
COLLEAGUE = {"email": "colleague@example.com", "password": "colleague-pass-123"}
NEWBIE = {"email": "newbie@example.com", "password": "newbie-pass-123"}


def _login(client, email, password):
    response = client.post("/api/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return response.json()


def _my_orgs(client):
    response = client.get("/api/orgs")
    assert response.status_code == 200, response.text
    return response.json()


def _active_org(client):
    return next(o for o in _my_orgs(client) if o["is_active"])


def _org_by_name(client, name):
    return next(o for o in _my_orgs(client) if o["name"] == name)


def _switch(client, org_id):
    response = client.post(f"/api/orgs/{org_id}/switch")
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True}


def test_create_org_seeds_and_isolates_data(client, admin):
    _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    original = _active_org(client)

    # A contact that must stay invisible from the new organization
    contact = client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Solo Original SL",
    })
    assert contact.status_code in (200, 201), contact.text

    created = client.post("/api/orgs", json={"name": SECOND_ORG_NAME})
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["name"] == SECOND_ORG_NAME
    assert body["role"] == "admin"
    assert body["is_active"] is True

    # Listing shows both memberships; only the new one is active
    orgs = _my_orgs(client)
    assert {o["name"] for o in orgs} >= {original["name"], SECOND_ORG_NAME}
    active = [o for o in orgs if o["is_active"]]
    assert len(active) == 1 and active[0]["id"] == body["id"]

    # Per-org defaults were seeded into the new organization
    taxes = client.get("/api/catalog/taxes").json()
    assert any(t["name"].startswith("IGI general") for t in taxes)
    series = client.get("/api/catalog/series").json()
    assert any(s["doc_type"] == "invoice" for s in series)

    # ...but the old organization's data is invisible
    names = [c["legal_name"] for c in client.get("/api/contacts").json()]
    assert "Solo Original SL" not in names

    # Switching back makes it visible again
    _switch(client, original["id"])
    names = [c["legal_name"] for c in client.get("/api/contacts").json()]
    assert "Solo Original SL" in names


def test_me_exposes_organizations(client, admin):
    _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    me = client.get("/api/auth/me")
    assert me.status_code == 200, me.text
    data = me.json()
    # Backward-compatible fields stay intact
    assert data["email"] == ADMIN_EMAIL
    assert data["role"] == "admin"
    # New fields
    assert {o["name"] for o in data["organizations"]} >= {SECOND_ORG_NAME}
    assert all({"id", "name", "role"} <= set(o) for o in data["organizations"])
    assert data["active_organization_id"] == _active_org(client)["id"]


def test_invite_existing_user_accept_and_switch(client, admin):
    _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    original = _active_org(client)
    second = _org_by_name(client, SECOND_ORG_NAME)

    # Existing user: member of the original organization only
    created = client.post("/api/users", json={
        "email": COLLEAGUE["email"], "name": "Colleague",
        "password": COLLEAGUE["password"], "role": "accountant",
    })
    assert created.status_code == 201, created.text

    # Invite them into the second organization
    _switch(client, second["id"])
    invited = client.post("/api/orgs/current/invitations", json={
        "email": COLLEAGUE["email"], "role": "accountant",
    })
    assert invited.status_code == 201, invited.text
    invitation = invited.json()
    assert invitation["invite_url"].endswith(f"/invite/{invitation['token']}")
    assert invitation["email_sent"] is False  # no SMTP configured → best-effort skip

    pending = client.get("/api/orgs/current/invitations").json()
    assert any(p["id"] == invitation["id"] for p in pending)

    info = client.get(f"/api/orgs/invitations/{invitation['token']}").json()
    assert info == {
        "organization_name": SECOND_ORG_NAME,
        "email": COLLEAGUE["email"],
        "needs_registration": False,
        "status": "pending",
        "expired": False,
    }

    accepted = client.post(f"/api/orgs/invitations/{invitation['token']}/accept", json={})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json() == {"ok": True}

    # Accepted tokens cannot be replayed
    replay = client.post(f"/api/orgs/invitations/{invitation['token']}/accept", json={})
    assert replay.status_code == 422

    # The colleague now belongs to both organizations and can switch
    _login(client, **COLLEAGUE)
    names = {o["name"] for o in _my_orgs(client)}
    assert SECOND_ORG_NAME in names and original["name"] in names
    assert _active_org(client)["id"] == second["id"]  # accept made it active
    _switch(client, original["id"])
    assert _active_org(client)["id"] == original["id"]

    # A second invitation for an existing member conflicts on accept
    _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    _switch(client, second["id"])
    duplicate = client.post("/api/orgs/current/invitations", json={
        "email": COLLEAGUE["email"], "role": "readonly",
    }).json()
    conflict = client.post(f"/api/orgs/invitations/{duplicate['token']}/accept", json={})
    assert conflict.status_code == 409

    _switch(client, original["id"])  # leave the admin on the bootstrap org


def test_invite_new_user_registration_and_role_guards(client, admin):
    _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    original = _active_org(client)
    second = _org_by_name(client, SECOND_ORG_NAME)
    _switch(client, second["id"])
    invitation = client.post("/api/orgs/current/invitations", json={
        "email": NEWBIE["email"], "role": "readonly",
    }).json()

    # Public endpoints must work without any auth cookie
    client.cookies.clear()
    info = client.get(f"/api/orgs/invitations/{invitation['token']}")
    assert info.status_code == 200, info.text
    assert info.json()["needs_registration"] is True

    # Registration payload is validated
    missing = client.post(f"/api/orgs/invitations/{invitation['token']}/accept", json={})
    assert missing.status_code == 422
    short = client.post(f"/api/orgs/invitations/{invitation['token']}/accept",
                        json={"name": "Newbie", "password": "short"})
    assert short.status_code == 422

    ok = client.post(f"/api/orgs/invitations/{invitation['token']}/accept",
                     json={"name": "Newbie", "password": NEWBIE["password"]})
    assert ok.status_code == 200, ok.text

    # The new account logs in and sees ONLY the inviting organization
    _login(client, **NEWBIE)
    orgs = _my_orgs(client)
    assert len(orgs) == 1
    assert orgs[0]["id"] == second["id"]
    assert orgs[0]["role"] == "readonly"
    assert orgs[0]["is_active"] is True

    # Members listing is open to any member...
    members = client.get("/api/orgs/current/members")
    assert members.status_code == 200
    assert any(m["email"] == NEWBIE["email"] for m in members.json())

    # ...but readonly members cannot invite or see pending invitations
    denied = client.post("/api/orgs/current/invitations", json={
        "email": "someone@example.com", "role": "readonly",
    })
    assert denied.status_code == 403
    assert client.get("/api/orgs/current/invitations").status_code == 403

    # Nor switch to an organization they don't belong to
    assert client.post(f"/api/orgs/{original['id']}/switch").status_code == 403

    _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    _switch(client, original["id"])


def test_last_admin_protection(client, admin):
    _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    members = client.get("/api/orgs/current/members").json()
    me = next(m for m in members if m["email"] == ADMIN_EMAIL)
    colleague = next(m for m in members if m["email"] == COLLEAGUE["email"])
    assert colleague["role"] == "accountant"

    # The sole admin can neither demote themselves nor leave
    demote = client.patch(f"/api/orgs/current/members/{me['id']}", json={"role": "readonly"})
    assert demote.status_code == 422
    leave = client.delete(f"/api/orgs/current/members/{me['id']}")
    assert leave.status_code == 422

    # With a second admin promoted, removing them is fine (one admin remains)
    promoted = client.patch(f"/api/orgs/current/members/{colleague['id']}",
                            json={"role": "admin"})
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["role"] == "admin"

    removed = client.delete(f"/api/orgs/current/members/{colleague['id']}")
    assert removed.status_code == 200

    members = client.get("/api/orgs/current/members").json()
    assert all(m["email"] != COLLEAGUE["email"] for m in members)

    # The removed user still logs in through their remaining membership
    _login(client, **COLLEAGUE)
    assert [o["name"] for o in _my_orgs(client)] == [SECOND_ORG_NAME]

    _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)  # restore for later test files


def _force_expiry(token):
    """Backdate an invitation straight in the DB (no API for this on purpose)."""
    import asyncio
    from datetime import timedelta

    from sqlalchemy import select

    from app.db.base import utcnow
    from app.db.models.orgs import Invitation
    from app.db.session import async_session

    async def _update():
        async with async_session() as db:
            invitation = (await db.execute(
                select(Invitation).where(Invitation.token == token)
            )).scalar_one()
            invitation.expires_at = utcnow() - timedelta(days=1)
            await db.commit()

    asyncio.run(_update())


def test_revoked_and_expired_invitations(client, admin):
    _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)

    # Revoked
    invitation = client.post("/api/orgs/current/invitations", json={
        "email": "revoked@example.com", "role": "readonly",
    }).json()
    revoked = client.delete(f"/api/orgs/current/invitations/{invitation['id']}")
    assert revoked.status_code == 200

    pending = client.get("/api/orgs/current/invitations").json()
    assert all(p["id"] != invitation["id"] for p in pending)

    info = client.get(f"/api/orgs/invitations/{invitation['token']}").json()
    assert info["status"] == "revoked"
    rejected = client.post(f"/api/orgs/invitations/{invitation['token']}/accept",
                           json={"name": "Nope", "password": "irrelevant-123"})
    assert rejected.status_code == 422

    # Expired
    invitation = client.post("/api/orgs/current/invitations", json={
        "email": "late@example.com", "role": "readonly",
    }).json()
    _force_expiry(invitation["token"])
    info = client.get(f"/api/orgs/invitations/{invitation['token']}").json()
    assert info["expired"] is True and info["status"] == "pending"
    rejected = client.post(f"/api/orgs/invitations/{invitation['token']}/accept",
                           json={"name": "Late", "password": "late-pass-1234"})
    assert rejected.status_code == 422

    # Unknown token
    assert client.get("/api/orgs/invitations/not-a-real-token").status_code == 404
