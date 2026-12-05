"""Contract lifecycle: state machine, tokens, evidence trail, finalization.

Shared by the authenticated router and the public signing router.

Two rules govern every write in this module and both are easy to get wrong:

1. **Bulk UPDATE/DELETE are not tenant-scoped.** The listener in
   ``app/db/tenancy.py`` only injects the organization filter when
   ``execute_state.is_select``. Every conditional UPDATE here therefore carries
   an explicit ``organization_id`` predicate. The "you cannot forget to filter"
   guarantee applies to reads, not to these writes.

2. **A signature must never be lost to a PDF engine failure.** The signature is
   committed first; producing the stamped artifact is a separate, idempotent,
   retryable step (``finalize_contract``).
"""

import secrets
import uuid
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import InvalidStateError, NotFoundError
from app.core.settings_service import ContractSettings, get_setting
from app.core.storage import read_bytes, sha256_hex
from app.db.base import utcnow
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
from app.db.tenancy import tenant_context, untenanted

# token_urlsafe(32) -> 43 chars. Deliberately larger than the 24 bytes used for
# invoice share links: this token authorizes a legally binding act, not a
# read-only view.
_TOKEN_BYTES = 32

# States in which a contract is still awaiting signatures.
OPEN_STATES = (ContractStatus.sent, ContractStatus.viewed, ContractStatus.partially_signed)


def mint_token() -> str:
    return secrets.token_urlsafe(_TOKEN_BYTES)


async def load_contract(db: AsyncSession, contract_id: uuid.UUID) -> Contract:
    """Load a contract with signers and fields, tenant-scoped by the listener.

    ``populate_existing`` is load-bearing, not decoration: the sessionmaker sets
    ``expire_on_commit=False``, so without it a re-query after a write returns
    the identity-map instance with its *stale* collections. Endpoints that
    replace signers or fields and then serialize the result would answer 200
    with the old contents.
    """
    stmt = (
        select(Contract)
        .execution_options(populate_existing=True)
        .options(selectinload(Contract.signers), selectinload(Contract.fields))
        .where(Contract.id == contract_id)
    )
    contract = (await db.execute(stmt)).scalar_one_or_none()
    if contract is None:
        raise NotFoundError("Contrato no encontrado")
    return contract


def assert_draft(contract: Contract) -> None:
    if contract.status != ContractStatus.draft:
        raise InvalidStateError("Solo se pueden modificar contratos en borrador")


async def record_event(
    db: AsyncSession,
    contract: Contract,
    kind: ContractEventKind,
    *,
    signer: ContractSigner | None = None,
    actor_user_id: uuid.UUID | None = None,
    actor_email: str | None = None,
    ip: str | None = None,
    user_agent: str | None = None,
    meta: dict | None = None,
) -> ContractEvent:
    """Append one row to the evidence trail. Never updated, never deleted."""
    event = ContractEvent(
        contract_id=contract.id,
        signer_id=signer.id if signer is not None else None,
        kind=kind,
        actor_user_id=actor_user_id,
        actor_email=actor_email or (signer.email if signer is not None else None),
        ip=ip,
        # The column is String(300); a crafted UA must not blow up the INSERT.
        user_agent=(user_agent or "")[:300] or None,
        meta=meta,
    )
    db.add(event)
    return event


async def resolve_sign_token(db: AsyncSession, token: str) -> tuple[ContractSigner, Contract]:
    """Resolve a signing token to (signer, contract) with no authentication.

    The token itself is the capability, so the lookup bypasses tenant scoping —
    exactly like app/modules/invoicing/share.py. The caller MUST wrap everything
    that follows in tenant_context(contract.organization_id).

    Anything unusable (unknown token, revoked, expired, contract no longer open)
    is a flat 404: a probing client learns nothing about which case it hit.
    """
    if not token or len(token) > 64:
        raise NotFoundError("Documento no encontrado")
    with untenanted():
        signer = (
            await db.execute(select(ContractSigner).where(ContractSigner.sign_token == token))
        ).scalar_one_or_none()
        if signer is None:
            raise NotFoundError("Documento no encontrado")
        contract = (
            await db.execute(
                select(Contract)
                .options(selectinload(Contract.signers), selectinload(Contract.fields))
                .where(Contract.id == signer.contract_id)
            )
        ).scalar_one_or_none()
    if contract is None:
        raise NotFoundError("Documento no encontrado")

    now = utcnow()
    if signer.token_expires_at is not None and signer.token_expires_at < now:
        raise NotFoundError("Documento no encontrado")
    # The token stays resolvable after signing so the signer can still fetch
    # their copy; only dead contracts 404.
    if contract.status in (ContractStatus.voided, ContractStatus.expired):
        raise NotFoundError("Documento no encontrado")
    return signer, contract


async def claim_signature(db: AsyncSession, signer: ContractSigner, **values) -> None:
    """Atomically flip a signer to `signed`, or raise if already resolved.

    This conditional UPDATE — not a read-then-write — is what makes signing
    idempotent under a double-submitted form and safe under two concurrent
    requests. The organization_id predicate is mandatory: bulk UPDATEs bypass
    the tenant listener entirely.
    """
    result = await db.execute(
        update(ContractSigner)
        .where(
            ContractSigner.id == signer.id,
            ContractSigner.organization_id == signer.organization_id,
            ContractSigner.status.notin_([SignerStatus.signed, SignerStatus.declined]),
        )
        .values(**values)
    )
    if result.rowcount != 1:
        raise InvalidStateError("Este documento ya ha sido firmado o rechazado")


async def claim_completion(db: AsyncSession, contract: Contract) -> bool:
    """Claim the right to build the signed artifact. False if someone else won."""
    now = utcnow()
    result = await db.execute(
        update(Contract)
        .where(
            Contract.id == contract.id,
            Contract.organization_id == contract.organization_id,
            Contract.status != ContractStatus.completed,
        )
        .values(status=ContractStatus.completed, completed_at=now)
    )
    return result.rowcount == 1


def validate_field_geometry(page: int, page_count: int, x, y, w, h) -> None:
    """Reject boxes that fall outside the page.

    Deliberately a 422 rather than a silent clamp: a client that computed a
    stamp off the page has a bug, and quietly moving it would put a signature
    somewhere nobody agreed to.
    """
    if page < 0 or page >= page_count:
        raise InvalidStateError(f"La página {page + 1} no existe en el documento")
    fx, fy, fw, fh = float(x), float(y), float(w), float(h)
    if fw <= 0 or fh <= 0:
        raise InvalidStateError("El campo debe tener un tamaño mayor que cero")
    if fx < 0 or fy < 0 or fx + fw > 1.0001 or fy + fh > 1.0001:
        raise InvalidStateError("El campo se sale de los límites de la página")


def assert_sendable(contract: Contract) -> None:
    """Everything that must hold before a contract can leave the building."""
    if contract.status != ContractStatus.draft:
        raise InvalidStateError("El contrato ya ha sido enviado")
    if contract.source_document_id is None:
        raise InvalidStateError("Sube primero el PDF del contrato")
    if not contract.signers:
        raise InvalidStateError("Añade al menos un firmante")
    for signer in contract.signers:
        if not signer.email:
            raise InvalidStateError(f"El firmante {signer.name} no tiene correo electrónico")
        owned = [f for f in contract.fields if f.signer_id == signer.id]
        if not any(f.kind == FieldKind.signature for f in owned):
            raise InvalidStateError(
                f"El firmante {signer.name} no tiene ningún campo de firma asignado"
            )


async def default_expiry(db: AsyncSession):
    settings: ContractSettings = await get_setting(db, "contracts")
    return utcnow() + timedelta(days=settings.default_expiry_days)


async def finalize_contract(db: AsyncSession, contract: Contract) -> Contract:
    """Build the signed artifact: stamp the fields, append the certificate, store it.

    Idempotent — a second call after a successful one is a no-op — and safe to
    retry from the worker if WeasyPrint was unavailable the first time. The
    caller must hold the tenant context and must already have committed the
    signatures themselves.
    """
    from app.modules.contracts import pdfops
    from app.modules.contracts.certificate import render_certificate_pdf
    from app.modules.invoicing.pdf import persist_pdf_document

    if contract.signed_document_id is not None:
        return contract
    if not await claim_completion(db, contract):
        return contract

    now = utcnow()
    source_doc = await db.get(Document, contract.source_document_id)
    if source_doc is None:
        raise InvalidStateError("Falta el documento original del contrato")
    source = read_bytes(source_doc.storage_path)

    signers = (
        await db.execute(
            select(ContractSigner)
            .where(ContractSigner.contract_id == contract.id)
            .order_by(ContractSigner.position)
        )
    ).scalars().all()
    signature_images: dict[uuid.UUID, bytes] = {}
    for signer in signers:
        if signer.signature_document_id is None:
            continue
        doc = await db.get(Document, signer.signature_document_id)
        if doc is not None:
            signature_images[signer.id] = read_bytes(doc.storage_path)

    fields = (
        await db.execute(select(ContractField).where(ContractField.contract_id == contract.id))
    ).scalars().all()

    by_page: dict[int, list[dict]] = {}
    for field in fields:
        entry = {
            "kind": field.kind.value,
            "x": field.x, "y": field.y, "w": field.w, "h": field.h,
            "value": field.value,
            "font_size_pt": field.font_size_pt,
            "image": signature_images.get(field.signer_id)
            if field.kind in (FieldKind.signature, FieldKind.initials)
            else None,
        }
        by_page.setdefault(field.page, []).append(entry)

    stamped = pdfops.stamp_fields(source, by_page)
    body_sha256 = sha256_hex(stamped)

    events = (
        await db.execute(
            select(ContractEvent)
            .where(ContractEvent.contract_id == contract.id)
            .order_by(ContractEvent.created_at)
        )
    ).scalars().all()

    certificate = await render_certificate_pdf(
        db, contract, list(signers), list(events), body_sha256, now
    )
    final = pdfops.append_pdf(stamped, certificate)

    filename = f"{contract.title[:60].strip() or 'contrato'}-firmado.pdf"
    doc = await persist_pdf_document(db, final, filename)
    contract.signed_document_id = doc.id
    contract.signed_sha256 = doc.sha256
    contract.status = ContractStatus.completed
    contract.completed_at = now

    await record_event(db, contract, ContractEventKind.certificate_generated,
                       meta={"body_sha256": body_sha256, "signed_sha256": doc.sha256})
    await record_event(db, contract, ContractEventKind.completed)
    return contract


async def finalize_in_worker(contract_id: uuid.UUID) -> str:
    """Retry entry point: resolve the contract cross-org, then finalize it."""
    from app.db.session import async_session

    async with async_session() as db:
        with untenanted():
            contract = (
                await db.execute(select(Contract).where(Contract.id == contract_id))
            ).scalar_one_or_none()
        if contract is None:
            return "contract not found"
        with tenant_context(contract.organization_id):
            contract = await load_contract(db, contract_id)
            await finalize_contract(db, contract)
            await db.commit()
        return f"finalized {contract_id}"
