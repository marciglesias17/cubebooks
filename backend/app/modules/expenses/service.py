"""Expense document intake + review pipeline shared by upload/email/migration."""

import io
import uuid
from datetime import date
from decimal import Decimal
from pathlib import PurePosixPath
from typing import BinaryIO

from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit
from app.core.errors import ConflictError, DomainError, InvalidStateError, NotFoundError
from app.core.storage import store_bytes
from app.db.base import utcnow
from app.db.models.catalog import Category, CategoryKind, NumberSeries, SeriesDocType
from app.db.models.contacts import Contact, ContactKind
from app.db.models.documents import Document
from app.db.models.expenses import (
    Expense,
    ExpenseDocSource,
    ExpenseDocStatus,
    ExpenseDocument,
)
from app.db.models.orgs import Organization, OrganizationKind
from app.db.tenancy import require_current_org
from app.modules.invoicing import service as invoicing_service


class UnsupportedDocumentError(DomainError):
    """The uploaded bytes are neither a PDF nor a photo we can turn into one."""

    status_code = 415
    title = "Unsupported media type"


# Longest side of a converted photo, in pixels. A 12 MP phone picture shrinks to
# a few hundred kB while a till receipt stays perfectly legible for the model.
PHOTO_MAX_SIDE = 2200
# Pixels per inch declared in the PDF: 2200 px become an 11 in page, so viewers
# open the photo at a paper-like size instead of a poster.
PHOTO_PDF_DPI = 200.0
PHOTO_JPEG_QUALITY = 85
# Decoded-size ceilings: a small, highly compressible upload must not be able
# to expand into gigabytes of pixels. JPEG is decoded already downscaled
# (Image.draft), so a 48 MP phone photo costs little; PNG and WebP have no such
# shortcut and are held in full, at up to four bytes per pixel, before they can
# be shrunk, hence the lower limit.
PHOTO_MAX_PIXELS_JPEG = 80_000_000
PHOTO_MAX_PIXELS_OTHER = 25_000_000
# Leading bytes that are enough to tell the kind of file.
SNIFF_BYTES = 1024


def _sniff(data: bytes) -> str | None:
    """Identify an upload by its leading bytes; the filename and the declared
    content type are whatever the client says and prove nothing."""
    # Real-world PDFs may carry a few junk bytes before the header.
    if b"%PDF-" in data[:SNIFF_BYTES]:
        return "pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _check_photo_pixels(image: Image.Image) -> None:
    """Reject a picture whose decoded size is over the ceiling for its format.
    Reads the header only: nothing has been decoded yet."""
    limit = PHOTO_MAX_PIXELS_JPEG if image.format == "JPEG" else PHOTO_MAX_PIXELS_OTHER
    width, height = image.size
    if width * height > limit:
        raise UnsupportedDocumentError("Image is too large")


def _photo_to_pdf(data: bytes) -> bytes:
    """Render a photo as a single-page PDF: upright, RGB, bounded in size.

    The steps are ordered to keep as few full-size copies alive as possible:
    the picture is shrunk before transparency is flattened."""
    try:
        with Image.open(io.BytesIO(data)) as opened:
            _check_photo_pixels(opened)
            # Lets the JPEG decoder downscale while decoding (no-op elsewhere),
            # which keeps a 48 MP photo from being fully expanded in memory.
            opened.draft("RGB", (PHOTO_MAX_SIDE, PHOTO_MAX_SIDE))
            # Phones store the sensor orientation in EXIF instead of rotating
            # the pixels; without this a portrait receipt lands sideways.
            ImageOps.exif_transpose(opened, in_place=True)
            image: Image.Image = opened
            if image.mode == "P":
                # Palette images can only be resized without smoothing.
                image = image.convert("RGBA" if "transparency" in image.info else "RGB")
            elif image.mode not in ("RGB", "RGBA", "L", "LA"):
                image = image.convert("RGB")
            image.thumbnail((PHOTO_MAX_SIDE, PHOTO_MAX_SIDE), Image.Resampling.LANCZOS)
            if image.mode in ("RGBA", "LA"):
                # Flatten transparency onto white: PDF pages have no alpha.
                rgba = image if image.mode == "RGBA" else image.convert("RGBA")
                flat = Image.new("RGB", rgba.size, "white")
                flat.paste(rgba, mask=rgba.getchannel("A"))
                image = flat
            elif image.mode != "RGB":
                image = image.convert("RGB")
            out = io.BytesIO()
            # No timestamps: the same photo must yield the same bytes, or the
            # sha256 dedup in ingest_document would never match a re-upload.
            image.save(
                out, format="PDF", resolution=PHOTO_PDF_DPI, quality=PHOTO_JPEG_QUALITY,
                title=None, creationDate=None, modDate=None,
            )
            return out.getvalue()
    except UnsupportedDocumentError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise UnsupportedDocumentError("Image could not be read") from exc


def _unsupported(filename: str) -> UnsupportedDocumentError:
    return UnsupportedDocumentError(
        f"{filename}: only PDF, JPEG, PNG or WebP files are accepted"
    )


def check_upload(stream: BinaryIO, filename: str) -> None:
    """Cheap first look at a manual upload, without loading it: raises
    UnsupportedDocumentError (HTTP 415) unless it is a PDF or a photo whose
    header can be read and whose dimensions are within the limits.

    Meant for validating a whole batch before any of it is read into memory or
    converted. Reads a few kB and leaves the stream at its start. A photo that
    passes can still fail in normalize_upload when its pixel data is damaged.

    Blocking file I/O: call it through a worker thread from async code."""
    stream.seek(0)
    kind = _sniff(stream.read(SNIFF_BYTES))
    if kind is None:
        raise _unsupported(filename)
    if kind != "pdf":
        stream.seek(0)
        try:
            # Image.open parses the header and stops there; the pixels are
            # only decoded on load(). It does not close a stream it was given.
            _check_photo_pixels(Image.open(stream))
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
            raise UnsupportedDocumentError("Image could not be read") from exc
    stream.seek(0)


def normalize_upload(data: bytes, filename: str) -> tuple[bytes, str]:
    """Turn a manual upload into the PDF the rest of the pipeline expects.

    PDFs pass through untouched; JPEG, PNG and WebP photos (a receipt shot with
    the phone) become a one-page PDF named ``<stem>.pdf``. Anything else raises
    UnsupportedDocumentError (HTTP 415). Storing a PDF either way keeps the
    extractor, the worker and the file download unaware of images.

    CPU-bound for photos: call it through a worker thread from async code."""
    kind = _sniff(data)
    if kind is None:
        raise _unsupported(filename)
    if kind == "pdf":
        # The stored suffix and mime derive from the name, so make it agree
        # with the content when a PDF arrives under another extension.
        if not filename.lower().endswith(".pdf"):
            filename = f"{filename}.pdf"
        return data, filename
    stem = PurePosixPath(filename).stem or "foto"
    return _photo_to_pdf(data), f"{stem}.pdf"


async def ingest_document(
    db: AsyncSession,
    data: bytes,
    filename: str,
    source: ExpenseDocSource,
    uploaded_by: uuid.UUID | None = None,
    email_message_id: uuid.UUID | None = None,
    review_flags: list[str] | None = None,
) -> tuple[ExpenseDocument, bool]:
    """Store a document and create its ExpenseDocument.

    Returns (expense_document, is_new). Technical dedup: the same bytes
    (sha256) never create a second pending document.
    """
    sha, path = store_bytes(data, suffix=".pdf" if filename.lower().endswith(".pdf") else "")
    existing_doc = (
        await db.execute(select(Document).where(Document.sha256 == sha))
    ).scalar_one_or_none()
    if existing_doc is not None:
        existing_exp = (
            await db.execute(
                select(ExpenseDocument).where(ExpenseDocument.document_id == existing_doc.id)
            )
        ).scalar_one_or_none()
        if existing_exp is not None:
            return existing_exp, False
        doc = existing_doc
    else:
        doc = Document(
            sha256=sha, storage_path=path,
            mime="application/pdf" if filename.lower().endswith(".pdf") else "application/octet-stream",
            size=len(data), original_filename=filename, uploaded_by=uploaded_by,
        )
        db.add(doc)
        await db.flush()

    expense_doc = ExpenseDocument(
        source=source, document_id=doc.id, email_message_id=email_message_id,
        received_at=utcnow(), status=ExpenseDocStatus.received,
        review_flags=review_flags or [],
    )
    db.add(expense_doc)
    await db.flush()
    return expense_doc, True


async def expense_category_names(db: AsyncSession) -> list[str]:
    rows = (
        await db.execute(select(Category.name).where(Category.kind == CategoryKind.expense))
    ).scalars().all()
    return list(rows)


# ---- Shared purchase helpers (approve + manual creation) ----


class ApproveFields(BaseModel):
    """Reviewed & possibly corrected fields for turning an expense document into
    an Expense. Shared by the HTTP approve endpoint and the worker auto-approve
    path. Creating the supplier on the fly is supported by passing
    new_supplier_name instead of contact_id; personal expenses may instead carry
    just a merchant name (no contact created)."""

    contact_id: uuid.UUID | None = None
    new_supplier_name: str | None = None
    merchant: str | None = Field(default=None, max_length=150)
    new_supplier_tax_id: str | None = None
    new_supplier_iban: str | None = None
    new_supplier_email: str | None = None
    supplier_invoice_number: str | None = None
    issue_date: date | None = None
    due_date: date | None = None
    currency: str = "EUR"
    subtotal: Decimal = Decimal("0")
    tax_total: Decimal = Decimal("0")
    total: Decimal = Decimal("0")
    category_id: uuid.UUID | None = None
    tax_id: uuid.UUID | None = None


async def resolve_supplier(
    db: AsyncSession,
    *,
    contact_id: uuid.UUID | None,
    new_supplier_name: str | None,
    merchant: str | None = None,
    new_supplier_tax_id: str | None = None,
    new_supplier_iban: str | None = None,
    new_supplier_email: str | None = None,
) -> Contact | None:
    """Resolve an existing supplier or create one on the fly (flushed).

    A plain merchant name is also accepted (personal-mode expenses): in that
    case no contact exists and None is returned — the name is stored on the
    expense itself."""
    if contact_id is not None:
        contact = await db.get(Contact, contact_id)
        if contact is None:
            raise NotFoundError("Supplier not found")
        return contact
    if new_supplier_name:
        contact = Contact(
            kind=ContactKind.supplier, legal_name=new_supplier_name,
            tax_id=new_supplier_tax_id, iban=new_supplier_iban,
            email=new_supplier_email,
        )
        db.add(contact)
        await db.flush()
        return contact
    if merchant:
        return None
    raise InvalidStateError("Provide contact_id, new_supplier_name or merchant")


async def find_business_duplicate(
    db: AsyncSession,
    contact_id: uuid.UUID,
    supplier_invoice_number: str | None,
    total: Decimal,
) -> Expense | None:
    """Business dedup: same supplier + invoice number + total = same expense."""
    if not supplier_invoice_number:
        return None
    return (
        await db.execute(
            select(Expense).where(
                Expense.contact_id == contact_id,
                Expense.supplier_invoice_number == supplier_invoice_number,
                Expense.total == total,
            )
        )
    ).scalar_one_or_none()


async def post_expense_journal(db: AsyncSession, expense: Expense) -> None:
    """Post the purchase to the journal — business organizations only.

    Personal organizations track spending without formal books, so approving
    or creating an expense there must not touch the journal. Merchant-only
    expenses have no supplier account to credit either."""
    org = await db.get(Organization, require_current_org())
    if org is not None and org.kind == OrganizationKind.personal:
        return
    if expense.contact_id is None:
        return
    # Lazy import to avoid module cycles
    from app.modules.accounting import service as accounting

    await accounting.post_expense(db, expense)


async def assign_internal_number(db: AsyncSession, expense: Expense) -> None:
    """Reserve the next PUR number from the default purchase series."""
    series = (
        await db.execute(
            select(NumberSeries)
            .where(NumberSeries.doc_type == SeriesDocType.purchase)
            .order_by(NumberSeries.is_default.desc())
        )
    ).scalars().first()
    if series is None:
        return  # no purchase series configured: expense stays unnumbered
    _, expense.internal_number = await invoicing_service.next_number(
        db, series.id, expense.issue_date or date.today()
    )


async def approve_expense_document(
    db: AsyncSession,
    doc: ExpenseDocument,
    fields: ApproveFields,
    reviewed_by: uuid.UUID | None = None,
) -> Expense:
    """Turn a reviewed expense document into an Expense (and its journal entry),
    marking the document approved. Shared by the human review endpoint
    (reviewed_by=user.id) and the worker auto-approve path (reviewed_by=None).

    Raises InvalidStateError if the document isn't in a reviewable state,
    ConflictError if it was already approved or is a business duplicate (in
    which case the document is marked `duplicate` and the transaction committed).
    Commits on success."""
    if doc.status not in (ExpenseDocStatus.pending_review, ExpenseDocStatus.extracting,
                          ExpenseDocStatus.received):
        raise InvalidStateError(f"Document is {doc.status.value}, not reviewable")
    # Backstop against double-approval (and the resulting duplicate journal
    # entry): a document maps to at most one Expense.
    already = (await db.execute(
        select(Expense.id).where(Expense.expense_document_id == doc.id)
    )).scalar_one_or_none()
    if already is not None:
        raise ConflictError(f"Document already approved as expense {already}")

    contact = await resolve_supplier(
        db, contact_id=fields.contact_id, new_supplier_name=fields.new_supplier_name,
        merchant=fields.merchant,
        new_supplier_tax_id=fields.new_supplier_tax_id,
        new_supplier_iban=fields.new_supplier_iban,
        new_supplier_email=fields.new_supplier_email,
    )

    if contact is not None:
        dup = await find_business_duplicate(
            db, contact.id, fields.supplier_invoice_number, fields.total
        )
        if dup is not None:
            doc.status = ExpenseDocStatus.duplicate
            await db.commit()
            raise ConflictError(
                f"Duplicate: same supplier, number and total as expense {dup.id}"
            )

    expense = Expense(
        expense_document_id=doc.id, contact_id=contact.id if contact else None,
        merchant=fields.merchant,
        supplier_invoice_number=fields.supplier_invoice_number,
        issue_date=fields.issue_date, due_date=fields.due_date,
        currency=fields.currency, subtotal=fields.subtotal,
        tax_total=fields.tax_total, total=fields.total,
        category_id=fields.category_id, tax_id=fields.tax_id,
    )
    db.add(expense)
    await assign_internal_number(db, expense)
    doc.status = ExpenseDocStatus.approved
    doc.reviewed_by = reviewed_by
    doc.reviewed_at = utcnow()
    await db.flush()
    await post_expense_journal(db, expense)
    await audit(db, user_id=reviewed_by, entity="expense", entity_id=expense.id,
                action="approve",
                after={"supplier": contact.legal_name if contact else expense.merchant,
                       "total": str(expense.total)})
    await db.commit()
    return expense
