"""OAuth 2.1 authorization server: the full flow and its security invariants.

Each test below names the failure it prevents. The flow tests prove a client can
actually get a token and use it against /api/mcp; the invariant tests prove the
ways it must NOT be possible to get one.
"""

import base64
import hashlib
import secrets
from urllib.parse import parse_qs, urlparse

import pytest

REDIRECT = "http://127.0.0.1:9999/callback"
REMOTE_REDIRECT = "https://evil.example/callback"


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    return verifier, challenge


def _register(client, redirect_uris=None, name="Cliente de prueba"):
    response = client.post(
        "/api/oauth/register",
        json={"redirect_uris": redirect_uris or [REDIRECT], "client_name": name},
    )
    return response


def _authorize(client, client_id, challenge, scope="", redirect=REDIRECT, state="xyz"):
    return client.get(
        "/api/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect,
            "scope": scope,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
        follow_redirects=False,
    )


def _handle_from(response) -> str:
    location = response.headers["location"]
    return parse_qs(urlparse(location).query)["request"][0]


def _full_flow(client, admin, scopes=None, scope_request=""):
    """Register → authorize → consent → token. Returns the token payload."""
    client_id = _register(client).json()["client_id"]
    verifier, challenge = _pkce()
    handle = _handle_from(_authorize(client, client_id, challenge, scope=scope_request))

    details = client.get(f"/api/oauth/authorization-request/{handle}").json()
    org_id = details["organizations"][0]["id"]

    decision = client.post(
        f"/api/oauth/authorization-request/{handle}/decision",
        json={"approve": True, "organization_id": org_id, "scopes": scopes},
    )
    assert decision.status_code == 200, decision.text
    code = parse_qs(urlparse(decision.json()["redirect_to"]).query)["code"][0]

    token = client.post(
        "/api/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "client_id": client_id,
            "code_verifier": verifier,
        },
    )
    assert token.status_code == 200, token.text
    return client_id, verifier, token.json()


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------


def test_protected_resource_metadata_points_at_the_authorization_server(client):
    doc = client.get("/.well-known/oauth-protected-resource/api/mcp").json()
    assert doc["resource"].endswith("/api/mcp")
    assert doc["authorization_servers"]
    assert "documents:read" in doc["scopes_supported"]


def test_authorization_server_metadata_advertises_only_what_is_implemented(client):
    doc = client.get("/.well-known/oauth-authorization-server").json()
    assert doc["code_challenge_methods_supported"] == ["S256"]
    assert doc["token_endpoint_auth_methods_supported"] == ["none"]
    assert doc["grant_types_supported"] == ["authorization_code", "refresh_token"]
    # Not an OpenID provider: nothing here promises an id_token.
    assert "userinfo_endpoint" not in doc
    assert "jwks_uri" not in doc
    same = client.get("/.well-known/openid-configuration").json()
    assert same == doc


# --------------------------------------------------------------------------
# The happy path
# --------------------------------------------------------------------------


def test_end_to_end_flow_yields_a_token_that_works_against_the_mcp(client, admin):
    _, _, payload = _full_flow(client, admin, scopes=["documents:read"])
    assert payload["token_type"] == "Bearer"
    assert payload["access_token"].startswith("cbk_oat_")
    assert payload["refresh_token"].startswith("cbk_ort_")
    assert payload["scope"] == "documents:read"

    call = client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Authorization": f"Bearer {payload['access_token']}"},
    )
    assert call.status_code == 200
    names = {t["name"] for t in call.json()["result"]["tools"]}
    # Exactly the scope granted, and nothing from another one.
    assert "cubebooks_invoices_list" in names
    assert "cubebooks_accounting_journal" not in names


def test_refresh_rotates_both_tokens_and_the_old_one_stops_working(client, admin):
    client_id, _, payload = _full_flow(client, admin, scopes=["documents:read"])
    old_access = payload["access_token"]

    refreshed = client.post(
        "/api/oauth/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": payload["refresh_token"],
            "client_id": client_id,
        },
    )
    assert refreshed.status_code == 200, refreshed.text
    new = refreshed.json()
    assert new["access_token"] != old_access
    assert new["refresh_token"] != payload["refresh_token"]

    stale = client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        headers={"Authorization": f"Bearer {old_access}"},
    )
    assert stale.status_code == 401


def test_refresh_token_reuse_kills_the_whole_grant(client, admin):
    """RFC 9700: replaying a rotated-away refresh token means it leaked, so the
    grant dies rather than the request merely failing."""
    client_id, _, payload = _full_flow(client, admin, scopes=["documents:read"])
    first = client.post(
        "/api/oauth/token",
        data={"grant_type": "refresh_token", "refresh_token": payload["refresh_token"],
              "client_id": client_id},
    ).json()

    replay = client.post(
        "/api/oauth/token",
        data={"grant_type": "refresh_token", "refresh_token": payload["refresh_token"],
              "client_id": client_id},
    )
    assert replay.status_code == 400
    assert replay.json()["error"] == "invalid_grant"

    # The grant is gone: the token minted by the legitimate rotation is dead too.
    after = client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        headers={"Authorization": f"Bearer {first['access_token']}"},
    )
    assert after.status_code == 401


def test_revoking_a_connection_takes_effect_on_the_next_call(client, admin):
    """Revocation is immediate because the grant row is read on every request,
    not cached and not encoded in a self-contained JWT."""
    _, _, payload = _full_flow(client, admin, scopes=["documents:read"])
    headers = {"Authorization": f"Bearer {payload['access_token']}"}
    assert client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                       headers=headers).status_code == 200

    grant_id = client.get("/api/oauth/connections").json()[0]["id"]
    assert client.post(f"/api/oauth/connections/{grant_id}/revoke").status_code == 200

    assert client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                       headers=headers).status_code == 401


def test_revoke_endpoint_is_always_200_and_not_an_oracle(client, admin):
    _, _, payload = _full_flow(client, admin, scopes=["documents:read"])
    for token in (payload["access_token"], "totally-made-up", ""):
        assert client.post("/api/oauth/revoke", data={"token": token}).status_code == 200


# --------------------------------------------------------------------------
# Redirect URI: the check that makes every later redirect safe
# --------------------------------------------------------------------------


def test_bad_redirect_uri_never_redirects(client):
    """Reporting this failure by redirecting would turn /authorize into an open
    redirector, and later into one carrying an authorization code."""
    client_id = _register(client).json()["client_id"]
    _, challenge = _pkce()
    response = _authorize(client, client_id, challenge, redirect="https://evil.example/cb")
    assert response.status_code == 400
    assert "location" not in {k.lower() for k in response.headers}
    assert response.json()["error"] == "invalid_request"


def test_unknown_client_is_json_not_a_redirect(client):
    _, challenge = _pkce()
    response = _authorize(client, "nope", challenge)
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_client"
    assert "location" not in {k.lower() for k in response.headers}


def test_anonymous_registration_refuses_remote_redirect_targets(client):
    """An authorization code delivered to loopback reaches the machine of the
    person who consented. One delivered to an attacker's server does not, which
    is why an https target needs an owner."""
    response = _register(client, redirect_uris=[REMOTE_REDIRECT])
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_redirect_uri"


def test_strictest_entry_wins_when_classifying_a_list(client):
    """A list mixing loopback with a remote target must not be smuggled in under
    the local rule."""
    response = _register(client, redirect_uris=[REDIRECT, REMOTE_REDIRECT])
    assert response.status_code == 400


def test_dangerous_and_malformed_redirect_shapes_are_refused(client):
    for uri in (
        "javascript:alert(1)",
        "https://host/cb#fragment",
        "https://*.evil.example/cb",
        "https://user:pw@evil.example/cb",
        "http://not-loopback.example/cb",
        "/relative/only",
        "https://[::1/cb",  # unmatched bracket: urlparse raises, must not 500
    ):
        response = _register(client, redirect_uris=[uri])
        assert response.status_code == 400, uri


def test_private_use_scheme_is_local_but_ftp_is_not(client):
    """`ftp://` used to fall through the private-use branch and classify as
    local, letting an anonymous caller point a client at a server."""
    assert _register(client, redirect_uris=["cursor://callback"]).status_code == 201
    assert _register(client, redirect_uris=["ftp://collector.evil.example/cb"]).status_code == 400


# --------------------------------------------------------------------------
# PKCE and the code
# --------------------------------------------------------------------------


def test_pkce_is_mandatory_and_s256_only(client):
    client_id = _register(client).json()["client_id"]
    response = client.get(
        "/api/oauth/authorize",
        params={
            "response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT,
            "code_challenge": "x" * 43, "code_challenge_method": "plain",
        },
        follow_redirects=False,
    )
    assert response.status_code == 302
    error = parse_qs(urlparse(response.headers["location"]).query)["error"][0]
    assert error == "invalid_request"


def test_wrong_verifier_is_refused(client, admin):
    client_id = _register(client).json()["client_id"]
    _, challenge = _pkce()
    handle = _handle_from(_authorize(client, client_id, challenge))
    org_id = client.get(f"/api/oauth/authorization-request/{handle}").json()["organizations"][0]["id"]
    decision = client.post(
        f"/api/oauth/authorization-request/{handle}/decision",
        json={"approve": True, "organization_id": org_id, "scopes": ["documents:read"]},
    )
    code = parse_qs(urlparse(decision.json()["redirect_to"]).query)["code"][0]

    response = client.post(
        "/api/oauth/token",
        data={"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
              "client_id": client_id, "code_verifier": "the-wrong-one"},
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_code_is_single_use(client, admin):
    client_id, verifier, _ = _full_flow(client, admin, scopes=["documents:read"])
    # The same code cannot be redeemed twice; _full_flow already spent it, so
    # replaying the exchange with a fresh flow's code is what we assert here.
    client_id2 = _register(client).json()["client_id"]
    verifier2, challenge2 = _pkce()
    handle = _handle_from(_authorize(client, client_id2, challenge2))
    org_id = client.get(f"/api/oauth/authorization-request/{handle}").json()["organizations"][0]["id"]
    decision = client.post(
        f"/api/oauth/authorization-request/{handle}/decision",
        json={"approve": True, "organization_id": org_id, "scopes": ["documents:read"]},
    )
    code = parse_qs(urlparse(decision.json()["redirect_to"]).query)["code"][0]
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
            "client_id": client_id2, "code_verifier": verifier2}

    assert client.post("/api/oauth/token", data=form).status_code == 200
    second = client.post("/api/oauth/token", data=form)
    assert second.status_code == 400
    assert second.json()["error"] == "invalid_grant"


def test_redirect_uri_and_client_id_are_required_at_the_token_endpoint(client, admin):
    """Treating them as "checked if present" lets a caller skip two checks by
    omitting the fields."""
    client_id = _register(client).json()["client_id"]
    verifier, challenge = _pkce()
    handle = _handle_from(_authorize(client, client_id, challenge))
    org_id = client.get(f"/api/oauth/authorization-request/{handle}").json()["organizations"][0]["id"]
    decision = client.post(
        f"/api/oauth/authorization-request/{handle}/decision",
        json={"approve": True, "organization_id": org_id, "scopes": ["documents:read"]},
    )
    code = parse_qs(urlparse(decision.json()["redirect_to"]).query)["code"][0]

    response = client.post(
        "/api/oauth/token",
        data={"grant_type": "authorization_code", "code": code, "code_verifier": verifier},
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


# --------------------------------------------------------------------------
# Consent: scopes may only narrow
# --------------------------------------------------------------------------


def test_silence_grants_only_read_scopes(client, admin):
    """A generic client asks for nothing and is offered the catalogue. Granting
    everything on silence is not the answer."""
    _, _, payload = _full_flow(client, admin, scopes=None)
    granted = set(payload["scope"].split())
    assert granted
    assert not any(s.endswith(":write") for s in granted)


def test_user_cannot_widen_beyond_what_was_requested(client, admin):
    """The consent screen may only narrow. Ticking a scope the client never
    asked for must not add it to the grant — the intersection is computed
    server-side and the token endpoint reads it from the claimed row, never from
    the client's request."""
    client_id = _register(client).json()["client_id"]
    verifier, challenge = _pkce()
    handle = _handle_from(_authorize(client, client_id, challenge, scope="documents:read"))
    org_id = client.get(f"/api/oauth/authorization-request/{handle}").json()["organizations"][0]["id"]

    decision = client.post(
        f"/api/oauth/authorization-request/{handle}/decision",
        json={
            "approve": True,
            "organization_id": org_id,
            "scopes": ["documents:read", "accounting:write"],
        },
    )
    assert decision.status_code == 200
    code = parse_qs(urlparse(decision.json()["redirect_to"]).query)["code"][0]

    payload = client.post(
        "/api/oauth/token",
        data={"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
              "client_id": client_id, "code_verifier": verifier},
    ).json()
    assert set(payload["scope"].split()) == {"documents:read"}

    # And the extra scope is not reachable at the MCP either.
    tools = client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Authorization": f"Bearer {payload['access_token']}"},
    ).json()["result"]["tools"]
    assert not any(t["name"] == "cubebooks_accounting_journal" for t in tools)


def test_denying_returns_access_denied_and_no_code(client, admin):
    client_id = _register(client).json()["client_id"]
    _, challenge = _pkce()
    handle = _handle_from(_authorize(client, client_id, challenge))
    decision = client.post(
        f"/api/oauth/authorization-request/{handle}/decision", json={"approve": False}
    )
    assert decision.status_code == 200
    query = parse_qs(urlparse(decision.json()["redirect_to"]).query)
    assert query["error"] == ["access_denied"]
    assert "code" not in query


def test_a_request_can_only_be_answered_once(client, admin):
    client_id = _register(client).json()["client_id"]
    _, challenge = _pkce()
    handle = _handle_from(_authorize(client, client_id, challenge))
    org_id = client.get(f"/api/oauth/authorization-request/{handle}").json()["organizations"][0]["id"]
    body = {"approve": True, "organization_id": org_id, "scopes": ["documents:read"]}

    assert client.post(f"/api/oauth/authorization-request/{handle}/decision", json=body).status_code == 200
    second = client.post(f"/api/oauth/authorization-request/{handle}/decision", json=body)
    assert second.status_code == 409


def test_consenting_for_an_organization_you_do_not_belong_to_is_refused(client, admin):
    """This single value decides whose books the assistant can touch, so it is
    never trusted from the request body."""
    import uuid as _uuid

    client_id = _register(client).json()["client_id"]
    _, challenge = _pkce()
    handle = _handle_from(_authorize(client, client_id, challenge))
    response = client.post(
        f"/api/oauth/authorization-request/{handle}/decision",
        json={"approve": True, "organization_id": str(_uuid.uuid4()), "scopes": ["documents:read"]},
    )
    assert response.status_code == 403


def test_state_is_echoed_on_both_success_and_denial(client, admin):
    client_id = _register(client).json()["client_id"]
    _, challenge = _pkce()
    handle = _handle_from(_authorize(client, client_id, challenge, state="s-123"))
    decision = client.post(
        f"/api/oauth/authorization-request/{handle}/decision", json={"approve": False}
    )
    query = parse_qs(urlparse(decision.json()["redirect_to"]).query)
    assert query["state"] == ["s-123"]
    # RFC 9207: we name ourselves so the client can detect a mix-up.
    assert query["iss"]


def test_expired_or_unknown_handle_is_404(client, admin):
    assert client.get("/api/oauth/authorization-request/nope").status_code == 404


# --------------------------------------------------------------------------
# Audience binding
# --------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["https://elsewhere.example/mcp", "https://erp.example/other"])
def test_a_token_for_another_resource_is_refused(client, admin, bad):
    client_id = _register(client).json()["client_id"]
    _, challenge = _pkce()
    response = client.get(
        "/api/oauth/authorize",
        params={
            "response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT,
            "code_challenge": challenge, "code_challenge_method": "S256", "resource": bad,
        },
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert parse_qs(urlparse(response.headers["location"]).query)["error"] == ["invalid_target"]


@pytest.mark.anyio
async def test_audit_rows_fit_their_columns(client, admin):
    """SQLite ignores VARCHAR lengths; MySQL does not.

    `audit_log.entity_id` is String(40) and an OAuth `client_id` is 43 chars, so
    writing one there raised "Data too long for column 'entity_id'" in
    production while the whole suite stayed green here. This test recreates the
    check the test database will not do for us: after exercising the flow, every
    audit row must fit the column it lives in.
    """
    from sqlalchemy import select

    from app.db.models.documents import AuditLog
    from app.db.session import async_session
    from app.db.tenancy import untenanted

    _full_flow(client, admin, scopes=["documents:read"])

    limits = {
        column.name: column.type.length
        for column in AuditLog.__table__.columns
        if getattr(column.type, "length", None)
    }

    async with async_session() as db:
        with untenanted():
            rows = (await db.execute(select(AuditLog))).scalars().all()

    assert rows
    for row in rows:
        for name, limit in limits.items():
            value = getattr(row, name, None)
            if isinstance(value, str):
                assert len(value) <= limit, (
                    f"audit_log.{name} = {value!r} ({len(value)} chars) supera "
                    f"String({limit}); MySQL lo rechazaría con 'Data too long'"
                )


def test_an_oversized_state_is_refused_instead_of_500ing(client):
    """`state` is opaque and client-controlled and lands in a String(500).

    Unbounded it reaches the INSERT and MySQL answers "Data too long" — a 500 on
    a public endpoint that SQLite would never reveal, since it ignores VARCHAR
    lengths. Same failure class as the `audit_log.entity_id` bug.
    """
    from app.db.models.oauth import OAuthAuthorizationRequest
    from app.modules.oauth.service import MAX_STATE_LENGTH

    # The guard must never be looser than the column it protects.
    column = OAuthAuthorizationRequest.__table__.columns["state"]
    assert MAX_STATE_LENGTH <= column.type.length

    client_id = _register(client).json()["client_id"]
    _, challenge = _pkce()
    response = _authorize(
        client, client_id, challenge, state="x" * (MAX_STATE_LENGTH + 1)
    )
    assert response.status_code == 302
    query = parse_qs(urlparse(response.headers["location"]).query)
    assert query["error"] == ["invalid_request"]
    # The oversized value is not echoed back.
    assert "state" not in query

    # And one right at the limit still works.
    ok = _authorize(client, client_id, challenge, state="x" * MAX_STATE_LENGTH)
    assert ok.status_code == 302
    assert "request=" in ok.headers["location"]


@pytest.mark.anyio
async def test_the_purge_removes_junk_and_keeps_what_matters(client, admin):
    """`/authorize` and `/register` are anonymous and nothing else deletes from
    their tables, so they only grow. The purge must be conservative: a client
    that ever produced a grant, or one still inside its grace window, is part of
    somebody's history and stays."""
    from datetime import timedelta

    from sqlalchemy import select

    from app.db.base import utcnow
    from app.db.models.oauth import OAuthAuthorizationRequest, OAuthClient
    from app.db.session import async_session
    from app.modules.oauth.tasks import CLIENT_GRACE, REQUEST_GRACE, purge_oauth_flow_rows

    # A live grant, so its client must survive.
    kept_client_id, _, _ = _full_flow(client, admin, scopes=["documents:read"])
    # A fresh anonymous client, inside the grace window: must survive.
    young_client_id = _register(client).json()["client_id"]
    # An old, never-used, never-granted anonymous client: must go.
    old_client_id = _register(client).json()["client_id"]
    # A long-expired pending request: must go.
    _, challenge = _pkce()
    stale_handle = _handle_from(_authorize(client, young_client_id, challenge))

    async with async_session() as db:
        old = (
            await db.execute(select(OAuthClient).where(OAuthClient.client_id == old_client_id))
        ).scalar_one()
        old.created_at = utcnow() - CLIENT_GRACE - timedelta(days=1)
        stale = (
            await db.execute(
                select(OAuthAuthorizationRequest).where(
                    OAuthAuthorizationRequest.handle == stale_handle
                )
            )
        ).scalar_one()
        stale.expires_at = utcnow() - REQUEST_GRACE - timedelta(days=1)
        await db.commit()

    await purge_oauth_flow_rows()

    async with async_session() as db:
        surviving = {
            c.client_id
            for c in (await db.execute(select(OAuthClient))).scalars().all()
        }
        handles = {
            r.handle
            for r in (await db.execute(select(OAuthAuthorizationRequest))).scalars().all()
        }

    assert kept_client_id in surviving, "un cliente con grant no es basura"
    assert young_client_id in surviving, "dentro del periodo de gracia"
    assert old_client_id not in surviving
    assert stale_handle not in handles
