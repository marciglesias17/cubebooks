"""PDF primitives for the contracts module: validate, normalize, rasterize, stamp.

The whole module rests on one geometric contract: field coordinates are
normalized to 0..1 with a **top-left** origin, relative to the page box of the
*normalized* document. Two consequences that are easy to lose sight of:

  - Rotation is baked into the page content at upload (``normalize_pdf``), so
    every page here has ``/Rotate 0``. Without that, ``to_pdf_rect`` would need
    a four-case rotation matrix — easy to get subtly wrong, hard to test, and
    it would silently displace signatures on scanned documents.
  - The browser stores exactly what it renders (CSS percentages), so the only
    coordinate conversion in the system is ``to_pdf_rect``, which flips Y once
    because PDF's origin is bottom-left.

Heavy imports (pypdfium2, reportlab) are deferred into the functions that need
them, matching how ``app/modules/invoicing/pdf.py`` defers WeasyPrint: a broken
or missing native library must surface as an actionable 422, never as a boot
failure.
"""

import base64
import io
import math

from pypdf import PdfReader, PdfWriter

from app.core.errors import InvalidStateError

# Upload limits. The page cap keeps a single rasterize/stamp pass bounded; the
# dimension cap rejects PDFs whose MediaBox would make reportlab allocate absurd
# canvases (14400 pt = 200 inch, the PDF spec's own maximum).
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_PAGES = 100
MAX_PAGE_POINTS = 14400

# Signature image limits, applied before and after decoding.
MAX_SIGNATURE_B64_BYTES = 512 * 1024
MAX_SIGNATURE_PIXELS = 4_000_000
SIGNATURE_MAX_DIM = 1200

# Rasterization bounds for the field editor and signing page.
MIN_RASTER_WIDTH = 400
MAX_RASTER_WIDTH = 2000


def _read(data: bytes) -> PdfReader:
    """Parse bytes into a reader, turning every failure into a 422.

    Owner-password-only PDFs are common in the wild (printing restricted, but
    readable), so an empty-password decrypt is attempted before giving up.
    """
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                if reader.decrypt("") == 0:
                    raise InvalidStateError("El PDF está protegido con contraseña")
            except InvalidStateError:
                raise
            except Exception as exc:
                raise InvalidStateError("El PDF está protegido con contraseña") from exc
        # Touch the page tree: a truncated file often parses lazily and only
        # blows up here.
        _ = len(reader.pages)
        return reader
    except InvalidStateError:
        raise
    except Exception as exc:
        raise InvalidStateError(f"No se ha podido leer el PDF: {exc}") from exc


def validate_upload(data: bytes, filename: str = "documento.pdf") -> None:
    """Reject anything that is not a sane, stampable PDF.

    Content is sniffed from the bytes, never from the client-supplied
    content-type or file extension.
    """
    if not data:
        raise InvalidStateError("El archivo está vacío")
    if len(data) > MAX_UPLOAD_BYTES:
        raise InvalidStateError(
            f"{filename} supera el límite de {MAX_UPLOAD_BYTES // (1024 * 1024)} MB"
        )
    if data[:5] != b"%PDF-":
        raise InvalidStateError("El archivo no es un PDF")

    reader = _read(data)
    pages = len(reader.pages)
    if pages == 0:
        raise InvalidStateError("El PDF no tiene páginas")
    if pages > MAX_PAGES:
        raise InvalidStateError(f"El PDF tiene {pages} páginas (máximo {MAX_PAGES})")
    for index, page in enumerate(reader.pages):
        box = page.mediabox
        width, height = float(box.width), float(box.height)
        if width <= 1 or height <= 1 or width > MAX_PAGE_POINTS or height > MAX_PAGE_POINTS:
            raise InvalidStateError(f"La página {index + 1} tiene un tamaño no válido")


def normalize_pdf(data: bytes) -> tuple[bytes, list[dict]]:
    """Return (normalized_bytes, page_sizes) ready to be stamped.

    Two transformations, both load-bearing:

    1. Page rotation is transferred into the content stream, so every page ends
       up at /Rotate 0 and the coordinate mapping needs no special cases.
    2. Active content is stripped — /OpenAction, /AA, embedded JavaScript,
       attachments, and the AcroForm with its widget annotations. The result is
       what gets served inline to a counterparty who is about to sign it; the
       pristine original is kept separately and only ever offered as a
       download.
    """
    reader = _read(data)
    writer = PdfWriter()
    for source in reader.pages:
        # pypdf 7 only transforms pages that already belong to a writer.
        page = writer.add_page(source)
        page.transfer_rotation_to_content()
        # Drop annotations (form widgets, links, embedded media) — a signing
        # surface must not carry interactive content we did not put there.
        if "/Annots" in page:
            del page["/Annots"]

    root = writer._root_object
    for key in ("/OpenAction", "/AA", "/Names", "/AcroForm", "/JavaScript"):
        if key in root:
            del root[key]

    buf = io.BytesIO()
    writer.write(buf)
    normalized = buf.getvalue()

    # Re-read the written bytes rather than trusting the in-memory pages: the
    # sizes recorded here must describe the artifact that will actually be
    # stamped and rasterized.
    sizes = page_sizes(normalized)
    return normalized, sizes


def page_sizes(data: bytes) -> list[dict]:
    """Per-page width/height in PDF points, in page order."""
    reader = _read(data)
    out: list[dict] = []
    for page in reader.pages:
        box = page.cropbox if page.cropbox is not None else page.mediabox
        out.append({"width": round(float(box.width), 2), "height": round(float(box.height), 2)})
    return out


def to_pdf_rect(
    x: float, y: float, w: float, h: float, page_w: float, page_h: float
) -> tuple[float, float, float, float]:
    """Normalized top-left box -> PDF points bottom-left box.

    The single Y flip in the codebase. Rotation is already baked into the page
    content by ``normalize_pdf``, so there are no orientation cases to handle.
    """
    return (
        x * page_w,
        page_h - (y + h) * page_h,
        w * page_w,
        h * page_h,
    )


def render_page_png(data: bytes, page_index: int, width_px: int) -> bytes:
    """Rasterize one page to PNG at the requested pixel width.

    The editor and the signing page both consume this, which is precisely why
    the server owns rasterization: the coordinate space the user drags fields
    in and the coordinate space the stamper writes into are then the same
    numbers, not two implementations that have to agree.
    """
    import pypdfium2 as pdfium

    width_px = max(MIN_RASTER_WIDTH, min(MAX_RASTER_WIDTH, int(width_px)))
    try:
        doc = pdfium.PdfDocument(data)
    except Exception as exc:
        raise InvalidStateError(f"No se ha podido abrir el PDF: {exc}") from exc
    try:
        if page_index < 0 or page_index >= len(doc):
            raise InvalidStateError("La página no existe")
        page = doc[page_index]
        page_w, _page_h = page.get_size()
        scale = width_px / float(page_w) if page_w else 1.0
        image = page.render(scale=scale).to_pil()
        buf = io.BytesIO()
        image.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    finally:
        doc.close()


def normalize_signature_png(data_url: str) -> bytes:
    """Validate a data-URL signature image and re-encode it to clean PNG bytes.

    Re-encoding through Pillow is the point: it discards any payload smuggled
    into the original file's ancillary chunks, and normalizes whatever the
    browser's canvas produced into something reportlab will draw predictably.
    """
    from PIL import Image

    prefix = "data:image/png;base64,"
    if not isinstance(data_url, str) or not data_url.startswith(prefix):
        raise InvalidStateError("La firma debe ser una imagen PNG")
    payload = data_url[len(prefix):]
    if len(payload) > MAX_SIGNATURE_B64_BYTES:
        raise InvalidStateError("La imagen de la firma es demasiado grande")
    try:
        raw = base64.b64decode(payload, validate=True)
    except Exception as exc:
        raise InvalidStateError("La firma no es una imagen válida") from exc

    # Guard the decompression bomb before Pillow allocates the full bitmap.
    previous_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_SIGNATURE_PIXELS
    try:
        image = Image.open(io.BytesIO(raw))
        if image.format != "PNG":
            raise InvalidStateError("La firma debe ser una imagen PNG")
        if image.width * image.height > MAX_SIGNATURE_PIXELS:
            raise InvalidStateError("La imagen de la firma es demasiado grande")
        image = image.convert("RGBA")
        if max(image.size) > SIGNATURE_MAX_DIM:
            ratio = SIGNATURE_MAX_DIM / float(max(image.size))
            image = image.resize(
                (max(1, int(image.width * ratio)), max(1, int(image.height * ratio))),
                Image.LANCZOS,
            )
        out = io.BytesIO()
        image.save(out, format="PNG", optimize=True)
        return out.getvalue()
    except InvalidStateError:
        raise
    except Exception as exc:
        raise InvalidStateError("La firma no es una imagen válida") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = previous_limit


def _fit_font_size(text: str, box_w: float, box_h: float, font: str, start: float) -> float:
    """Largest size in `font` at which `text` still fits the box width."""
    from reportlab.pdfbase import pdfmetrics

    size = max(4.0, min(start, box_h))
    while size > 4.0 and pdfmetrics.stringWidth(text, font, size) > box_w:
        size -= 0.5
    return size


def _draw_field(canvas, field: dict, rect: tuple[float, float, float, float]) -> None:
    """Draw one resolved field onto the overlay canvas at `rect` (PDF points)."""
    from reportlab.lib.utils import ImageReader

    x, y, w, h = rect
    kind = field["kind"]

    if kind in ("signature", "initials"):
        image_bytes = field.get("image")
        if image_bytes:
            reader = ImageReader(io.BytesIO(image_bytes))
            img_w, img_h = reader.getSize()
            # Preserve aspect and centre inside the box: stretching a
            # handwritten scrawl to an arbitrary rectangle looks forged.
            scale = min(w / img_w, h / img_h) if img_w and img_h else 1.0
            draw_w, draw_h = img_w * scale, img_h * scale
            canvas.drawImage(
                reader,
                x + (w - draw_w) / 2,
                y + (h - draw_h) / 2,
                width=draw_w,
                height=draw_h,
                mask="auto",
            )
        elif field.get("value"):
            # Typed signature: vector text, crisper than rasterizing a font.
            text = str(field["value"])
            size = _fit_font_size(text, w * 0.95, h * 0.8, "Helvetica-Oblique", h * 0.7)
            canvas.setFont("Helvetica-Oblique", size)
            canvas.drawString(x + w * 0.02, y + (h - size * 0.72) / 2, text)

    elif kind == "checkbox":
        side = min(w, h)
        cx, cy = x + (w - side) / 2, y + (h - side) / 2
        canvas.setLineWidth(1)
        canvas.rect(cx, cy, side, side)
        if str(field.get("value", "")).lower() in ("true", "1", "sí", "si", "yes"):
            canvas.setLineWidth(max(1.0, side * 0.12))
            canvas.line(cx + side * 0.2, cy + side * 0.5, cx + side * 0.45, cy + side * 0.22)
            canvas.line(cx + side * 0.45, cy + side * 0.22, cx + side * 0.8, cy + side * 0.75)

    else:  # date, text
        text = str(field.get("value") or "")
        if not text:
            return
        size = _fit_font_size(text, w * 0.96, h, "Helvetica", float(field.get("font_size_pt") or 10))
        canvas.setFont("Helvetica", size)
        canvas.drawString(x + w * 0.02, y + (h - size * 0.72) / 2, text)


def stamp_fields(source: bytes, fields_by_page: dict[int, list[dict]]) -> bytes:
    """Burn resolved field values into the source PDF and return the new bytes.

    `fields_by_page` maps a 0-based page index to dicts of
    ``{kind, x, y, w, h, value, image, font_size_pt}`` where x/y/w/h are
    normalized. Pages with no fields are copied through untouched.
    """
    from reportlab.pdfgen import canvas as rl_canvas

    reader = _read(source)
    writer = PdfWriter()

    for index, source_page in enumerate(reader.pages):
        # pypdf 7 only merges into pages that already belong to a writer.
        page = writer.add_page(source_page)
        fields = fields_by_page.get(index) or []
        if fields:
            box = page.cropbox if page.cropbox is not None else page.mediabox
            page_w, page_h = float(box.width), float(box.height)
            buf = io.BytesIO()
            overlay = rl_canvas.Canvas(buf, pagesize=(page_w, page_h))
            for field in fields:
                rect = to_pdf_rect(
                    float(field["x"]), float(field["y"]),
                    float(field["w"]), float(field["h"]),
                    page_w, page_h,
                )
                if not all(math.isfinite(v) for v in rect):
                    continue
                _draw_field(overlay, field, rect)
            overlay.save()
            buf.seek(0)
            page.merge_page(PdfReader(buf).pages[0])

    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def append_pdf(base: bytes, extra: bytes) -> bytes:
    """Concatenate `extra` after `base` (used to attach the certificate)."""
    writer = PdfWriter()
    for source in (base, extra):
        for page in _read(source).pages:
            writer.add_page(page)
    writer.add_metadata({"/Producer": "CubeBooks", "/Creator": "CubeBooks Contratos"})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
