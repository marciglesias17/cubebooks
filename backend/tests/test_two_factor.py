"""Two-factor authentication (TOTP): enrolment, login, recovery codes.

Runs against a dedicated user — never the bootstrap admin. The admin fixture is
session-scoped and dozens of tests log in with it, so leaving a totp_secret on
that row would break files that never touch auth. The last test restores the
shared client to the bootstrap admin in their original organization.

No 429 assertions: rate_limit fails open when Redis is unreachable, which is
the normal state on a test machine.
"""

import asyncio
from urllib.parse import quote

import pyotp
import pytest
from sqlalchemy import select

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "test-password-123"

USER = {"email": "twofa.user@example.com", "name": "TwoFA User"}
PASSWORD = "twofa-password-1"

_state = {}


def _login(client, email, password, **extra):
    return client.post(
        "/api/auth/login", json={"email": email, "password": password, **extra}
    )


def _login_ok(client, email, password, **extra):
    response = _login(client, email, password, **extra)
    assert response.status_code == 200, response.text
    return response.json()


def _code(secret):
    """Generated fresh per call: the suite runs against the real clock."""
    return pyotp.TOTP(secret).now()


def _recovery_row_count(user_email):
    """Rows actually left in user_totp_recovery_codes, used or not."""
    from sqlalchemy import func

    from app.db.models.totp import UserTotpRecoveryCode
    from app.db.models.users import User
    from app.db.session import async_session

    async def _read():
        async with async_session() as db:
            user_id = (await db.execute(
                select(User.id).where(User.email == user_email)
            )).scalar_one()
            return (await db.execute(
                select(func.count())
                .select_from(UserTotpRecoveryCode)
                .where(UserTotpRecoveryCode.user_id == user_id)
            )).scalar()

    return asyncio.run(_read())


def _pending_token_count(user_email):
    """Rows in user_tokens holding a TOTP enrolment secret in plaintext."""
    from sqlalchemy import func

    from app.db.models.tokens import UserToken, UserTokenKind
    from app.db.models.users import User
    from app.db.session import async_session

    async def _read():
        async with async_session() as db:
            user_id = (await db.execute(
                select(User.id).where(User.email == user_email)
            )).scalar_one()
            return (await db.execute(
                select(func.count())
                .select_from(UserToken)
                .where(
                    UserToken.user_id == user_id,
                    UserToken.kind == UserTokenKind.totp_pending,
                )
            )).scalar()

    return asyncio.run(_read())


def _audit_actions(user_email):
    """Audit rows for a user, newest first. Read straight from the DB — the
    audit API is organization-scoped and this user has no useful membership."""
    from app.db.models.documents import AuditLog
    from app.db.models.users import User
    from app.db.session import async_session
    from app.db.tenancy import untenanted

    async def _read():
        async with async_session() as db:
            user_id = (await db.execute(
                select(User.id).where(User.email == user_email)
            )).scalar_one()
            with untenanted():
                rows = (await db.execute(
                    select(AuditLog.action)
                    .where(AuditLog.user_id == user_id)
                    .order_by(AuditLog.created_at.desc())
                )).scalars().all()
            return list(rows)

    return asyncio.run(_read())


@pytest.fixture(scope="module", autouse=True)
def twofa_user(client, admin):
    """Dedicated readonly account; created once for the whole module."""
    _login_ok(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    created = client.post("/api/users", json={
        "email": USER["email"], "name": USER["name"],
        "password": PASSWORD, "role": "readonly",
    })
    assert created.status_code == 201, created.text
    return created.json()


def test_setup_requires_the_account_password(client):
    """A stolen session must not be able to enrol its own authenticator: that
    would lock the real owner out for good, which is worse than being unable
    to remove the factor."""
    _login_ok(client, USER["email"], PASSWORD)

    wrong = client.post("/api/auth/totp/setup", json={"password": "definitely-not-it"})
    assert wrong.status_code == 401, wrong.text
    assert client.post("/api/auth/totp/setup", json={}).status_code == 422

    # And with no pending secret issued, enable has nothing to confirm.
    assert client.post("/api/auth/totp/enable", json={"code": "123456"}).status_code == 422


def test_setup_returns_qr_and_does_not_enable_yet(client):
    _login_ok(client, USER["email"], PASSWORD)

    status = client.get("/api/auth/totp/status")
    assert status.status_code == 200, status.text
    assert status.json() == {"enabled": False, "recovery_codes_remaining": 0}

    setup = client.post("/api/auth/totp/setup", json={"password": PASSWORD})
    assert setup.status_code == 200, setup.text
    body = setup.json()
    assert len(body["secret"]) == 32
    assert body["otpauth_uri"].startswith("otpauth://totp/")
    # The label is percent-encoded by pyotp (twofa.user%40example.com).
    assert quote(USER["email"]) in body["otpauth_uri"]
    assert f"secret={body['secret']}" in body["otpauth_uri"]
    # The QR is rendered from reportlab internals; assert it is a real SVG so a
    # library upgrade that moves the module matrix fails here, not in prod.
    assert body["qr_svg"].startswith("<svg ") and body["qr_svg"].endswith("</svg>")
    assert body["qr_svg"].count("<rect") > 10

    # Still not active: the factor only exists once confirmed.
    assert client.get("/api/auth/totp/status").json()["enabled"] is False
    _state["secret"] = body["secret"]


def test_enable_rejects_bad_code_then_issues_recovery_codes(client):
    _login_ok(client, USER["email"], PASSWORD)

    bad = client.post("/api/auth/totp/enable", json={"code": "000000"})
    assert bad.status_code == 400, bad.text

    # Body must be JSON — the old signature took secret+code as query params,
    # which leaked the secret into access logs and browser history.
    secret = _state["secret"]
    enabled = client.post("/api/auth/totp/enable", json={"code": _code(secret)})
    assert enabled.status_code == 200, enabled.text
    codes = enabled.json()["recovery_codes"]
    assert len(codes) == 10
    assert len(set(codes)) == 10
    assert all(len(c) == 11 and c[5] == "-" for c in codes)
    _state["codes"] = codes

    status = client.get("/api/auth/totp/status").json()
    assert status == {"enabled": True, "recovery_codes_remaining": 10}

    # The enrolment row held the secret in plaintext; once the factor is live
    # users.totp_secret must be the only copy left.
    assert _pending_token_count(USER["email"]) == 0

    # The pending token is single-use: the same enrolment cannot be replayed.
    replay = client.post("/api/auth/totp/enable", json={"code": _code(secret)})
    assert replay.status_code == 409, replay.text


def test_setup_does_not_destroy_an_active_factor(client):
    """The original bug: /totp/setup cleared totp_secret before confirming
    anything, so merely opening the enrolment screen disabled 2FA."""
    _login_ok(client, USER["email"], PASSWORD, totp_code=_code(_state["secret"]))

    again = client.post("/api/auth/totp/setup", json={"password": PASSWORD})
    assert again.status_code == 409, again.text

    assert client.get("/api/auth/totp/status").json()["enabled"] is True
    # And the factor is still enforced at login.
    client.cookies.clear()
    assert _login(client, USER["email"], PASSWORD).status_code == 401


def test_login_requires_the_second_factor(client):
    client.cookies.clear()

    missing = _login(client, USER["email"], PASSWORD)
    assert missing.status_code == 401, missing.text
    # Contract with frontend/app/login/page.tsx, which shows the OTP step only
    # when the error message mentions TOTP. Do not translate this literal.
    assert "totp" in missing.json()["detail"].lower()

    wrong = _login(client, USER["email"], PASSWORD, totp_code="000000")
    assert wrong.status_code == 401, wrong.text

    ok = _login_ok(client, USER["email"], PASSWORD, totp_code=_code(_state["secret"]))
    assert ok["has_totp"] is True


def test_recovery_code_logs_in_once_and_only_once(client):
    client.cookies.clear()
    code = _state["codes"][0]

    ok = _login_ok(client, USER["email"], PASSWORD, recovery_code=code)
    assert ok["email"] == USER["email"]
    assert client.get("/api/auth/totp/status").json()["recovery_codes_remaining"] == 9

    # Replaying a spent code must not authenticate.
    client.cookies.clear()
    replay = _login(client, USER["email"], PASSWORD, recovery_code=code)
    assert replay.status_code == 401, replay.text

    # Accepted regardless of casing and dashes, as typed off paper.
    client.cookies.clear()
    messy = _state["codes"][1].lower().replace("-", " ")
    _login_ok(client, USER["email"], PASSWORD, recovery_code=messy)
    assert client.get("/api/auth/totp/status").json()["recovery_codes_remaining"] == 8

    client.cookies.clear()
    unknown = _login(client, USER["email"], PASSWORD, recovery_code="ZZZZZ-ZZZZZ")
    assert unknown.status_code == 401, unknown.text


def test_regenerating_recovery_codes_invalidates_the_old_batch(client):
    _login_ok(client, USER["email"], PASSWORD, totp_code=_code(_state["secret"]))

    wrong = client.post("/api/auth/totp/recovery-codes", json={"password": "nope"})
    assert wrong.status_code == 401, wrong.text

    fresh = client.post("/api/auth/totp/recovery-codes", json={"password": PASSWORD})
    assert fresh.status_code == 200, fresh.text
    new_codes = fresh.json()["recovery_codes"]
    assert len(new_codes) == 10
    assert not set(new_codes) & set(_state["codes"])
    assert client.get("/api/auth/totp/status").json()["recovery_codes_remaining"] == 10

    # An unspent code from the previous batch no longer works.
    client.cookies.clear()
    stale = _login(client, USER["email"], PASSWORD, recovery_code=_state["codes"][5])
    assert stale.status_code == 401, stale.text
    _state["codes"] = new_codes


def test_disable_is_password_gated_and_clears_recovery_codes(client):
    _login_ok(client, USER["email"], PASSWORD, totp_code=_code(_state["secret"]))

    wrong = client.post("/api/auth/totp/disable", json={"password": "nope"})
    assert wrong.status_code == 401, wrong.text
    assert client.get("/api/auth/totp/status").json()["enabled"] is True

    ok = client.post("/api/auth/totp/disable", json={"password": PASSWORD})
    assert ok.status_code == 200, ok.text
    assert ok.json() == {"ok": True}
    assert client.get("/api/auth/totp/status").json() == {
        "enabled": False, "recovery_codes_remaining": 0,
    }

    # Login no longer asks for a second factor...
    client.cookies.clear()
    assert _login_ok(client, USER["email"], PASSWORD)["has_totp"] is False
    # ...and the codes are really gone from the table. Asserted against the DB
    # on purpose: /totp/status reports 0 whenever the factor is off, so it
    # would read 0 even if the rows had been left behind.
    assert _recovery_row_count(USER["email"]) == 0
    assert _pending_token_count(USER["email"]) == 0

    # Disabling twice is a no-op error, not a 500.
    _login_ok(client, USER["email"], PASSWORD)
    repeat = client.post("/api/auth/totp/disable", json={"password": PASSWORD})
    assert repeat.status_code == 422, repeat.text


def test_admin_can_reset_a_locked_out_user(client, twofa_user):
    """The way back in for someone who lost both the phone and the codes:
    without it the lockout is terminal, since /totp/disable needs a session
    that cannot be obtained without the factor."""
    _login_ok(client, USER["email"], PASSWORD)
    secret = client.post(
        "/api/auth/totp/setup", json={"password": PASSWORD}
    ).json()["secret"]
    assert client.post(
        "/api/auth/totp/enable", json={"code": _code(secret)}
    ).status_code == 200
    client.cookies.clear()
    assert _login(client, USER["email"], PASSWORD).status_code == 401

    _login_ok(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    reset = client.post(f"/api/users/{twofa_user['id']}/reset-totp")
    assert reset.status_code == 200, reset.text
    assert reset.json()["has_totp"] is False

    # Every secret behind the factor is gone, not just the flag.
    assert _recovery_row_count(USER["email"]) == 0
    assert _pending_token_count(USER["email"]) == 0

    client.cookies.clear()
    assert _login_ok(client, USER["email"], PASSWORD)["has_totp"] is False

    # Resetting a user who has no factor is a 422, not a silent no-op.
    _login_ok(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    assert client.post(f"/api/users/{twofa_user['id']}/reset-totp").status_code == 422

    actions = _audit_actions(ADMIN_EMAIL)
    assert "totp_admin_reset" in actions, actions


def test_operations_are_audited(client):
    actions = _audit_actions(USER["email"])
    for expected in (
        "totp_setup", "totp_enable", "totp_recovery_used",
        "totp_recovery_regen", "totp_disable",
    ):
        assert expected in actions, actions


def test_leave_session_as_bootstrap_admin(client, admin):
    """Later test files expect the shared client logged in as the bootstrap
    admin with their original active organization."""
    _login_ok(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    me = client.get("/api/auth/me").json()
    assert me["email"] == ADMIN_EMAIL
    assert me["has_totp"] is False
