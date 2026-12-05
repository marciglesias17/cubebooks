"""Contracts sent out for electronic signature — authenticated side.

Create a draft, upload the PDF, place the fields, send it. The counterparty's
half lives in app/modules/contracts/public.py.

Field coordinates are normalized 0..1 with a top-left origin (see pdfops), so
what the browser stores is literally what it renders: no conversion happens on
the client, and the single flip into PDF space happens at stamp time.
"""

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request, Response, UploadFile
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit
from app.core.config import get_infra
from app.core.deps import get_current_user, require_business_org, require_role
from app.core.errors import InvalidStateError, NotFoundError
from app.core.ratelimit import client_ip
from app.core.settings_service import ContractSettings, get_setting
from app.core.storage import read_bytes
from app.db.base import utcnow
from app.db.models.contacts import Contact
from app.db.models.contracts import (
    Contract,
    ContractEvent,
    ContractEventKind,
    ContractField,
    ContractSigner,
    ContractStatus,
    FieldKind,
    SignerStatus,
)
from app.db.models.documents import Document
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.modules.contracts import pdfops, service
from app.modules.invoicing.pdf import persist_pdf_document

router = APIRouter(prefix="/contracts", tags=["contracts"],
                   dependencies=[Depends(require_business_org)])

accountant = require_role(UserRole.accountant)


# ---- Schemas ----


class SignerIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: EmailStr
    role_label: str | None = Field(default=None, max_length=60)


class SignerOut(BaseModel):
    id: uuid.UUID
    name: str
    email: str
    role_label: str | None
    status: SignerStatus
    position: int
    sent_at: datetime | None
    first_viewed_at: datetime | None
    signed_at: datetime | None
    declined_at: datetime | None
    decline_reason: str | None
    view_count: int
    signed_ip: str | None
    model_config = {"from_attributes": True}


class FieldIn(BaseModel):
    signer_id: uuid.UUID | None = None
    page: int = Field(ge=0)
    kind: FieldKind
    x: float
    y: float
    w: float
    h: float
    required: bool = True
    label: str | None = Field(default=None, max_length=80)
    font_size_pt: int = Field(default=10, ge=4, le=72)
    position: int = 0


class FieldOut(FieldIn):
    id: uuid.UUID
    value: str | None = None
    model_config = {"from_attributes": True}


class ContractIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    contact_id: uuid.UUID | None = None
    notes: str | None = None
    message: str | None = None
    expires_at: datetime | None = None
    tags: list[str] | None = None


class ContractPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    contact_id: uuid.UUID | None = None
    notes: str | None = None
    message: str | None = None
    expires_at: datetime | None = None
    tags: list[str] | None = None


class PageSizeOut(BaseModel):
    width: float
    height: float


class ContractOut(BaseModel):
    id: uuid.UUID
    title: str
    status: ContractStatus
    contact_id: uuid.UUID | None
    contact_name: str | None = None
    page_count: int
    page_sizes: list[PageSizeOut] | None
    notes: str | None
    message: str | None
    tags: list[str] | None
    legal_notice: str | None
    original_sha256: str | None
    signed_sha256: str | None
    has_document: bool
    has_signed_document: bool
    expires_at: datetime | None
    sent_at: datetime | None
    completed_at: datetime | None
    declined_at: datetime | None
    voided_at: datetime | None
    void_reason: str | None
    created_at: datetime
    signers: list[SignerOut]
    fields: list[FieldOut]


class ContractListItemOut(BaseModel):
    id: uuid.UUID
    title: str
    status: ContractStatus
    contact_id: uuid.UUID | None
    contact_name: str | None = None
    page_count: int
    signer_count: int
    signed_count: int
    expires_at: datetime | None
    sent_at: datetime | None
    completed_at: datetime | None
    created_at: datetime


class ContractListOut(BaseModel):
    items: list[ContractListItemOut]
    total: int


class EventOut(BaseModel):
    id: uuid.UUID
    kind: ContractEventKind
    signer_id: uuid.UUID | None
    actor_email: str | None
    ip: str | None
    user_agent: str | None
    meta: dict | None
    created_at: datetime
    model_config = {"from_attributes": True}


class SendOut(BaseModel):
    status: ContractStatus
    delivered: list[str]
    failed: list[str]


class VoidIn(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


# ---- Helpers ----


def _to_out(contract: Contract, contact_name: str | None) -> ContractOut:
    return ContractOut(
        id=contract.id,
        title=contract.title,
        status=contract.status,
        contact_id=contract.contact_id,
        contact_name=contact_name,
        page_count=contract.page_count,
        page_sizes=[PageSizeOut(**s) for s in (contract.page_sizes or [])] or None,
        notes=contract.notes,
        message=contract.message,
        tags=contract.tags,
        legal_notice=contract.legal_notice,
        original_sha256=contract.original_sha256,
        signed_sha256=contract.signed_sha256,
        has_document=contract.source_document_id is not None,
        has_signed_document=contract.signed_document_id is not None,
        expires_at=contract.expires_at,
        sent_at=contract.sent_at,
        completed_at=contract.completed_at,
        declined_at=contract.declined_at,
        voided_at=contract.voided_at,
        void_reason=contract.void_reason,
        created_at=contract.created_at,
        signers=[SignerOut.model_validate(s) for s in contract.signers],
        fields=[FieldOut.model_validate(f) for f in contract.fields],
    )


async def _contact_name(db: AsyncSession, contact_id: uuid.UUID | None) -> str | None:
    if contact_id is None:
        return None
    contact = await db.get(Contact, contact_id)
    return contact.legal_name if contact else None


async def _load_out(db: AsyncSession, contract_id: uuid.UUID) -> ContractOut:
    contract = await service.load_contract(db, contract_id)
    return _to_out(contract, await _contact_name(db, contract.contact_id))


# ---- CRUD ----


@router.get("", response_model=ContractListOut)
async def list_contracts(
    q: str | None = None,
    status_filter: ContractStatus | None = Query(default=None, alias="status"),
    contact_id: uuid.UUID | None = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Contract)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Contract.title.ilike(like), Contract.notes.ilike(like)))
    if status_filter is not None:
        stmt = stmt.where(Contract.status == status_filter)
    if contact_id is not None:
        stmt = stmt.where(Contract.contact_id == contact_id)

    total = (await db.execute(
        select(func.count()).select_from(stmt.subquery())
    )).scalar_one()
    rows = (await db.execute(
        stmt.order_by(Contract.created_at.desc()).limit(limit).offset(offset)
    )).scalars().all()

    items: list[ContractListItemOut] = []
    for contract in rows:
        signers = (await db.execute(
            select(ContractSigner.status).where(ContractSigner.contract_id == contract.id)
        )).scalars().all()
        items.append(ContractListItemOut(
            id=contract.id,
            title=contract.title,
            status=contract.status,
            contact_id=contract.contact_id,
            contact_name=await _contact_name(db, contract.contact_id),
            page_count=contract.page_count,
            signer_count=len(signers),
            signed_count=sum(1 for s in signers if s == SignerStatus.signed),
            expires_at=contract.expires_at,
            sent_at=contract.sent_at,
            completed_at=contract.completed_at,
            created_at=contract.created_at,
        ))
    return ContractListOut(items=items, total=total)


@router.post("", response_model=ContractOut, status_code=201)
async def create_contract(
    body: ContractIn,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    if body.contact_id is not None and await db.get(Contact, body.contact_id) is None:
        raise NotFoundError("Contacto no encontrado")
    contract = Contract(
        title=body.title,
        contact_id=body.contact_id,
        notes=body.notes,
        message=body.message,
        expires_at=body.expires_at,
        tags=body.tags,
        created_by=user.id,
    )
    db.add(contract)
    await db.flush()
    await service.record_event(db, contract, ContractEventKind.created,
                               actor_user_id=user.id, actor_email=user.email)
    await audit(db, user_id=user.id, entity="contract", entity_id=contract.id,
                action="create", after={"title": contract.title})
    await db.commit()
    return await _load_out(db, contract.id)


@router.get("/{contract_id}", response_model=ContractOut)
async def get_contract(
    contract_id: uuid.UUID,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _load_out(db, contract_id)


@router.patch("/{contract_id}", response_model=ContractOut)
async def update_contract(
    contract_id: uuid.UUID,
    body: ContractPatch,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    contract = await service.load_contract(db, contract_id)
    service.assert_draft(contract)
    data = body.model_dump(exclude_unset=True)
    if "contact_id" in data and data["contact_id"] is not None:
        if await db.get(Contact, data["contact_id"]) is None:
            raise NotFoundError("Contacto no encontrado")
    for key, value in data.items():
        setattr(contract, key, value)
    await audit(db, user_id=user.id, entity="contract", entity_id=contract.id, action="update")
    await db.commit()
    return await _load_out(db, contract_id)


@router.delete("/{contract_id}")
async def delete_contract(
    contract_id: uuid.UUID,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    contract = await service.load_contract(db, contract_id)
    if contract.status != ContractStatus.draft:
        raise InvalidStateError("Solo se pueden eliminar contratos en borrador")
    # Events reference the contract; drop them with it (a draft has no evidence
    # value — nothing was ever sent to a counterparty).
    await db.execute(
        delete(ContractEvent).where(
            ContractEvent.contract_id == contract.id,
            ContractEvent.organization_id == contract.organization_id,
        )
    )
    await db.delete(contract)
    await audit(db, user_id=user.id, entity="contract", entity_id=contract_id, action="delete")
    await db.commit()
    return {"ok": True}


# ---- Document ----


@router.post("/{contract_id}/document", response_model=ContractOut)
async def upload_document(
    contract_id: uuid.UUID,
    file: UploadFile,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Attach the PDF to sign.

    Two artifacts are stored: the bytes exactly as uploaded (evidence, hashed on
    the certificate) and a normalized copy with page rotation baked into the
    content and active content stripped. Only the normalized one is ever stamped
    or served inline — and it is the one the field coordinates describe.
    """
    contract = await service.load_contract(db, contract_id)
    service.assert_draft(contract)

    data = await file.read()
    pdfops.validate_upload(data, file.filename or "documento.pdf")
    normalized, sizes = pdfops.normalize_pdf(data)

    original_doc = await persist_pdf_document(db, data, file.filename or "contrato.pdf")
    source_doc = await persist_pdf_document(db, normalized, f"{contract.title[:60]}.pdf")

    contract.original_document_id = original_doc.id
    contract.original_sha256 = original_doc.sha256
    contract.source_document_id = source_doc.id
    contract.page_count = len(sizes)
    contract.page_sizes = sizes
    # Geometry changed: any field placed against the previous document is stale.
    await db.execute(
        delete(ContractField).where(
            ContractField.contract_id == contract.id,
            ContractField.organization_id == contract.organization_id,
        )
    )

    await audit(db, user_id=user.id, entity="contract", entity_id=contract.id,
                action="upload", after={"pages": len(sizes), "sha256": original_doc.sha256})
    await db.commit()
    return await _load_out(db, contract_id)


@router.get("/{contract_id}/pdf")
async def get_contract_pdf(
    contract_id: uuid.UUID,
    variant: str = Query("auto", pattern="^(auto|source|signed|original)$"),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    contract = await service.load_contract(db, contract_id)
    if variant == "auto":
        variant = "signed" if contract.signed_document_id else "source"
    doc_id = {
        "signed": contract.signed_document_id,
        "source": contract.source_document_id,
        "original": contract.original_document_id,
    }[variant]
    if doc_id is None:
        raise NotFoundError("El contrato no tiene documento")
    doc = await db.get(Document, doc_id)
    if doc is None:
        raise NotFoundError("El contrato no tiene documento")
    # The pristine original may still carry whatever the uploader embedded, so
    # it is only ever offered as a download, never rendered inline.
    disposition = "attachment" if variant == "original" else "inline"
    return Response(
        read_bytes(doc.storage_path),
        media_type="application/pdf",
        headers={"Content-Disposition": f'{disposition}; filename="contrato.pdf"'},
    )


@router.get("/{contract_id}/pages/{page}.png")
async def get_contract_page(
    contract_id: uuid.UUID,
    page: int,
    w: int = Query(1400, ge=pdfops.MIN_RASTER_WIDTH, le=pdfops.MAX_RASTER_WIDTH),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Rasterized page for the field editor.

    The server owns rasterization so the coordinate space the user drags fields
    in and the one the stamper writes into are the same numbers, not two
    implementations that have to agree.

    Once the contract is signed the stamped document is served instead, matching
    the public signing view — staff reviewing a completed contract must see the
    signature, not the pristine original with empty field boxes over it. Its
    first pages are the same pages, so the stored geometry still describes them;
    the appended certificate simply falls outside page_sizes.
    """
    contract = await service.load_contract(db, contract_id)
    doc_id = contract.signed_document_id or contract.source_document_id
    if doc_id is None:
        raise NotFoundError("El contrato no tiene documento")
    doc = await db.get(Document, doc_id)
    if doc is None:
        raise NotFoundError("El contrato no tiene documento")
    png = pdfops.render_page_png(read_bytes(doc.storage_path), page, w)
    return Response(png, media_type="image/png", headers={
        # no-cache, NOT max-age: the URL is identical before and after signing,
        # so any freshness window serves the pre-signature raster from the
        # browser cache for that long. The ETag keeps revalidation to a 304.
        "Cache-Control": "private, no-cache",
        "ETag": f'"{doc.sha256[:24]}-{page}-{w}"',
    })


# ---- Signers and fields ----


@router.put("/{contract_id}/signers", response_model=ContractOut)
async def replace_signers(
    contract_id: uuid.UUID,
    body: list[SignerIn],
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Replace the signer set. v1 sends exactly one."""
    contract = await service.load_contract(db, contract_id)
    service.assert_draft(contract)
    emails = [s.email.lower() for s in body]
    if len(set(emails)) != len(emails):
        raise InvalidStateError("Hay firmantes repetidos con el mismo correo")

    # Fields point at signers; clear both so no field is orphaned.
    for table in (ContractField, ContractSigner):
        await db.execute(
            delete(table).where(
                table.contract_id == contract.id,
                table.organization_id == contract.organization_id,
            )
        )
    for position, item in enumerate(body):
        db.add(ContractSigner(
            contract_id=contract.id, position=position,
            name=item.name, email=str(item.email), role_label=item.role_label,
        ))
    await audit(db, user_id=user.id, entity="contract", entity_id=contract.id,
                action="signers", after={"count": len(body)})
    await db.commit()
    return await _load_out(db, contract_id)


@router.put("/{contract_id}/fields", response_model=ContractOut)
async def replace_fields(
    contract_id: uuid.UUID,
    body: list[FieldIn],
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Replace the whole field layout in one shot.

    The editor saves the layout as a unit, so a full replace is idempotent and
    cannot leave a half-applied set behind.
    """
    contract = await service.load_contract(db, contract_id)
    service.assert_draft(contract)
    if contract.source_document_id is None:
        raise InvalidStateError("Sube primero el PDF del contrato")

    known = {s.id for s in contract.signers}
    for item in body:
        service.validate_field_geometry(item.page, contract.page_count,
                                        item.x, item.y, item.w, item.h)
        if item.signer_id is not None and item.signer_id not in known:
            raise InvalidStateError("El campo apunta a un firmante que no existe")

    await db.execute(
        delete(ContractField).where(
            ContractField.contract_id == contract.id,
            ContractField.organization_id == contract.organization_id,
        )
    )
    for item in body:
        db.add(ContractField(contract_id=contract.id, **item.model_dump()))
    await audit(db, user_id=user.id, entity="contract", entity_id=contract.id,
                action="fields", after={"count": len(body)})
    await db.commit()
    return await _load_out(db, contract_id)


# ---- Lifecycle ----


@router.post("/{contract_id}/send", response_model=SendOut)
async def send_contract(
    contract_id: uuid.UUID,
    request: Request,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Mint the signing links and email them. draft -> sent."""
    from app.modules.contracts.emailer import send_sign_request

    contract = await service.load_contract(db, contract_id)
    service.assert_sendable(contract)

    settings: ContractSettings = await get_setting(db, "contracts")
    now = utcnow()
    contract.legal_notice = settings.legal_notice
    contract.status = ContractStatus.sent
    contract.sent_at = now
    if contract.expires_at is None:
        contract.expires_at = await service.default_expiry(db)

    for signer in contract.signers:
        signer.sign_token = service.mint_token()
        signer.token_expires_at = contract.expires_at
        signer.status = SignerStatus.sent
        signer.sent_at = now
    await service.record_event(db, contract, ContractEventKind.sent,
                               actor_user_id=user.id, actor_email=user.email,
                               ip=client_ip(request))
    await db.flush()

    delivered: list[str] = []
    failed: list[str] = []
    for signer in contract.signers:
        ok = await send_sign_request(db, contract, signer)
        (delivered if ok else failed).append(signer.email)

    await audit(db, user_id=user.id, entity="contract", entity_id=contract.id,
                action="send", after={"delivered": delivered, "failed": failed})
    await db.commit()
    return SendOut(status=contract.status, delivered=delivered, failed=failed)


@router.post("/{contract_id}/void", response_model=ContractOut)
async def void_contract(
    contract_id: uuid.UUID,
    body: VoidIn,
    request: Request,
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Cancel an in-flight contract and kill every outstanding link."""
    contract = await service.load_contract(db, contract_id)
    if contract.status not in service.OPEN_STATES:
        raise InvalidStateError("Solo se pueden anular contratos pendientes de firma")
    contract.status = ContractStatus.voided
    contract.voided_at = utcnow()
    contract.void_reason = body.reason
    for signer in contract.signers:
        signer.sign_token = None
    await service.record_event(db, contract, ContractEventKind.voided,
                               actor_user_id=user.id, actor_email=user.email,
                               ip=client_ip(request), meta={"reason": body.reason})
    await audit(db, user_id=user.id, entity="contract", entity_id=contract.id, action="void")
    await db.commit()
    return await _load_out(db, contract_id)


@router.get("/{contract_id}/events", response_model=list[EventOut])
async def list_events(
    contract_id: uuid.UUID,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await service.load_contract(db, contract_id)  # 404s across organizations
    rows = (await db.execute(
        select(ContractEvent)
        .where(ContractEvent.contract_id == contract_id)
        .order_by(ContractEvent.created_at)
    )).scalars().all()
    return [EventOut.model_validate(r) for r in rows]


@router.get("/{contract_id}/sign-links", response_model=dict)
async def sign_links(
    contract_id: uuid.UUID,
    _: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """The outstanding signing URLs, so staff can resend one by hand."""
    contract = await service.load_contract(db, contract_id)
    base = get_infra().public_url
    return {
        str(s.id): f"{base}/sign/{s.sign_token}"
        for s in contract.signers if s.sign_token
    }
