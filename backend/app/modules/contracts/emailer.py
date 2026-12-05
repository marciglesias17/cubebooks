"""Outbound mail for the contracts module.

SMTP account resolution and template lookup are reused from the invoicing
emailer, but the Spanish fallbacks are overridden here: ``get_email_template``
falls back to the *invoice* wording when no template row exists, which would
send a counterparty a note about an attached invoice. The quotes module hit the
same trap and solved it the same way.

Delivery failures never propagate. A contract that was sent but whose email
bounced is still a valid contract with a working link — staff can copy it from
the panel — so failures become ``email_failed`` events plus a ``ContractEmail``
row, and the caller decides what to tell the user.
"""

from email.message import EmailMessage as MimeMessage

import aiosmtplib
from jinja2 import BaseLoader, Environment
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_infra
from app.core.crypto import decrypt_secret
from app.core.settings_service import CompanySettings, get_setting
from app.db.base import utcnow
from app.db.models.contracts import (
    Contract,
    ContractEmail,
    ContractEmailKind,
    ContractEmailStatus,
    ContractEventKind,
    ContractSigner,
)
from app.db.models.settings import EmailTemplateKind
from app.modules.contracts import service
from app.modules.invoicing.emailer import (
    delivery_error_message,
    get_default_smtp,
    get_email_template,
)

_env = Environment(loader=BaseLoader(), autoescape=True)

SIGN_REQUEST_SUBJECT = "Firma pendiente: {{ contract.title }} — {{ company.legal_name }}"
SIGN_REQUEST_BODY = (
    "<p>Hola {{ signer.name }},</p>"
    "<p>{{ company.legal_name }} te ha enviado el documento "
    "<strong>{{ contract.title }}</strong> para que lo revises y lo firmes "
    "electrónicamente.</p>"
    "{% if contract.message %}<p>{{ contract.message }}</p>{% endif %}"
    '<p style="margin:24px 0">'
    '<a href="{{ sign_url }}" style="background:#1f2328;color:#ffffff;'
    'padding:12px 22px;border-radius:6px;text-decoration:none;'
    'display:inline-block;font-weight:600">Revisar y firmar</a></p>'
    "{% if contract.expires_at %}<p>El enlace caduca el "
    "{{ contract.expires_at.strftime('%d/%m/%Y') }}.</p>{% endif %}"
    "<p>Si no esperabas este mensaje, puedes ignorarlo.</p>"
    "<p>Gracias,<br>{{ company.legal_name }}</p>"
)

COMPLETED_SUBJECT = "Documento firmado: {{ contract.title }}"
COMPLETED_BODY = (
    "<p>Hola {{ signer.name }},</p>"
    "<p>El documento <strong>{{ contract.title }}</strong> ha quedado firmado "
    "por todas las partes. Adjuntamos el PDF definitivo, que incluye el "
    "certificado de firma con la traza de auditoría.</p>"
    "{% if contract.signed_sha256 %}<p style=\"font-size:12px;color:#6a7078\">"
    "Huella SHA-256 del documento: {{ contract.signed_sha256 }}</p>{% endif %}"
    "<p>Gracias,<br>{{ company.legal_name }}</p>"
)

DECLINED_SUBJECT = "Firma rechazada: {{ contract.title }}"
DECLINED_BODY = (
    "<p>{{ signer.name }} ({{ signer.email }}) ha rechazado firmar "
    "<strong>{{ contract.title }}</strong>.</p>"
    "{% if signer.decline_reason %}<p>Motivo indicado: "
    "{{ signer.decline_reason }}</p>{% endif %}"
)

_TEMPLATES = {
    ContractEmailKind.sign_request: (
        EmailTemplateKind.contract_sign_request, SIGN_REQUEST_SUBJECT, SIGN_REQUEST_BODY,
    ),
    ContractEmailKind.completed: (
        EmailTemplateKind.contract_completed, COMPLETED_SUBJECT, COMPLETED_BODY,
    ),
    ContractEmailKind.declined: (
        EmailTemplateKind.contract_declined, DECLINED_SUBJECT, DECLINED_BODY,
    ),
}


def sign_url(signer: ContractSigner) -> str:
    return f"{get_infra().public_url}/sign/{signer.sign_token}"


async def _send(
    db: AsyncSession,
    contract: Contract,
    signer: ContractSigner,
    kind: ContractEmailKind,
    to_addr: str,
    attachment: tuple[bytes, str] | None = None,
) -> bool:
    """Render and deliver one message, recording the attempt either way."""
    template_kind, default_subject, default_body = _TEMPLATES[kind]
    company: CompanySettings = await get_setting(db, "company")

    record = ContractEmail(
        contract_id=contract.id, signer_id=signer.id, kind=kind,
        to_addr=to_addr, subject="",
    )
    db.add(record)

    try:
        account = await get_default_smtp(db)
        template, subject_src, body_src = await get_email_template(db, template_kind, "es")
        # No template row -> get_email_template hands back the *invoice*
        # wording, which would be nonsense here.
        if template is None:
            subject_src, body_src = default_subject, default_body
        ctx = {
            "contract": contract,
            "signer": signer,
            "company": company,
            "sign_url": sign_url(signer) if signer.sign_token else "",
        }
        subject = _env.from_string(subject_src).render(**ctx)
        body_html = _env.from_string(body_src).render(**ctx)
        record.subject = subject[:255]
        record.smtp_account_id = account.id

        message = MimeMessage()
        message["From"] = account.from_addr
        message["To"] = to_addr
        if account.reply_to:
            message["Reply-To"] = account.reply_to
        message["Subject"] = subject
        message.set_content(
            "Este mensaje requiere un cliente de correo compatible con HTML."
        )
        message.add_alternative(body_html, subtype="html")
        if attachment is not None:
            data, filename = attachment
            message.add_attachment(
                data, maintype="application", subtype="pdf", filename=filename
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
        record.status = ContractEmailStatus.sent
        record.sent_at = utcnow()
        await service.record_event(db, contract, ContractEventKind.email_sent,
                                   signer=signer, meta={"kind": kind.value})
        return True
    except Exception as exc:
        record.status = ContractEmailStatus.failed
        message_es = delivery_error_message(exc)
        record.error = message_es[:1000]
        await service.record_event(db, contract, ContractEventKind.email_failed,
                                   signer=signer,
                                   meta={"kind": kind.value, "error": message_es[:300]})
        return False


async def send_sign_request(db: AsyncSession, contract: Contract, signer: ContractSigner) -> bool:
    """Invite one signer. No PDF attached on purpose — the signing page is the
    only place the document can actually be signed, and an attachment invites
    signing a stale copy by hand."""
    return await _send(db, contract, signer, ContractEmailKind.sign_request, signer.email)


async def send_completed(
    db: AsyncSession, contract: Contract, signers: list[ContractSigner], pdf_bytes: bytes
) -> None:
    """Deliver the final PDF to every signer."""
    filename = f"{contract.title[:60].strip() or 'contrato'}-firmado.pdf"
    for signer in signers:
        await _send(db, contract, signer, ContractEmailKind.completed,
                    signer.email, attachment=(pdf_bytes, filename))


async def send_declined(db: AsyncSession, contract: Contract, signer: ContractSigner) -> None:
    """Tell the sender that a counterparty refused."""
    company: CompanySettings = await get_setting(db, "company")
    if not company.email:
        return
    await _send(db, contract, signer, ContractEmailKind.declined, company.email)
