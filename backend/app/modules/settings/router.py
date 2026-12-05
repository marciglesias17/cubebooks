import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit
from app.core.crypto import MASKED, decrypt_secret, encrypt_secret
from app.core.deps import get_current_user, get_redis, require_role
from app.core.errors import NotFoundError
from app.core.settings_service import SETTINGS_REGISTRY, get_setting, put_setting
from app.db.models.settings import (
    EmailTemplate,
    FeatureFlag,
    ImapAccount,
    PdfTemplate,
    SmtpAccount,
)
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.modules.settings import schemas as s

router = APIRouter(prefix="/settings", tags=["settings"])

admin = require_role(UserRole.admin)


# ---- Typed key/value settings ----


@router.get("/registry")
async def registry(_: User = Depends(admin)):
    """Expose each settings key with its JSON schema so the panel can render forms."""
    return {key: model.model_json_schema() for key, model in SETTINGS_REGISTRY.items()}


@router.get("/values/{key}", response_model=s.SettingOut)
async def get_value(key: str, _: User = Depends(admin), db: AsyncSession = Depends(get_db)):
    if key not in SETTINGS_REGISTRY:
        raise NotFoundError(f"Unknown settings key '{key}'")
    value = await get_setting(db, key)
    return s.SettingOut(key=key, value=json.loads(value.model_dump_json()))


@router.put("/values/{key}", response_model=s.SettingOut)
async def put_value(
    key: str, body: dict,
    user: User = Depends(admin), db: AsyncSession = Depends(get_db),
):
    if key not in SETTINGS_REGISTRY:
        raise NotFoundError(f"Unknown settings key '{key}'")
    value = await put_setting(db, get_redis(), key, body)
    await audit(db, user_id=user.id, entity="setting", entity_id=key, action="update",
                after=json.loads(value.model_dump_json()))
    await db.commit()
    return s.SettingOut(key=key, value=json.loads(value.model_dump_json()))


# ---- SMTP accounts (secrets write-only) ----


def _smtp_out(a: SmtpAccount) -> s.SmtpAccountOut:
    return s.SmtpAccountOut(
        id=a.id, name=a.name, host=a.host, port=a.port, use_tls=a.use_tls,
        username=a.username, password=MASKED, from_addr=a.from_addr,
        reply_to=a.reply_to, is_default=a.is_default, active=a.active,
    )


@router.get("/smtp", response_model=list[s.SmtpAccountOut])
async def list_smtp(_: User = Depends(admin), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(SmtpAccount))).scalars().all()
    return [_smtp_out(a) for a in rows]


@router.post("/smtp", response_model=s.SmtpAccountOut, status_code=201)
async def create_smtp(body: s.SmtpAccountIn, user: User = Depends(admin), db: AsyncSession = Depends(get_db)):
    if not body.password:
        raise HTTPException(422, "password is required on creation")
    # Enforce a single account: edit the existing one instead of adding a second.
    if (await db.execute(select(SmtpAccount))).scalars().first() is not None:
        raise HTTPException(409, "Only one SMTP account is allowed; edit the existing one")
    row = SmtpAccount(
        name=body.name, host=body.host, port=body.port, use_tls=body.use_tls,
        username=body.username, password_encrypted=encrypt_secret(body.password),
        from_addr=body.from_addr, reply_to=body.reply_to,
        is_default=body.is_default, active=body.active,
    )
    db.add(row)
    await db.flush()
    await audit(db, user_id=user.id, entity="smtp_account", entity_id=row.id, action="create",
                after={"name": row.name, "host": row.host})
    await db.commit()
    return _smtp_out(row)


@router.put("/smtp/{account_id}", response_model=s.SmtpAccountOut)
async def update_smtp(
    account_id: uuid.UUID, body: s.SmtpAccountIn,
    user: User = Depends(admin), db: AsyncSession = Depends(get_db),
):
    row = await db.get(SmtpAccount, account_id)
    if row is None:
        raise NotFoundError("SMTP account not found")
    row.name, row.host, row.port, row.use_tls = body.name, body.host, body.port, body.use_tls
    row.username, row.from_addr, row.reply_to = body.username, body.from_addr, body.reply_to
    row.is_default, row.active = body.is_default, body.active
    if body.password:  # only overwrite the secret when a new one is provided
        row.password_encrypted = encrypt_secret(body.password)
    await audit(db, user_id=user.id, entity="smtp_account", entity_id=row.id, action="update",
                after={"name": row.name, "host": row.host})
    await db.commit()
    return _smtp_out(row)


@router.post("/smtp/{account_id}/test")
async def test_smtp(account_id: uuid.UUID, _: User = Depends(admin), db: AsyncSession = Depends(get_db)):
    """Connectivity check: connect + auth, no email sent."""
    import aiosmtplib

    row = await db.get(SmtpAccount, account_id)
    if row is None:
        raise NotFoundError("SMTP account not found")
    try:
        client = aiosmtplib.SMTP(hostname=row.host, port=row.port, start_tls=row.use_tls, timeout=10)
        await client.connect()
        await client.login(row.username, decrypt_secret(row.password_encrypted))
        await client.quit()
        return {"ok": True}
    except Exception:
        # Generic message: the raw exception leaks host/port and turns this into
        # an SSRF/port-scan oracle against internal services.
        return {"ok": False, "error": "Connection test failed"}


# ---- IMAP accounts (secrets write-only) ----


def _imap_out(a: ImapAccount) -> s.ImapAccountOut:
    return s.ImapAccountOut(
        id=a.id, name=a.name, host=a.host, port=a.port, auth_kind=a.auth_kind,
        username=a.username, secret=MASKED, folder_inbox=a.folder_inbox,
        poll_seconds=a.poll_seconds, active=a.active,
        invoice_aliases=a.invoice_aliases or [],
    )


@router.get("/imap", response_model=list[s.ImapAccountOut])
async def list_imap(_: User = Depends(admin), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(ImapAccount))).scalars().all()
    return [_imap_out(a) for a in rows]


@router.post("/imap", response_model=s.ImapAccountOut, status_code=201)
async def create_imap(body: s.ImapAccountIn, user: User = Depends(admin), db: AsyncSession = Depends(get_db)):
    if not body.secret:
        raise HTTPException(422, "secret is required on creation")
    # Enforce a single account: edit the existing one instead of adding a second.
    if (await db.execute(select(ImapAccount))).scalars().first() is not None:
        raise HTTPException(409, "Only one IMAP account is allowed; edit the existing one")
    row = ImapAccount(
        name=body.name, host=body.host, port=body.port, auth_kind=body.auth_kind,
        username=body.username, secret_encrypted=encrypt_secret(body.secret),
        folder_inbox=body.folder_inbox, poll_seconds=body.poll_seconds, active=body.active,
        invoice_aliases=body.invoice_aliases,
    )
    db.add(row)
    await db.flush()
    await audit(db, user_id=user.id, entity="imap_account", entity_id=row.id, action="create",
                after={"name": row.name, "host": row.host})
    await db.commit()
    return _imap_out(row)


@router.put("/imap/{account_id}", response_model=s.ImapAccountOut)
async def update_imap(
    account_id: uuid.UUID, body: s.ImapAccountIn,
    user: User = Depends(admin), db: AsyncSession = Depends(get_db),
):
    row = await db.get(ImapAccount, account_id)
    if row is None:
        raise NotFoundError("IMAP account not found")
    if (row.host, row.username, row.folder_inbox) != (body.host, body.username, body.folder_inbox):
        # Another mailbox or folder: the stored UID cursor means nothing there.
        row.last_uid = row.uid_validity = None
    row.name, row.host, row.port, row.auth_kind = body.name, body.host, body.port, body.auth_kind
    row.username = body.username
    row.folder_inbox = body.folder_inbox
    row.poll_seconds, row.active = body.poll_seconds, body.active
    row.invoice_aliases = body.invoice_aliases
    if body.secret:
        row.secret_encrypted = encrypt_secret(body.secret)
    await audit(db, user_id=user.id, entity="imap_account", entity_id=row.id, action="update",
                after={"name": row.name, "host": row.host})
    await db.commit()
    return _imap_out(row)


@router.post("/imap/{account_id}/test")
async def test_imap(account_id: uuid.UUID, _: User = Depends(admin), db: AsyncSession = Depends(get_db)):
    """Connectivity check: login + folder listing, read-only."""
    from imap_tools import MailBox

    row = await db.get(ImapAccount, account_id)
    if row is None:
        raise NotFoundError("IMAP account not found")
    try:
        with MailBox(row.host, row.port).login(
            row.username, decrypt_secret(row.secret_encrypted), initial_folder=row.folder_inbox
        ) as mailbox:
            folders = [f.name for f in mailbox.folder.list()]
        return {"ok": True, "folders": folders}
    except Exception:
        # Generic message: the raw exception leaks host/port and turns this into
        # an SSRF/port-scan oracle against internal services.
        return {"ok": False, "error": "Connection test failed"}


# ---- PDF & email templates ----


@router.get("/pdf-templates", response_model=list[s.PdfTemplateOut])
async def list_pdf_templates(_: User = Depends(admin), db: AsyncSession = Depends(get_db)):
    return (await db.execute(select(PdfTemplate))).scalars().all()


@router.post("/pdf-templates", response_model=s.PdfTemplateOut, status_code=201)
async def create_pdf_template(
    body: s.PdfTemplateIn, user: User = Depends(admin), db: AsyncSession = Depends(get_db)
):
    row = PdfTemplate(**body.model_dump())
    db.add(row)
    await db.flush()
    await audit(db, user_id=user.id, entity="pdf_template", entity_id=row.id, action="create",
                after={"name": row.name})
    await db.commit()
    return row


@router.put("/pdf-templates/{template_id}", response_model=s.PdfTemplateOut)
async def update_pdf_template(
    template_id: uuid.UUID, body: s.PdfTemplateIn,
    user: User = Depends(admin), db: AsyncSession = Depends(get_db),
):
    row = await db.get(PdfTemplate, template_id)
    if row is None:
        raise NotFoundError("Template not found")
    for field, value in body.model_dump().items():
        setattr(row, field, value)
    row.version += 1  # editing bumps the version; issued invoices keep their snapshot
    await audit(db, user_id=user.id, entity="pdf_template", entity_id=row.id, action="update",
                after={"name": row.name, "version": row.version})
    await db.commit()
    return row


@router.get("/email-templates", response_model=list[s.EmailTemplateOut])
async def list_email_templates(_: User = Depends(admin), db: AsyncSession = Depends(get_db)):
    return (await db.execute(select(EmailTemplate))).scalars().all()


@router.post("/email-templates", response_model=s.EmailTemplateOut, status_code=201)
async def create_email_template(
    body: s.EmailTemplateIn, user: User = Depends(admin), db: AsyncSession = Depends(get_db)
):
    row = EmailTemplate(**body.model_dump())
    db.add(row)
    await db.flush()
    await audit(db, user_id=user.id, entity="email_template", entity_id=row.id, action="create",
                after={"kind": row.kind.value, "language": row.language})
    await db.commit()
    return row


@router.put("/email-templates/{template_id}", response_model=s.EmailTemplateOut)
async def update_email_template(
    template_id: uuid.UUID, body: s.EmailTemplateIn,
    user: User = Depends(admin), db: AsyncSession = Depends(get_db),
):
    row = await db.get(EmailTemplate, template_id)
    if row is None:
        raise NotFoundError("Template not found")
    for field, value in body.model_dump().items():
        setattr(row, field, value)
    await db.commit()
    return row


# ---- Feature flags ----


@router.get("/flags", response_model=list[s.FeatureFlagOut])
async def list_flags(_: User = Depends(admin), db: AsyncSession = Depends(get_db)):
    return (await db.execute(select(FeatureFlag))).scalars().all()


@router.put("/flags/{key}", response_model=s.FeatureFlagOut)
async def put_flag(
    key: str, enabled: bool,
    user: User = Depends(admin), db: AsyncSession = Depends(get_db),
):
    from app.db.tenancy import require_current_org

    row = await db.get(FeatureFlag, (require_current_org(), key))
    if row is None:
        row = FeatureFlag(key=key, enabled=enabled)
        db.add(row)
    else:
        row.enabled = enabled
    await audit(db, user_id=user.id, entity="feature_flag", entity_id=key, action="update",
                after={"enabled": enabled})
    await db.commit()
    return row


# ---- Company logo & PDF template preview ----


@router.post("/company/logo")
async def upload_logo(
    file: UploadFile, user: User = Depends(admin), db: AsyncSession = Depends(get_db)
):
    """Store the company logo and reference it from company settings."""
    from app.core.storage import store_bytes
    from app.db.models.documents import Document

    data = await file.read()
    if not data:
        raise HTTPException(422, "Empty file")
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(413, "Logo too large (max 5 MB)")
    # Raster allow-list only: SVG is XSS-prone (scriptable) when served inline.
    mime = file.content_type or "image/png"
    if mime not in ("image/png", "image/jpeg", "image/webp", "image/gif"):
        raise HTTPException(422, "Logo must be a PNG, JPEG, WebP or GIF image")
    suffix = "." + (file.filename or "logo.png").rsplit(".", 1)[-1].lower()
    sha, path = store_bytes(data, suffix=suffix)
    doc = (await db.execute(select(Document).where(Document.sha256 == sha))).scalar_one_or_none()
    if doc is None:
        doc = Document(sha256=sha, storage_path=path, mime=mime, size=len(data),
                       original_filename=file.filename, uploaded_by=user.id)
        db.add(doc)
        await db.flush()

    from app.core.settings_service import get_setting as _get

    company = await _get(db, "company")
    payload = json.loads(company.model_dump_json())
    payload["logo_document_id"] = str(doc.id)
    await put_setting(db, get_redis(), "company", payload)
    await audit(db, user_id=user.id, entity="setting", entity_id="company",
                action="logo_upload", after={"document_id": str(doc.id)})
    await db.commit()
    return {"ok": True, "document_id": str(doc.id)}


@router.get("/company/logo")
async def get_logo(_: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Serve the current company logo image. 204 when there is none: the
    frontend's <img> falls back to the default logo without the 404 error that
    every page load would otherwise log in the browser console."""
    from fastapi import Response

    from app.core.settings_service import get_setting as _get
    from app.core.storage import read_bytes
    from app.db.models.documents import Document

    company = await _get(db, "company")
    if not company.logo_document_id:
        return Response(status_code=204)
    doc = await db.get(Document, uuid.UUID(company.logo_document_id))
    if doc is None:
        return Response(status_code=204)
    return Response(read_bytes(doc.storage_path), media_type=doc.mime)


class TemplatePreviewIn(BaseModel):
    html: str = ""
    css: str = ""


@router.post("/pdf-templates/preview")
async def preview_template(
    body: TemplatePreviewIn, _: User = Depends(admin), db: AsyncSession = Depends(get_db)
):
    """Render a template draft against sample invoice data."""
    from fastapi import Response

    from app.modules.invoicing.pdf import render_preview_pdf

    pdf = await render_preview_pdf(db, body.html, body.css)
    return Response(pdf, media_type="application/pdf")


@router.get("/pdf-templates/defaults")
async def template_defaults(_: User = Depends(admin)):
    """Built-in template source, used as the editor's starting point."""
    from app.modules.invoicing.pdf import DEFAULT_TEMPLATE_CSS, DEFAULT_TEMPLATE_HTML

    return {"html": DEFAULT_TEMPLATE_HTML, "css": DEFAULT_TEMPLATE_CSS}
