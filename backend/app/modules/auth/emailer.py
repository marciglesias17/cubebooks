"""Account emails (password reset, email verification) via panel SMTP.

Users are global but SMTP accounts are per-organization, so the sender is
resolved through the tenant machinery:

- authenticated flows already run inside the active organization's tenant
  context, so the plain scoped lookup applies;
- the public forgot-password flow has no tenant context — we iterate the
  user's organization memberships inside `tenant_context(org)` until one of
  them has an active (preferably default) SMTP account.

If no organization can send email, an InvalidStateError (HTTP 422) with a
Spanish, user-facing message is raised.
"""

from email.message import EmailMessage

import aiosmtplib
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt_secret
from app.core.errors import InvalidStateError
from app.db.base import utcnow
from app.db.models.orgs import OrganizationMember
from app.db.models.settings import SmtpAccount
from app.db.models.users import User
from app.db.tenancy import current_org, tenant_context
from app.modules.invoicing.emailer import NO_SMTP_MESSAGE


async def _find_active_smtp(db: AsyncSession) -> SmtpAccount | None:
    """Active SMTP account of the org in the current tenant context, if any."""
    stmt = select(SmtpAccount).where(SmtpAccount.active.is_(True)).order_by(
        SmtpAccount.is_default.desc(), SmtpAccount.created_at
    )
    return (await db.execute(stmt)).scalars().first()


async def _resolve_smtp(db: AsyncSession, user: User) -> SmtpAccount | None:
    """SMTP account from the current tenant context, else from any of the
    user's organizations (public flows carry no tenant context)."""
    checked = current_org()
    if checked is not None:
        account = await _find_active_smtp(db)
        if account is not None:
            return account
    org_ids = (await db.execute(
        select(OrganizationMember.organization_id)
        .where(OrganizationMember.user_id == user.id)
        .order_by(OrganizationMember.created_at)
    )).scalars().all()
    for org_id in org_ids:
        if org_id == checked:
            continue  # already looked there
        with tenant_context(org_id):
            account = await _find_active_smtp(db)
        if account is not None:
            return account
    return None


async def _deliver(account: SmtpAccount, message: EmailMessage) -> None:
    """Raw SMTP delivery. Module-level on purpose so tests can monkeypatch it."""
    await aiosmtplib.send(
        message,
        hostname=account.host,
        port=account.port,
        start_tls=account.use_tls,
        username=account.username,
        password=decrypt_secret(account.password_encrypted),
        timeout=30,
    )


async def send_user_email(db: AsyncSession, user: User, subject: str, html: str) -> None:
    """Send an account email to `user`, raising InvalidStateError (422) when
    no organization reachable from the user has a usable SMTP account."""
    account = await _resolve_smtp(db, user)
    if account is None:
        raise InvalidStateError(NO_SMTP_MESSAGE)

    message = EmailMessage()
    message["From"] = account.from_addr
    message["To"] = user.email
    if account.reply_to:
        message["Reply-To"] = account.reply_to
    message["Subject"] = subject
    message.set_content(
        "Este mensaje contiene información sobre tu cuenta de CubeBooks. "
        "Ábrelo con un cliente de correo compatible con HTML."
    )
    message.add_alternative(html, subtype="html")
    await _deliver(account, message)


def mark_email_verified(user: User) -> None:
    """Mark the address as verified without a token round-trip.

    Intended for flows that already prove mailbox ownership (e.g. accepting an
    email invitation in app.modules.orgs.router). Wiring it into the
    invitation-accept endpoint is pending — that router is owned elsewhere.
    """
    if user.email_verified_at is None:
        user.email_verified_at = utcnow()
