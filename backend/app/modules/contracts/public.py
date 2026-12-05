"""Public signing endpoints — no authentication, the token is the capability.

Tenancy discipline, identical to app/modules/invoicing/share.py: there is no
authenticated user, hence no tenant context, so the token lookup runs inside
``untenanted()`` and EVERY org-scoped read that follows is wrapped in
``tenant_context(contract.organization_id)``. Nothing can leak across
organizations.

The response models here are deliberately narrow and hand-built rather than
``from_attributes`` over the ORM rows. A counterparty may see the document they
are signing and their own fields; they may not see the contact's tax id, the
internal notes, other signers' email addresses, or the evidence trail with its
IP addresses. Widening these models is a security change, not a cosmetic one.
"""

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import InvalidStateError, NotFoundError
from app.core.ratelimit import client_ip, rate_limit
from app.core.settings_service import CompanySettings, get_setting
from app.core.storage import read_bytes
from app.db.base import utcnow
from app.db.models.contracts import (
    ContractEventKind,
    ContractStatus,
    FieldKind,
    SignatureKind,
    SignerStatus,
)
from app.db.models.documents import Document
from app.db.session import get_db
from app.db.tenancy import tenant_context
from app.modules.contracts import pdfops, service

router = APIRouter(tags=["contracts-public"])

MAX_TEXT_VALUE = 500

_NOINDEX = {"X-Robots-Tag": "noindex, nofollow"}


class PublicFieldOut(BaseModel):
    id: uuid.UUID
    kind: FieldKind
    page: int
    x: float
    y: float
    w: float
    h: float
    required: bool
    label: str | None
    value: str | None


class PublicSignerOut(BaseModel):
    """Co-signers: name and progress only, never their email address."""

    name: str
    status: SignerStatus
    is_me: bool


class PublicContractOut(BaseModel):
    title: str
    company_name: str
    status: ContractStatus
    page_count: int
    page_sizes: list[dict]
    legal_notice: str | None
    expires_at: datetime | None
    signer_name: str
    signer_status: SignerStatus
    signers: list[PublicSignerOut]
    fields: list[PublicFieldOut]
    can_sign: bool
    completed: bool


class SignIn(BaseModel):
    consent: bool
    signature_png: str | None = None
    typed_name: str | None = Field(default=None, max_length=200)
    values: dict[uuid.UUID, str] = Field(default_factory=dict)


class DeclineIn(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class SignResultOut(BaseModel):
    status: ContractStatus
    completed: bool
    # False when the signature was stored but the final PDF could not be built
    # yet (PDF engine unavailable); a worker retries it.
    document_ready: bool


def _can_sign(signer, contract) -> bool:
    return (
        signer.status not in (SignerStatus.signed, SignerStatus.declined)
        and contract.status in service.OPEN_STATES
    )


@router.get("/public/contracts/{token}", response_model=PublicContractOut,
            dependencies=[Depends(rate_limit("contract_view", 60, 300))])
async def public_contract(token: str, request: Request, db: AsyncSession = Depends(get_db)):
    signer, contract = await service.resolve_sign_token(db, token)
    with tenant_context(contract.organization_id):
        company: CompanySettings = await get_setting(db, "company")
        now = utcnow()
        if signer.first_viewed_at is None:
            signer.first_viewed_at = now
            await service.record_event(
                db, contract, ContractEventKind.viewed, signer=signer,
                ip=client_ip(request), user_agent=request.headers.get("user-agent"),
            )
        signer.last_viewed_at = now
        signer.view_count = (signer.view_count or 0) + 1
        if signer.status == SignerStatus.sent:
            signer.status = SignerStatus.viewed
        if contract.status == ContractStatus.sent:
            contract.status = ContractStatus.viewed
        mine = [f for f in contract.fields if f.signer_id == signer.id]
        payload = PublicContractOut(
            title=contract.title,
            company_name=company.legal_name,
            status=contract.status,
            page_count=contract.page_count,
            page_sizes=contract.page_sizes or [],
            legal_notice=contract.legal_notice,
            expires_at=contract.expires_at,
            signer_name=signer.name,
            signer_status=signer.status,
            signers=[
                PublicSignerOut(name=s.name, status=s.status, is_me=s.id == signer.id)
                for s in contract.signers
            ],
            fields=[
                PublicFieldOut(
                    id=f.id, kind=f.kind, page=f.page,
                    x=float(f.x), y=float(f.y), w=float(f.w), h=float(f.h),
                    required=f.required, label=f.label, value=f.value,
                )
                for f in mine
            ],
            can_sign=_can_sign(signer, contract),
            completed=contract.status == ContractStatus.completed,
        )
        await db.commit()
    return payload


@router.get("/public/contracts/{token}/pages/{page}.png",
            dependencies=[Depends(rate_limit("contract_page", 300, 300))])
async def public_page(
    token: str, page: int,
    w: int = Query(1400, ge=pdfops.MIN_RASTER_WIDTH, le=pdfops.MAX_RASTER_WIDTH),
    db: AsyncSession = Depends(get_db),
):
    _signer, contract = await service.resolve_sign_token(db, token)
    with tenant_context(contract.organization_id):
        doc_id = contract.signed_document_id or contract.source_document_id
        if doc_id is None:
            raise NotFoundError("Documento no encontrado")
        doc = await db.get(Document, doc_id)
        if doc is None:
            raise NotFoundError("Documento no encontrado")
        data = read_bytes(doc.storage_path)
    png = pdfops.render_page_png(data, page, w)
    return Response(png, media_type="image/png", headers={
        # Same URL before and after signing, so a freshness window would keep
        # showing the signer their own unsigned copy. Revalidate; the ETag makes
        # the common case a 304.
        "Cache-Control": "private, no-cache",
        "ETag": f'"{doc.sha256[:24]}-{page}-{w}"',
        **_NOINDEX,
    })


@router.get("/public/contracts/{token}/pdf",
            dependencies=[Depends(rate_limit("contract_pdf", 20, 300))])
async def public_pdf(token: str, request: Request, db: AsyncSession = Depends(get_db)):
    """The document under signature; the signed version once it exists."""
    signer, contract = await service.resolve_sign_token(db, token)
    with tenant_context(contract.organization_id):
        doc_id = contract.signed_document_id or contract.source_document_id
        if doc_id is None:
            raise NotFoundError("Documento no encontrado")
        doc = await db.get(Document, doc_id)
        if doc is None:
            raise NotFoundError("Documento no encontrado")
        data = read_bytes(doc.storage_path)
        await service.record_event(
            db, contract, ContractEventKind.downloaded, signer=signer,
            ip=client_ip(request), user_agent=request.headers.get("user-agent"),
        )
        await db.commit()
    return Response(data, media_type="application/pdf", headers={
        "Content-Disposition": 'inline; filename="contrato.pdf"', **_NOINDEX,
    })


@router.post("/public/contracts/{token}/sign", response_model=SignResultOut,
             dependencies=[Depends(rate_limit("contract_sign", 10, 3600))])
async def public_sign(
    token: str, body: SignIn, request: Request, db: AsyncSession = Depends(get_db)
):
    """Record one signer's signature, then try to build the final artifact.

    The signature is committed before the PDF is produced. Stamping needs
    WeasyPrint for the certificate, and a counterparty's signature must never be
    lost because a system library was missing — the artifact is rebuilt by the
    worker in that case.
    """
    from app.core.storage import sha256_hex

    signer, contract = await service.resolve_sign_token(db, token)
    with tenant_context(contract.organization_id):
        if not body.consent:
            raise InvalidStateError("Debes aceptar el aviso legal para firmar")
        if not _can_sign(signer, contract):
            raise InvalidStateError("Este documento ya no admite firmas")

        mine = [f for f in contract.fields if f.signer_id == signer.id]
        by_id = {f.id: f for f in mine}
        # Resolve submitted ids against THIS signer's fields only: a field id
        # from another contract or signer must never be writable here.
        unknown = set(body.values) - set(by_id)
        if unknown:
            raise InvalidStateError("El formulario contiene campos que no existen")

        signature_bytes: bytes | None = None
        needs_signature = any(f.kind in (FieldKind.signature, FieldKind.initials) for f in mine)
        if needs_signature:
            if body.signature_png:
                signature_bytes = pdfops.normalize_signature_png(body.signature_png)
            elif not (body.typed_name or "").strip():
                raise InvalidStateError("Falta la firma")

        resolved: dict[uuid.UUID, str] = {}
        for field in mine:
            if field.kind in (FieldKind.signature, FieldKind.initials):
                if signature_bytes is None:
                    resolved[field.id] = (body.typed_name or signer.name).strip()
                continue
            raw = body.values.get(field.id)
            if field.kind == FieldKind.checkbox:
                value = "true" if str(raw).lower() in ("true", "1", "on", "yes") else "false"
                if field.required and value != "true":
                    raise InvalidStateError(f"Marca la casilla «{field.label or ''}»".strip())
            else:
                value = (raw or "").strip()
                if field.required and not value:
                    raise InvalidStateError(
                        f"Rellena el campo «{field.label or ''}»".strip()
                    )
                if len(value) > MAX_TEXT_VALUE:
                    raise InvalidStateError("El texto introducido es demasiado largo")
                if field.kind == FieldKind.date and value:
                    try:
                        datetime.fromisoformat(value)
                    except ValueError as exc:
                        raise InvalidStateError("La fecha no tiene un formato válido") from exc
            resolved[field.id] = value

        signature_doc_id = None
        if signature_bytes is not None:
            signature_doc_id = await _store_signature(db, signature_bytes)

        now = utcnow()
        # Atomic claim. rowcount != 1 means someone already resolved this signer
        # (double-submitted form, concurrent request) -> 409, no duplicate write.
        await service.claim_signature(
            db, signer,
            status=SignerStatus.signed,
            signed_at=now,
            signature_document_id=signature_doc_id,
            signature_kind=SignatureKind.drawn if signature_bytes else SignatureKind.typed,
            typed_name=(body.typed_name or "").strip() or None,
            consent_sha256=sha256_hex((contract.legal_notice or "").encode()),
            signed_ip=client_ip(request),
            signed_user_agent=(request.headers.get("user-agent") or "")[:300],
        )
        for field_id, value in resolved.items():
            by_id[field_id].value = value

        await service.record_event(
            db, contract, ContractEventKind.signed, signer=signer,
            ip=client_ip(request), user_agent=request.headers.get("user-agent"),
        )
        await db.commit()

        # Signature is durable from here on. Everything below is best-effort.
        contract = await service.load_contract(db, contract.id)
        pending = [
            s for s in contract.signers
            if s.status not in (SignerStatus.signed, SignerStatus.declined)
        ]
        document_ready = False
        # Read the status BEFORE the best-effort block. db.rollback() expires
        # every instance in the session (regardless of expire_on_commit), so
        # touching contract.status afterwards emits a lazy refresh — which under
        # asyncio raises MissingGreenlet and turns the safety net into a 500 for
        # a counterparty whose signature was already committed. The id is
        # captured for the same reason: the retry enqueue needs it AFTER the
        # rollback.
        status = contract.status
        contract_id = contract.id
        if pending:
            contract.status = ContractStatus.partially_signed
            await db.commit()
            status = ContractStatus.partially_signed
        else:
            try:
                await service.finalize_contract(db, contract)
                await db.commit()
                status = contract.status
                document_ready = contract.signed_document_id is not None
                await _notify_completed(db, contract)
            except Exception:
                await db.rollback()
                await _enqueue_finalize(contract_id)
    return SignResultOut(status=status, completed=not pending, document_ready=document_ready)


@router.post("/public/contracts/{token}/decline", response_model=SignResultOut,
             dependencies=[Depends(rate_limit("contract_sign", 10, 3600))])
async def public_decline(
    token: str, body: DeclineIn, request: Request, db: AsyncSession = Depends(get_db)
):
    signer, contract = await service.resolve_sign_token(db, token)
    with tenant_context(contract.organization_id):
        if not _can_sign(signer, contract):
            raise InvalidStateError("Este documento ya no admite cambios")
        now = utcnow()
        await service.claim_signature(
            db, signer,
            status=SignerStatus.declined,
            declined_at=now,
            decline_reason=body.reason,
            signed_ip=client_ip(request),
            signed_user_agent=(request.headers.get("user-agent") or "")[:300],
        )
        contract.status = ContractStatus.declined
        contract.declined_at = now
        # One refusal ends the process: every outstanding link dies.
        for other in contract.signers:
            other.sign_token = None
        await service.record_event(
            db, contract, ContractEventKind.declined, signer=signer,
            ip=client_ip(request), user_agent=request.headers.get("user-agent"),
            meta={"reason": body.reason},
        )
        await db.commit()
        try:
            from app.modules.contracts.emailer import send_declined

            await db.refresh(signer)
            await send_declined(db, contract, signer)
            await db.commit()
        except Exception:
            await db.rollback()
    return SignResultOut(status=ContractStatus.declined, completed=False, document_ready=False)


async def _store_signature(db: AsyncSession, data: bytes):
    """Persist the signature bitmap as a content-addressed Document."""
    from app.core.storage import sha256_hex, store_bytes

    sha = sha256_hex(data)
    existing = (
        await db.execute(select(Document).where(Document.sha256 == sha))
    ).scalars().first()
    if existing is not None:
        return existing.id
    _, path = store_bytes(data, suffix=".png")
    doc = Document(sha256=sha, storage_path=path, mime="image/png",
                   size=len(data), original_filename="firma.png")
    db.add(doc)
    await db.flush()
    return doc.id


async def _notify_completed(db: AsyncSession, contract) -> None:
    """Email the signed PDF to every signer. Never breaks the signing response."""
    try:
        from app.modules.contracts.emailer import send_completed

        if contract.signed_document_id is None:
            return
        doc = await db.get(Document, contract.signed_document_id)
        if doc is None:
            return
        signers = list(contract.signers)
        await send_completed(db, contract, signers, read_bytes(doc.storage_path))
        await db.commit()
    except Exception:
        await db.rollback()


async def _enqueue_finalize(contract_id: uuid.UUID) -> None:
    """Hand the artifact build to the worker; silence is acceptable here."""
    try:
        from app.core.queue import get_arq

        queue = await get_arq()
        await queue.enqueue_job("contract_finalize", str(contract_id))
    except Exception:
        pass


@router.get("/public/contracts/{token}/signed.pdf",
            dependencies=[Depends(rate_limit("contract_pdf", 20, 300))])
async def public_signed_pdf(token: str, db: AsyncSession = Depends(get_db)):
    _signer, contract = await service.resolve_sign_token(db, token)
    with tenant_context(contract.organization_id):
        if contract.signed_document_id is None:
            raise NotFoundError("El documento firmado todavía no está disponible")
        doc = await db.get(Document, contract.signed_document_id)
        if doc is None:
            raise NotFoundError("El documento firmado todavía no está disponible")
        data = read_bytes(doc.storage_path)
    return Response(data, media_type="application/pdf", headers={
        "Content-Disposition": 'attachment; filename="contrato-firmado.pdf"', **_NOINDEX,
    })
