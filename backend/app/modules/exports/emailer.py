"""Generic multi-attachment sender for scheduled reports (Feature E).

Reuses the invoicing emailer's SMTP resolution and the same aiosmtplib +
decrypt_secret machinery, but stays template-free: it sends an arbitrary list
of attachments to a list of recipients. If no active SMTP account exists,
get_default_smtp raises InvalidStateError and the caller logs/skips cleanly.
"""

from email.message import EmailMessage

import aiosmtplib
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt_secret
from app.modules.invoicing.emailer import get_default_smtp

# (maintype, subtype) per file_format so the attachment carries a correct MIME.
_MIME_BY_FORMAT = {
    "csv": ("text", "csv"),
    "xlsx": (
        "application",
        "vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ),
}


async def send_report_email(
    db: AsyncSession,
    *,
    to_addrs: list[str],
    subject: str,
    body_text: str,
    attachments: list[tuple[str, bytes]],   # [(filename, data), ...]
    file_format: str = "csv",
) -> None:
    """Send `attachments` to `to_addrs` via the org's default SMTP account.

    Raises InvalidStateError if no active SMTP account is configured (the caller
    catches it, logs, and skips the organization)."""
    account = await get_default_smtp(db)     # raises InvalidStateError if none
    maintype, subtype = _MIME_BY_FORMAT.get(file_format, _MIME_BY_FORMAT["csv"])

    message = EmailMessage()
    message["From"] = account.from_addr
    message["To"] = ", ".join(to_addrs)
    if account.reply_to:
        message["Reply-To"] = account.reply_to
    message["Subject"] = subject
    message.set_content(body_text)
    for filename, data in attachments:
        message.add_attachment(
            data, maintype=maintype, subtype=subtype, filename=filename,
        )

    await aiosmtplib.send(
        message,
        hostname=account.host,
        port=account.port,
        start_tls=account.use_tls,
        username=account.username,
        password=decrypt_secret(account.password_encrypted),
        recipients=to_addrs,                 # explicit envelope recipients
        timeout=30,
    )
