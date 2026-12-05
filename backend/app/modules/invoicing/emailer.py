"""Outbound email: send an issued invoice PDF to the customer using the
panel-configured SMTP account and email template."""

import logging
from email.message import EmailMessage as MimeMessage

import aiosmtplib
from jinja2 import BaseLoader, Environment
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_infra
from app.core.crypto import decrypt_secret
from app.core.errors import DomainError, InvalidStateError
from app.core.settings_service import CompanySettings, get_setting
from app.db.models.contacts import Contact
from app.db.models.invoicing import Invoice
from app.db.models.settings import EmailTemplate, EmailTemplateKind, SmtpAccount

_env = Environment(loader=BaseLoader(), autoescape=True)
log = logging.getLogger(__name__)

NO_SMTP_MESSAGE = (
    "No hay ninguna cuenta de correo (SMTP) configurada. "
    "Configura una cuenta SMTP en Configuración → Email."
)
_CHECK_SMTP = "Revisa la cuenta SMTP en Configuración → Email."


def delivery_error_message(exc: Exception) -> str:
    """What the user sees when an email could not be sent: Spanish, what went
    wrong and what to do. Our own domain errors already carry such a message;
    transport errors (English, technical) are mapped, and the raw detail goes
    to the log instead of the screen."""
    if isinstance(exc, DomainError):
        return str(exc)
    log.warning("email delivery failed: %s: %s", type(exc).__name__, exc)
    if isinstance(exc, aiosmtplib.SMTPAuthenticationError):
        return f"El servidor de correo ha rechazado el usuario o la contraseña. {_CHECK_SMTP}"
    if isinstance(exc, aiosmtplib.SMTPSenderRefused):
        return (
            "El servidor de correo ha rechazado la dirección del remitente. "
            f"{_CHECK_SMTP}"
        )
    if isinstance(exc, (aiosmtplib.SMTPRecipientRefused, aiosmtplib.SMTPRecipientsRefused)):
        return (
            "El servidor de correo ha rechazado la dirección del destinatario. "
            "Comprueba que el email sea correcto."
        )
    if isinstance(exc, (aiosmtplib.SMTPTimeoutError, TimeoutError)):
        return (
            "El servidor de correo no ha respondido a tiempo. "
            f"Inténtalo de nuevo y, si se repite, {_CHECK_SMTP[0].lower()}{_CHECK_SMTP[1:]}"
        )
    if isinstance(exc, (aiosmtplib.SMTPConnectError, aiosmtplib.SMTPServerDisconnected, OSError)):
        return (
            "No se ha podido conectar con el servidor de correo. "
            f"Comprueba el servidor y el puerto. {_CHECK_SMTP}"
        )
    return f"No se ha podido enviar el correo. {_CHECK_SMTP}"

DEFAULT_SUBJECT = "Factura {{ invoice.full_number }} — {{ company.legal_name }}"
DEFAULT_BODY = (
    "<p>Hola {{ contact.legal_name }},</p>"
    "<p>Adjuntamos la factura <strong>{{ invoice.full_number }}</strong> "
    "por importe de <strong>{{ invoice.total }} {{ invoice.currency }}</strong>"
    "{% if invoice.due_date %} con vencimiento {{ invoice.due_date }}{% endif %}.</p>"
    "<p>Gracias,<br>{{ company.legal_name }}</p>"
)


async def get_default_smtp(db: AsyncSession) -> SmtpAccount:
    stmt = select(SmtpAccount).where(SmtpAccount.active.is_(True)).order_by(
        SmtpAccount.is_default.desc(), SmtpAccount.created_at
    )
    account = (await db.execute(stmt)).scalars().first()
    if account is None:
        raise InvalidStateError(NO_SMTP_MESSAGE)
    return account


async def get_email_template(
    db: AsyncSession, kind: EmailTemplateKind, language: str
) -> tuple[EmailTemplate | None, str, str]:
    stmt = (
        select(EmailTemplate)
        .where(EmailTemplate.kind == kind, EmailTemplate.language == language)
        .order_by(EmailTemplate.is_default.desc())
    )
    row = (await db.execute(stmt)).scalars().first()
    if row is None:
        return None, DEFAULT_SUBJECT, DEFAULT_BODY
    return row, row.subject, row.body_html


async def send_invoice_email(
    db: AsyncSession,
    invoice: Invoice,
    contact: Contact,
    pdf_bytes: bytes,
    to_addr: str,
    cc_addr: str | None = None,
    track_token: str | None = None,
) -> tuple[SmtpAccount, EmailTemplate | None, str]:
    """Send the email synchronously. Returns (smtp_account, template, subject).

    When ``track_token`` is given, an invisible 1x1 tracking pixel is appended to
    the HTML body so the open endpoint can record when the recipient views it.
    Accuracy is best-effort: Apple Mail Privacy Protection and Gmail's image
    proxy pre-fetch remote images, so an open may register at delivery time or
    never at all — treat it as a "seen" signal, not a definitive read receipt.
    """
    company: CompanySettings = await get_setting(db, "company")
    account = await get_default_smtp(db)
    kind = (
        EmailTemplateKind.credit_note_send
        if invoice.kind.value == "credit_note"
        else EmailTemplateKind.invoice_send
    )
    template, subject_src, body_src = await get_email_template(db, kind, contact.language)
    ctx = {"invoice": invoice, "contact": contact, "company": company}
    subject = _env.from_string(subject_src).render(**ctx)
    body_html = _env.from_string(body_src).render(**ctx)
    if track_token:
        # Append after render (templates are HTML fragments with no guaranteed
        # </body>). Same-origin /api path is proxied by Next to the backend.
        pixel_url = f"{get_infra().public_url}/api/public/documents/{track_token}/pixel.gif"
        body_html += (
            f'<img src="{pixel_url}" width="1" height="1" alt="" '
            f'style="display:none;max-width:0;max-height:0;overflow:hidden">'
        )

    message = MimeMessage()
    message["From"] = account.from_addr
    message["To"] = to_addr
    if cc_addr:
        message["Cc"] = cc_addr
    if account.reply_to:
        message["Reply-To"] = account.reply_to
    message["Subject"] = subject
    message.set_content("Este mensaje contiene una factura en PDF adjunta.")
    message.add_alternative(body_html, subtype="html")
    message.add_attachment(
        pdf_bytes, maintype="application", subtype="pdf",
        filename=f"{invoice.full_number}.pdf",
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
    return account, template, subject
