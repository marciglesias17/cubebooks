"""Invitation email: best-effort delivery through the organization's default
SMTP account. Any failure is swallowed — the inviter always gets the link back
in the API response and can share it manually."""

import html
from email.message import EmailMessage

import aiosmtplib
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt_secret
from app.modules.invoicing.emailer import get_default_smtp


async def send_invitation_email(
    db: AsyncSession, to_addr: str, org_name: str, invite_url: str
) -> bool:
    """Send the invite link. Returns True on success, False on any failure.

    Must run inside tenant_context(org) so the SMTP account lookup is scoped
    to the inviting organization.
    """
    try:
        account = await get_default_smtp(db)

        message = EmailMessage()
        message["From"] = account.from_addr
        message["To"] = to_addr
        if account.reply_to:
            message["Reply-To"] = account.reply_to
        message["Subject"] = f"Te han invitado a {org_name} en CubeBooks"
        message.set_content(
            f"Hola,\n\n"
            f"Te han invitado a unirte a {org_name} en CubeBooks.\n"
            f"Acepta la invitación aquí: {invite_url}\n\n"
            f"Si no esperabas este correo, puedes ignorarlo."
        )
        safe_org = html.escape(org_name)
        message.add_alternative(
            f"<p>Hola,</p>"
            f"<p>Te han invitado a unirte a <strong>{safe_org}</strong> en CubeBooks.</p>"
            f'<p><a href="{invite_url}">Aceptar la invitación</a></p>'
            f"<p>Si no esperabas este correo, puedes ignorarlo.</p>",
            subtype="html",
        )

        await aiosmtplib.send(
            message,
            hostname=account.host,
            port=account.port,
            start_tls=account.use_tls,
            username=account.username,
            password=decrypt_secret(account.password_encrypted),
            timeout=30,
        )
        return True
    except Exception:
        # Best-effort: a missing/misconfigured SMTP must never block inviting.
        return False
