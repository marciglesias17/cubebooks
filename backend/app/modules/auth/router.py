import html
import secrets
import uuid
from datetime import timedelta

import pyotp
from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.audit import audit
from app.core.config import get_infra
from app.core.deps import (
    effective_role,
    get_current_user,
    get_current_user_optional_org,
    require_role,
)
from app.core.errors import ConflictError, InvalidStateError, NotFoundError
from app.core.ratelimit import _client_ip, rate_limit
from app.core.security import create_token, decode_token, hash_password, verify_password
from app.core.turnstile import verify_turnstile
from app.db.base import utcnow
from app.db.models.orgs import Organization, OrganizationMember
from app.db.models.tokens import UserToken, UserTokenKind
from app.db.models.totp import UserTotpRecoveryCode
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.modules.auth.emailer import mark_email_verified, send_user_email
from app.modules.auth.qr import otpauth_qr_svg
from app.modules.auth.schemas import (
    ChangePasswordRequest,
    ForgotPasswordRequest,
    LoginRequest,
    MeOut,
    OrgMembershipOut,
    PasswordResetInfoOut,
    RecoveryCodesOut,
    RecoveryCodesRequest,
    ResetPasswordRequest,
    TotpDisableRequest,
    TotpEnableOut,
    TotpEnableRequest,
    TotpSetupOut,
    TotpSetupRequest,
    TotpStatusOut,
    UserCreate,
    UserOut,
    UserUpdate,
)

router = APIRouter(prefix="/auth", tags=["auth"])
users_router = APIRouter(prefix="/users", tags=["users"])

def _user_out(user: User) -> UserOut:
    # Role shown is the effective one (membership in the active organization)
    return UserOut(
        id=user.id, email=user.email, name=user.name, role=effective_role(user),
        is_active=user.is_active, has_totp=bool(user.totp_secret),
        email_verified=user.email_verified_at is not None,
    )



def _set_auth_cookies(response: Response, user: User) -> None:
    infra = get_infra()
    # Secure must reflect the real scheme, not the environment: Safari drops
    # Secure cookies on plain http (even localhost), which silently breaks
    # login. Behind the HTTPS proxy public_url is https and the flag is on.
    secure = infra.public_url.startswith("https")
    response.set_cookie(
        "access_token", create_token(user.id, user.role.value, "access"),
        httponly=True, samesite="lax", secure=secure,
        max_age=infra.access_token_minutes * 60,
    )
    response.set_cookie(
        "refresh_token", create_token(user.id, user.role.value, "refresh"),
        httponly=True, samesite="lax", secure=secure, path="/api/auth/refresh",
        max_age=infra.refresh_token_days * 86400,
    )


@router.get("/config")
async def public_config():
    """Public settings the login page needs before anyone is signed in."""
    infra = get_infra()
    # Same rule as verify_turnstile: the widget only exists with both values.
    sitekey = infra.turnstile_sitekey if infra.turnstile_secret else ""
    return {"turnstile_site_key": sitekey or None}


@router.post("/login", response_model=UserOut)
async def login(
    body: LoginRequest, request: Request, response: Response,
    db: AsyncSession = Depends(get_db),
    _rl: None = Depends(rate_limit("login", 10, 300)),
):
    # Bot check first, so a failed challenge never triggers a password/DB lookup.
    # No-op when the Turnstile secret is unset (dev/tests).
    if not await verify_turnstile(body.turnstile_token, _client_ip(request)):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Verificación anti-bot fallida")
    user = (await db.execute(select(User).where(User.email == body.email))).scalar_one_or_none()
    if user is None or not user.is_active or not verify_password(body.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid credentials")
    if user.totp_secret:
        ok = bool(body.totp_code) and pyotp.TOTP(user.totp_secret).verify(
            body.totp_code, valid_window=1
        )
        if not ok and body.recovery_code:
            ok = await _consume_recovery_code(db, user, body.recovery_code)
        if not ok:
            # The literal must keep saying "TOTP": the login page keys the
            # second-factor step off this message (login/page.tsx).
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "TOTP code required or invalid")
    _set_auth_cookies(response, user)
    await audit(db, user_id=user.id, entity="user", entity_id=user.id, action="login")
    await db.commit()
    return _user_out(user)


@router.post("/refresh", response_model=UserOut)
async def refresh(
    response: Response,
    db: AsyncSession = Depends(get_db),
    refresh_token: str | None = Cookie(default=None),
):
    if not refresh_token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "No refresh token")
    try:
        payload = decode_token(refresh_token, "refresh")
    except Exception as exc:  # PyJWTError and friends
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid refresh token") from exc
    user = await db.get(User, uuid.UUID(payload["sub"]))
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User disabled")
    _set_auth_cookies(response, user)
    return _user_out(user)


@router.post("/logout")
async def logout(response: Response):
    response.delete_cookie("access_token")
    response.delete_cookie("refresh_token", path="/api/auth/refresh")
    return {"ok": True}


@router.get("/me", response_model=MeOut)
async def me(
    user: User = Depends(get_current_user_optional_org),
    db: AsyncSession = Depends(get_db),
):
    """Works for org-less users too (organizations=[], active_* null) so the
    frontend can show onboarding instead of a hard 403."""
    rows = (await db.execute(
        select(OrganizationMember, Organization)
        .join(Organization, Organization.id == OrganizationMember.organization_id)
        .where(OrganizationMember.user_id == user.id)
        .order_by(OrganizationMember.created_at)
    )).all()
    # With a membership the dependency healed active_organization_id to a real
    # one, so it is present in rows; without any membership `active` is None.
    active = next(
        (org for _, org in rows if org.id == user.active_organization_id), None
    )
    return MeOut(
        **_user_out(user).model_dump(),
        is_superadmin=user.is_superadmin,
        organizations=[
            OrgMembershipOut(id=org.id, name=org.name, kind=org.kind, role=m.role)
            for m, org in rows
        ],
        active_organization_id=active.id if active else None,
        active_organization_kind=active.kind if active else None,
    )


# ---- Password change / recovery & email verification ----

PASSWORD_RESET_LIFETIME = timedelta(hours=2)
EMAIL_VERIFY_LIFETIME = timedelta(hours=48)


def _mask_email(email: str) -> str:
    """m***@example.com — enough for the user to recognize the account."""
    local, _, domain = email.partition("@")
    return f"{local[:1]}***@{domain}"


def _issue_token(db: AsyncSession, user: User, kind: UserTokenKind, lifetime: timedelta) -> UserToken:
    row = UserToken(
        user_id=user.id, kind=kind,
        token=secrets.token_urlsafe(32),
        expires_at=utcnow() + lifetime,
    )
    db.add(row)
    return row


async def _get_usable_token(db: AsyncSession, token: str, kind: UserTokenKind) -> UserToken:
    """Fetch a token by value+kind; 422 when unknown, already used or expired."""
    row = (await db.execute(
        select(UserToken).where(UserToken.token == token, UserToken.kind == kind)
    )).scalar_one_or_none()
    if row is None or row.used_at is not None:
        raise InvalidStateError("El enlace no es válido o ya se ha utilizado")
    if row.expires_at < utcnow():
        raise InvalidStateError("El enlace ha caducado — solicita uno nuevo")
    return row


@router.post("/change-password")
async def change_password(
    body: ChangePasswordRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Current password is incorrect")
    user.password_hash = hash_password(body.new_password)
    await audit(db, user_id=user.id, entity="user", entity_id=user.id, action="password_change")
    await db.commit()
    return {"ok": True}


@router.post("/forgot-password")
async def forgot_password(
    body: ForgotPasswordRequest, db: AsyncSession = Depends(get_db),
    _rl: None = Depends(rate_limit("forgot", 5, 900)),
):
    """Public. Unknown emails still get {ok: true} (no account enumeration).

    For a known account the reset email must actually go out, so a missing
    SMTP configuration surfaces as the emailer's 422 instead of silently
    stranding the user.
    """
    user = (await db.execute(select(User).where(User.email == body.email))).scalar_one_or_none()
    if user is None or not user.is_active:
        return {"ok": True}
    row = _issue_token(db, user, UserTokenKind.password_reset, PASSWORD_RESET_LIFETIME)
    reset_url = f"{get_infra().public_url}/reset-password/{row.token}"
    safe_name = html.escape(user.name)
    await send_user_email(
        db, user,
        subject="Restablece tu contraseña de CubeBooks",
        html=(
            f"<p>Hola {safe_name},</p>"
            f"<p>Hemos recibido una solicitud para restablecer tu contraseña.</p>"
            f'<p><a href="{reset_url}">Elegir una contraseña nueva</a> '
            f"(el enlace caduca en 2 horas).</p>"
            f"<p>Si no has sido tú, puedes ignorar este correo.</p>"
        ),
    )
    await audit(db, user_id=user.id, entity="user", entity_id=user.id,
                action="password_reset_request")
    await db.commit()
    return {"ok": True}


@router.get("/password-reset/{token}", response_model=PasswordResetInfoOut)
async def password_reset_info(token: str, db: AsyncSession = Depends(get_db)):
    """Public token check so the reset form can render a helpful state."""
    row = (await db.execute(
        select(UserToken).where(
            UserToken.token == token, UserToken.kind == UserTokenKind.password_reset
        )
    )).scalar_one_or_none()
    if row is None or row.used_at is not None:
        return PasswordResetInfoOut(valid=False)
    if row.expires_at < utcnow():
        return PasswordResetInfoOut(valid=False, expired=True)
    user = await db.get(User, row.user_id)
    return PasswordResetInfoOut(valid=True, email=_mask_email(user.email))


@router.post("/password-reset/{token}")
async def reset_password(
    token: str, body: ResetPasswordRequest, db: AsyncSession = Depends(get_db),
    _rl: None = Depends(rate_limit("reset", 10, 900)),
):
    """Public. Consumes the token (single-use) and sets the new password."""
    row = await _get_usable_token(db, token, UserTokenKind.password_reset)
    user = await db.get(User, row.user_id)
    if user is None or not user.is_active:
        raise InvalidStateError("El enlace no es válido o ya se ha utilizado")
    user.password_hash = hash_password(body.password)
    row.used_at = utcnow()
    await audit(db, user_id=user.id, entity="user", entity_id=user.id, action="password_reset")
    await db.commit()
    return {"ok": True}


@router.post("/send-verification")
async def send_verification(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    if user.email_verified_at is not None:
        raise InvalidStateError("El email ya está verificado")
    row = _issue_token(db, user, UserTokenKind.email_verify, EMAIL_VERIFY_LIFETIME)
    verify_url = f"{get_infra().public_url}/verify-email/{row.token}"
    safe_name = html.escape(user.name)
    await send_user_email(
        db, user,
        subject="Verifica tu email en CubeBooks",
        html=(
            f"<p>Hola {safe_name},</p>"
            f"<p>Confirma que esta dirección de correo es tuya.</p>"
            f'<p><a href="{verify_url}">Verificar mi email</a> '
            f"(el enlace caduca en 48 horas).</p>"
            f"<p>Si no has sido tú, puedes ignorar este correo.</p>"
        ),
    )
    await db.commit()
    return {"ok": True}


@router.post("/verify-email/{token}")
async def verify_email(token: str, db: AsyncSession = Depends(get_db)):
    """Public. Consumes the token (single-use) and marks the email verified."""
    row = await _get_usable_token(db, token, UserTokenKind.email_verify)
    user = await db.get(User, row.user_id)
    if user is None or not user.is_active:
        raise InvalidStateError("El enlace no es válido o ya se ha utilizado")
    mark_email_verified(user)
    row.used_at = utcnow()
    await audit(db, user_id=user.id, entity="user", entity_id=user.id, action="email_verify")
    await db.commit()
    return {"ok": True}


# ---- Two-factor authentication (TOTP) ----

TOTP_PENDING_LIFETIME = timedelta(minutes=10)
RECOVERY_CODE_COUNT = 10
# No I/O/0/1: recovery codes get read off a screen and typed by hand.
_RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
# Its own bucket, so failed enrolment attempts never eat the login allowance.
_totp_rate_limit = rate_limit("totp", 20, 300)


def _normalize_recovery_code(raw: str) -> str:
    """Canonical form: what gets hashed. Users retype these from paper, so
    accept any casing and the display dashes/spaces."""
    return raw.strip().upper().replace("-", "").replace(" ", "")


def _format_recovery_code(code: str) -> str:
    return f"{code[:5]}-{code[5:]}"


async def _issue_recovery_codes(db: AsyncSession, user: User) -> list[str]:
    """Replace every code the user has with a fresh batch. Returns the
    plaintext for one-time display; only hashes are persisted.

    Argon2 runs in a worker thread: ten hashes cost ~300 ms and the API is a
    single event loop, so doing them inline stalls every concurrent request.
    """
    await db.execute(
        delete(UserTotpRecoveryCode).where(UserTotpRecoveryCode.user_id == user.id)
    )
    codes = [
        "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(10))
        for _ in range(RECOVERY_CODE_COUNT)
    ]
    hashes = await run_in_threadpool(lambda: [hash_password(c) for c in codes])
    for code_hash in hashes:
        db.add(UserTotpRecoveryCode(user_id=user.id, code_hash=code_hash))
    return [_format_recovery_code(c) for c in codes]


def _match_recovery_hash(candidate: str, hashes: list[str]) -> int | None:
    """Index of the row matching `candidate`, or None. Sync on purpose: the
    whole loop is handed to a worker thread in one go."""
    for index, code_hash in enumerate(hashes):
        try:
            if verify_password(candidate, code_hash):
                return index
        except Exception:
            continue  # a corrupt hash must not turn a bad login into a 500
    return None


async def _consume_recovery_code(db: AsyncSession, user: User, raw: str) -> bool:
    """Spend a recovery code. Called from /login, where no organization is in
    context — which is why UserTotpRecoveryCode is not tenant-scoped."""
    candidate = _normalize_recovery_code(raw)
    if not candidate:
        return False
    rows = (await db.execute(
        select(UserTotpRecoveryCode).where(
            UserTotpRecoveryCode.user_id == user.id,
            UserTotpRecoveryCode.used_at.is_(None),
        )
    )).scalars().all()
    if not rows:
        return False
    # Up to ten argon2 verifications: off the event loop, as above.
    index = await run_in_threadpool(
        _match_recovery_hash, candidate, [row.code_hash for row in rows]
    )
    if index is None:
        return False
    rows[index].used_at = utcnow()
    await audit(db, user_id=user.id, entity="user", entity_id=user.id,
                action="totp_recovery_used")
    return True


async def _check_password(user: User, password: str) -> bool:
    """Argon2 verify off the event loop (~30 ms each)."""
    return await run_in_threadpool(verify_password, password, user.password_hash)


async def _require_active_totp(user: User, password: str) -> None:
    """Shared gate for the operations that change an active second factor:
    the factor must be on and the password must be right."""
    if not user.totp_secret:
        raise InvalidStateError("No tienes la verificación en dos pasos activada")
    if not await _check_password(user, password):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Current password is incorrect")


async def _clear_totp(db: AsyncSession, user: User) -> None:
    """Take the second factor off an account and destroy every secret behind
    it: the active secret, the recovery codes, and any enrolment row still
    holding the plaintext seed in user_tokens."""
    user.totp_secret = None
    await db.execute(
        delete(UserTotpRecoveryCode).where(UserTotpRecoveryCode.user_id == user.id)
    )
    await db.execute(
        delete(UserToken).where(
            UserToken.user_id == user.id,
            UserToken.kind == UserTokenKind.totp_pending,
        )
    )


async def _pending_totp_secret(db: AsyncSession, user: User) -> UserToken:
    row = (await db.execute(
        select(UserToken)
        .where(
            UserToken.user_id == user.id,
            UserToken.kind == UserTokenKind.totp_pending,
            UserToken.used_at.is_(None),
        )
        .order_by(UserToken.created_at.desc())
    )).scalars().first()
    if row is None or row.expires_at < utcnow():
        raise InvalidStateError(
            "La configuración ha caducado — vuelve a empezar para obtener un código QR nuevo"
        )
    return row


@router.get("/totp/status", response_model=TotpStatusOut)
async def totp_status(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    remaining = 0
    if user.totp_secret:
        remaining = (await db.execute(
            select(func.count())
            .select_from(UserTotpRecoveryCode)
            .where(
                UserTotpRecoveryCode.user_id == user.id,
                UserTotpRecoveryCode.used_at.is_(None),
            )
        )).scalar() or 0
    return TotpStatusOut(enabled=bool(user.totp_secret), recovery_codes_remaining=remaining)


@router.post("/totp/setup", response_model=TotpSetupOut)
async def totp_setup(
    body: TotpSetupRequest,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
    _rl: None = Depends(_totp_rate_limit),
):
    """Issue a secret to enrol with; /totp/enable confirms it.

    The secret is parked in user_tokens, never on the user row: starting (or
    abandoning) an enrolment must not disturb a second factor already in use.

    Password-gated, and that gate is what protects the whole enrolment: a
    stolen session that could enrol its own authenticator would lock the real
    owner out permanently, which is worse than being unable to remove the
    factor. /totp/enable needs no separate password because the only way to
    obtain a pending secret is through this endpoint.
    """
    if user.totp_secret:
        raise ConflictError("Ya tienes la verificación en dos pasos activada — desactívala primero")
    if not await _check_password(user, body.password):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Current password is incorrect")
    # Supersede any earlier attempt so only the QR on screen can be confirmed.
    await db.execute(
        delete(UserToken).where(
            UserToken.user_id == user.id,
            UserToken.kind == UserTokenKind.totp_pending,
        )
    )
    secret = pyotp.random_base32()
    db.add(UserToken(
        user_id=user.id, kind=UserTokenKind.totp_pending, token=secret,
        expires_at=utcnow() + TOTP_PENDING_LIFETIME,
    ))
    await audit(db, user_id=user.id, entity="user", entity_id=user.id, action="totp_setup")
    await db.commit()
    uri = pyotp.TOTP(secret).provisioning_uri(name=user.email, issuer_name="CubeBooks")
    return TotpSetupOut(secret=secret, otpauth_uri=uri, qr_svg=otpauth_qr_svg(uri))


@router.post("/totp/enable", response_model=TotpEnableOut)
async def totp_enable(
    body: TotpEnableRequest,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
    _rl: None = Depends(_totp_rate_limit),
):
    """Confirm enrolment with a live code and hand back the recovery codes."""
    if user.totp_secret:
        raise ConflictError("Ya tienes la verificación en dos pasos activada — desactívala primero")
    row = await _pending_totp_secret(db, user)
    if not pyotp.TOTP(row.token).verify(body.code, valid_window=1):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid TOTP code")
    user.totp_secret = row.token
    # Drop the enrolment row rather than marking it used: it holds the secret
    # in plaintext, and once the factor is live users.totp_secret is the only
    # copy that should exist.
    await db.delete(row)
    codes = await _issue_recovery_codes(db, user)
    await audit(db, user_id=user.id, entity="user", entity_id=user.id, action="totp_enable")
    await db.commit()
    return TotpEnableOut(recovery_codes=codes)


@router.post("/totp/disable")
async def totp_disable(
    body: TotpDisableRequest,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
    _rl: None = Depends(_totp_rate_limit),
):
    """Password-gated: a hijacked session must not be able to strip the factor."""
    await _require_active_totp(user, body.password)
    await _clear_totp(db, user)
    await audit(db, user_id=user.id, entity="user", entity_id=user.id, action="totp_disable")
    await db.commit()
    return {"ok": True}


@router.post("/totp/recovery-codes", response_model=RecoveryCodesOut)
async def totp_regenerate_recovery_codes(
    body: RecoveryCodesRequest,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
    _rl: None = Depends(_totp_rate_limit),
):
    """New batch, shown once. Every previous code stops working immediately."""
    await _require_active_totp(user, body.password)
    codes = await _issue_recovery_codes(db, user)
    await audit(db, user_id=user.id, entity="user", entity_id=user.id,
                action="totp_recovery_regen")
    await db.commit()
    return RecoveryCodesOut(recovery_codes=codes)


# ---- User management (admin only) ----


@users_router.get("", response_model=list[UserOut])
async def list_users(
    _: User = Depends(require_role(UserRole.admin)), db: AsyncSession = Depends(get_db)
):
    # User is a GLOBAL table (no TenantMixin), so scope to members of the admin's
    # active organization by hand — otherwise a per-org admin sees every user on
    # the whole platform.
    from app.db.models.orgs import OrganizationMember
    from app.db.tenancy import require_current_org

    users = (await db.execute(
        select(User)
        .join(OrganizationMember, OrganizationMember.user_id == User.id)
        .where(OrganizationMember.organization_id == require_current_org())
        .order_by(User.created_at)
    )).scalars().all()
    return [_user_out(u) for u in users]


@users_router.post("", response_model=UserOut, status_code=201)
async def create_user(
    body: UserCreate,
    admin: User = Depends(require_role(UserRole.admin)),
    db: AsyncSession = Depends(get_db),
):
    exists = (
        await db.execute(select(func.count()).select_from(User).where(User.email == body.email))
    ).scalar()
    if exists:
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")
    user = User(
        email=body.email, name=body.name,
        password_hash=hash_password(body.password), role=body.role,
    )
    db.add(user)
    await db.flush()
    # Membership in the creator's active organization (source of truth for role)
    from app.db.models.orgs import OrganizationMember
    from app.db.tenancy import require_current_org

    db.add(OrganizationMember(
        organization_id=require_current_org(), user_id=user.id, role=body.role,
    ))
    user.active_organization_id = require_current_org()
    await audit(db, user_id=admin.id, entity="user", entity_id=user.id, action="create",
                after={"email": user.email, "role": user.role.value})
    await db.commit()
    return _user_out(user)


@users_router.patch("/{user_id}", response_model=UserOut)
async def update_user(
    user_id: uuid.UUID,
    body: UserUpdate,
    admin: User = Depends(require_role(UserRole.admin)),
    db: AsyncSession = Depends(get_db),
):
    # User is GLOBAL; a per-org admin may only manage users who are members of
    # their active organization. Verify membership first — otherwise this is a
    # cross-org account takeover (reset any user's password from a throwaway org).
    from app.db.models.orgs import OrganizationMember
    from app.db.tenancy import require_current_org

    membership = (await db.execute(
        select(OrganizationMember).where(
            OrganizationMember.user_id == user_id,
            OrganizationMember.organization_id == require_current_org(),
        )
    )).scalar_one_or_none()
    if membership is None:
        # Do not reveal whether the user exists on another org.
        raise NotFoundError("User not found")
    user = await db.get(User, user_id)
    if user is None:
        raise NotFoundError("User not found")
    before = {"name": user.name, "role": user.role.value, "is_active": user.is_active}
    if body.name is not None:
        user.name = body.name
    if body.password is not None:
        user.password_hash = hash_password(body.password)
    if body.role is not None:
        user.role = body.role
        membership.role = body.role  # keep the active-org membership in sync
    if body.is_active is not None:
        user.is_active = body.is_active
    await audit(db, user_id=admin.id, entity="user", entity_id=user.id, action="update",
                before=before,
                after={"name": user.name, "role": user.role.value, "is_active": user.is_active})
    await db.commit()
    return _user_out(user)


@users_router.post("/{user_id}/reset-totp", response_model=UserOut)
async def reset_user_totp(
    user_id: uuid.UUID,
    admin: User = Depends(require_role(UserRole.admin)),
    db: AsyncSession = Depends(get_db),
):
    """Take the second factor off another account — the only way back in for a
    user who lost both the authenticator and every recovery code.

    Without this the lockout is terminal: /auth/totp/disable needs a session,
    and no session can be obtained without the factor. Same membership check as
    update_user, for the same reason: User is GLOBAL, so a per-org admin must
    not be able to strip 2FA off an account in someone else's organization.
    """
    from app.db.models.orgs import OrganizationMember
    from app.db.tenancy import require_current_org

    membership = (await db.execute(
        select(OrganizationMember).where(
            OrganizationMember.user_id == user_id,
            OrganizationMember.organization_id == require_current_org(),
        )
    )).scalar_one_or_none()
    if membership is None:
        # Do not reveal whether the user exists on another org.
        raise NotFoundError("User not found")
    user = await db.get(User, user_id)
    if user is None:
        raise NotFoundError("User not found")
    if not user.totp_secret:
        raise InvalidStateError("Ese usuario no tiene la verificación en dos pasos activada")
    await _clear_totp(db, user)
    await audit(db, user_id=admin.id, entity="user", entity_id=user.id,
                action="totp_admin_reset", before={"has_totp": True})
    await db.commit()
    return _user_out(user)
