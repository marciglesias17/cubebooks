"""Account self-service flows: password change, password recovery over email
and email verification — all gated on an organization-level SMTP account.

This file runs first in the suite (alphabetical order), so it cleans up after
itself: the SMTP account it creates is deactivated at the end and the client
is left logged in as the bootstrap admin.
"""

import re

import app.modules.auth.emailer as auth_emailer
from app.modules.auth.emailer import NO_SMTP_MESSAGE

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "test-password-123"

USER = {"email": "flows.user@example.com", "name": "Flows User"}
FIRST_PASSWORD = "flows-password-1"
CHANGED_PASSWORD = "flows-password-2"
RESET_PASSWORD = "flows-password-3"


def _login(client, email, password):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def _login_ok(client, email, password):
    response = _login(client, email, password)
    assert response.status_code == 200, response.text
    return response.json()


def _capture_deliveries(monkeypatch):
    """Stub the raw SMTP delivery; returns the list of captured messages."""
    sent = []

    async def fake_deliver(account, message):
        sent.append((account, message))

    monkeypatch.setattr(auth_emailer, "_deliver", fake_deliver)
    return sent


def _extract_token(message, path):
    html = message.get_body(preferencelist=("html",)).get_content()
    match = re.search(rf"/{path}/([A-Za-z0-9_-]+)", html)
    assert match, html
    return match.group(1)


def _force_expiry(token):
    """Backdate a token straight in the DB (no API for this on purpose)."""
    import asyncio
    from datetime import timedelta

    from sqlalchemy import select

    from app.db.base import utcnow
    from app.db.models.tokens import UserToken
    from app.db.session import async_session

    async def _update():
        async with async_session() as db:
            row = (await db.execute(
                select(UserToken).where(UserToken.token == token)
            )).scalar_one()
            row.expires_at = utcnow() - timedelta(minutes=1)
            await db.commit()

    asyncio.run(_update())


def test_change_password_happy_and_wrong_current(client, admin):
    _login_ok(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    created = client.post("/api/users", json={
        "email": USER["email"], "name": USER["name"],
        "password": FIRST_PASSWORD, "role": "readonly",
    })
    assert created.status_code == 201, created.text
    assert created.json()["email_verified"] is False

    _login_ok(client, USER["email"], FIRST_PASSWORD)

    wrong = client.post("/api/auth/change-password", json={
        "current_password": "definitely-not-it", "new_password": CHANGED_PASSWORD,
    })
    assert wrong.status_code == 401, wrong.text

    short = client.post("/api/auth/change-password", json={
        "current_password": FIRST_PASSWORD, "new_password": "short",
    })
    assert short.status_code == 422, short.text

    ok = client.post("/api/auth/change-password", json={
        "current_password": FIRST_PASSWORD, "new_password": CHANGED_PASSWORD,
    })
    assert ok.status_code == 200, ok.text
    assert ok.json() == {"ok": True}

    assert _login(client, USER["email"], FIRST_PASSWORD).status_code == 401
    _login_ok(client, USER["email"], CHANGED_PASSWORD)


def test_forgot_password_without_smtp(client, admin):
    client.cookies.clear()

    # Unknown emails never reveal anything — not even the missing SMTP setup
    unknown = client.post("/api/auth/forgot-password", json={"email": "ghost@example.com"})
    assert unknown.status_code == 200, unknown.text
    assert unknown.json() == {"ok": True}

    # A known account without any usable SMTP fails loudly in Spanish
    known = client.post("/api/auth/forgot-password", json={"email": USER["email"]})
    assert known.status_code == 422, known.text
    assert known.json()["detail"] == NO_SMTP_MESSAGE


def test_password_reset_end_to_end(client, admin, monkeypatch):
    _login_ok(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    smtp = client.post("/api/settings/smtp", json={
        "name": "Flows SMTP", "host": "smtp.flows.invalid", "port": 587,
        "username": "mailer", "password": "mailer-secret",
        "from_addr": "no-reply@flows.example.com", "is_default": True,
    })
    assert smtp.status_code == 201, smtp.text

    sent = _capture_deliveries(monkeypatch)
    client.cookies.clear()

    ok = client.post("/api/auth/forgot-password", json={"email": USER["email"]})
    assert ok.status_code == 200, ok.text
    assert ok.json() == {"ok": True}
    assert len(sent) == 1
    account, message = sent[0]
    assert account.from_addr == "no-reply@flows.example.com"
    assert message["To"] == USER["email"]
    assert message["From"] == "no-reply@flows.example.com"
    token = _extract_token(message, "reset-password")

    # Public token check exposes only a masked address
    info = client.get(f"/api/auth/password-reset/{token}")
    assert info.status_code == 200, info.text
    assert info.json() == {"valid": True, "expired": False, "email": "f***@example.com"}

    # Unknown tokens are invalid but not expired
    garbage = client.get("/api/auth/password-reset/not-a-real-token").json()
    assert garbage == {"valid": False, "expired": False, "email": None}

    # Password policy applies on reset too
    short = client.post(f"/api/auth/password-reset/{token}", json={"password": "short"})
    assert short.status_code == 422, short.text

    done = client.post(f"/api/auth/password-reset/{token}", json={"password": RESET_PASSWORD})
    assert done.status_code == 200, done.text
    assert done.json() == {"ok": True}

    assert _login(client, USER["email"], CHANGED_PASSWORD).status_code == 401
    _login_ok(client, USER["email"], RESET_PASSWORD)
    client.cookies.clear()

    # Single-use: replaying the token is rejected and the check reports it
    replay = client.post(f"/api/auth/password-reset/{token}", json={"password": "another-pass-1"})
    assert replay.status_code == 422, replay.text
    assert client.get(f"/api/auth/password-reset/{token}").json()["valid"] is False

    # Expired tokens are refused on both the check and the reset itself
    again = client.post("/api/auth/forgot-password", json={"email": USER["email"]})
    assert again.status_code == 200, again.text
    expired_token = _extract_token(sent[1][1], "reset-password")
    _force_expiry(expired_token)
    info = client.get(f"/api/auth/password-reset/{expired_token}").json()
    assert info == {"valid": False, "expired": True, "email": None}
    rejected = client.post(f"/api/auth/password-reset/{expired_token}",
                           json={"password": "late-password-1"})
    assert rejected.status_code == 422, rejected.text


def test_email_verification_flow(client, admin, monkeypatch):
    sent = _capture_deliveries(monkeypatch)

    _login_ok(client, USER["email"], RESET_PASSWORD)
    me = client.get("/api/auth/me")
    assert me.status_code == 200, me.text
    assert me.json()["email_verified"] is False

    ok = client.post("/api/auth/send-verification")
    assert ok.status_code == 200, ok.text
    assert len(sent) == 1
    assert sent[0][1]["To"] == USER["email"]
    token = _extract_token(sent[0][1], "verify-email")

    # Verification is public: it happens from the email link, no cookie needed
    client.cookies.clear()
    verified = client.post(f"/api/auth/verify-email/{token}")
    assert verified.status_code == 200, verified.text
    assert verified.json() == {"ok": True}

    # Single-use token
    replay = client.post(f"/api/auth/verify-email/{token}")
    assert replay.status_code == 422, replay.text

    _login_ok(client, USER["email"], RESET_PASSWORD)
    assert client.get("/api/auth/me").json()["email_verified"] is True

    # Asking again once verified is rejected
    again = client.post("/api/auth/send-verification")
    assert again.status_code == 422, again.text


def test_cleanup_leaves_suite_state_pristine(client, admin):
    """Deactivate the fake SMTP account (later tests assume none is usable)
    and leave the shared client logged in as the bootstrap admin."""
    _login_ok(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    accounts = client.get("/api/settings/smtp").json()
    for account in accounts:
        if account["name"] != "Flows SMTP":
            continue
        off = client.put(f"/api/settings/smtp/{account['id']}", json={
            "name": account["name"], "host": account["host"], "port": account["port"],
            "use_tls": account["use_tls"], "username": account["username"],
            "from_addr": account["from_addr"], "reply_to": account["reply_to"],
            "is_default": False, "active": False,
        })
        assert off.status_code == 200, off.text
    refreshed = client.get("/api/settings/smtp").json()
    assert all(not a["active"] for a in refreshed if a["name"] == "Flows SMTP")
