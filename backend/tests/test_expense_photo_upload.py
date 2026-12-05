"""Manual uploads accept phone photos (converted to a one-page PDF) and
reject anything that is neither a PDF nor a supported image; manual purchases
cannot be saved with a zero total."""

import io

import pytest
from PIL import Image
from pypdf import PdfReader

from app.modules.expenses.service import (
    PHOTO_MAX_PIXELS_OTHER,
    PHOTO_MAX_SIDE,
    UnsupportedDocumentError,
    check_upload,
    normalize_upload,
)


def _photo(fmt: str, size=(3000, 4000), color=(200, 30, 30), exif_orientation=None) -> bytes:
    image = Image.new("RGB", size, color)
    out = io.BytesIO()
    if exif_orientation is not None:
        exif = Image.Exif()
        exif[0x0112] = exif_orientation
        image.save(out, format=fmt, exif=exif)
    else:
        image.save(out, format=fmt)
    return out.getvalue()


def _page_size(pdf: bytes) -> tuple[float, float]:
    box = PdfReader(io.BytesIO(pdf)).pages[0].mediabox
    return float(box.width), float(box.height)


def test_pdf_passes_through_untouched():
    payload = b"%PDF-1.4 untouched bytes"
    assert normalize_upload(payload, "factura.pdf") == (payload, "factura.pdf")
    # A PDF under a misleading name is stored as a PDF anyway.
    assert normalize_upload(payload, "IMG_0001.jpg") == (payload, "IMG_0001.jpg.pdf")


def test_photo_becomes_a_bounded_single_page_pdf():
    data, name = normalize_upload(_photo("JPEG"), "IMG_0042.JPG")
    assert name == "IMG_0042.pdf"
    assert data.startswith(b"%PDF-")
    assert len(PdfReader(io.BytesIO(data)).pages) == 1
    width, height = _page_size(data)
    # Portrait kept, long side capped at PHOTO_MAX_SIDE px rendered at 200 dpi.
    assert height > width
    assert round(height) == round(PHOTO_MAX_SIDE / 200 * 72)


def test_exif_rotation_is_applied():
    # Orientation 6: sensor data is landscape, the picture was taken upright.
    data, _ = normalize_upload(_photo("JPEG", size=(4000, 3000), exif_orientation=6), "a.jpg")
    width, height = _page_size(data)
    assert height > width


def test_png_with_alpha_and_webp_are_accepted():
    rgba = Image.new("RGBA", (300, 200), (0, 0, 0, 0))
    out = io.BytesIO()
    rgba.save(out, format="PNG")
    data, name = normalize_upload(out.getvalue(), "captura.png")
    assert name == "captura.pdf" and data.startswith(b"%PDF-")
    data, _ = normalize_upload(_photo("WEBP", size=(400, 300)), "foto.webp")
    assert data.startswith(b"%PDF-")


def test_conversion_is_deterministic():
    # Same photo, same bytes: the sha256 dedup depends on it.
    photo = _photo("JPEG", size=(800, 600))
    assert normalize_upload(photo, "a.jpg")[0] == normalize_upload(photo, "b.jpg")[0]


def _big_png() -> bytes:
    """A PNG just over the non-JPEG pixel ceiling; tiny on disk."""
    side = int(PHOTO_MAX_PIXELS_OTHER**0.5) + 100
    out = io.BytesIO()
    Image.new("L", (side, side), 255).save(out, format="PNG", compress_level=1)
    return out.getvalue()


def test_png_over_the_pixel_ceiling_is_rejected_but_a_jpeg_that_size_is_not():
    # PNG and WebP are held fully decoded before they can be shrunk; JPEG is
    # decoded already downscaled, so the same dimensions are fine there.
    png = _big_png()
    with pytest.raises(UnsupportedDocumentError):
        normalize_upload(png, "enorme.png")
    side = int(PHOTO_MAX_PIXELS_OTHER**0.5) + 100
    data, _ = normalize_upload(_photo("JPEG", size=(side, side)), "grande.jpg")
    assert data.startswith(b"%PDF-")


def test_check_upload_reads_the_header_only_and_rewinds():
    for payload in (b"%PDF-1.4 whatever", _photo("JPEG", size=(400, 300))):
        stream = io.BytesIO(payload)
        check_upload(stream, "a")
        assert stream.tell() == 0 and not stream.closed
    # Dimensions come from the header: no need to decode to say no.
    with pytest.raises(UnsupportedDocumentError):
        check_upload(io.BytesIO(_big_png()), "enorme.png")
    for payload in (b"just some text", b"\xff\xd8\xff truncated garbage"):
        with pytest.raises(UnsupportedDocumentError):
            check_upload(io.BytesIO(payload), "a")


def test_upload_batch_with_a_damaged_photo_stores_and_queues_nothing(client, admin, monkeypatch):
    """A photo with a readable header can still fail while it is converted,
    after the files before it were handled: the batch must stay all or
    nothing. (Whether Pillow gives up on a given damaged file depends on the
    process-wide LOAD_TRUNCATED_IMAGES switch, which WeasyPrint turns on, so
    the conversion failure is injected here.)"""
    from app.modules.expenses import router as expenses_router
    from tests.conftest import stub_queue

    real = expenses_router.normalize_upload

    def failing(data: bytes, filename: str):
        if filename == "cortada.jpg":
            raise UnsupportedDocumentError("Image could not be read")
        return real(data, filename)

    monkeypatch.setattr(expenses_router, "normalize_upload", failing)
    before_jobs = len(stub_queue.jobs)
    before_docs = {d["id"] for d in client.get("/api/expenses/documents").json()}
    good = b"%PDF-1.4 good file before a damaged photo 2072"
    for bad_name, bad in (
        # Passes the header check, fails in the conversion.
        ("cortada.jpg", _photo("JPEG", size=(1200, 1600), color=(7, 77, 177))),
        # Refused by the header check, before anything is read.
        ("enorme.png", _big_png()),
    ):
        result = client.post(
            "/api/expenses/documents/upload",
            files=[
                ("files", ("buena.pdf", io.BytesIO(good), "application/pdf")),
                ("files", (bad_name, io.BytesIO(bad), "image/jpeg")),
            ],
        )
        assert result.status_code == 415, (bad_name, result.text)
    assert len(stub_queue.jobs) == before_jobs
    assert {d["id"] for d in client.get("/api/expenses/documents").json()} == before_docs


def test_upload_batch_keeps_order_and_skips_empty_files(client, admin):
    from tests.conftest import stub_queue

    before = len(stub_queue.jobs)
    pdf = b"%PDF-1.4 first of a mixed batch 2072"
    photo = _photo("PNG", size=(640, 480), color=(3, 133, 33))
    upload = client.post(
        "/api/expenses/documents/upload",
        files=[
            ("files", ("uno.pdf", io.BytesIO(pdf), "application/pdf")),
            ("files", ("vacio.pdf", io.BytesIO(b""), "application/pdf")),
            ("files", ("dos.png", io.BytesIO(photo), "image/png")),
        ],
    )
    assert upload.status_code == 201, upload.text
    docs = upload.json()
    assert len(docs) == 2
    assert len(stub_queue.jobs) == before + 2
    first = client.get(f"/api/expenses/documents/{docs[0]['id']}/file")
    assert first.content == pdf
    second = client.get(f"/api/expenses/documents/{docs[1]['id']}/file")
    assert second.content.startswith(b"%PDF-") and second.content != pdf
    for doc in docs:
        client.delete(f"/api/expenses/documents/{doc['id']}")


def test_upload_photo_endpoint_and_dedup(client, admin):
    from tests.conftest import stub_queue

    photo = _photo("JPEG", size=(1200, 1600), color=(12, 99, 201))
    before = len(stub_queue.jobs)
    upload = client.post(
        "/api/expenses/documents/upload",
        files={"files": ("tique.jpg", io.BytesIO(photo), "image/jpeg")},
    )
    assert upload.status_code == 201, upload.text
    doc = upload.json()[0]
    assert len(stub_queue.jobs) == before + 1

    served = client.get(f"/api/expenses/documents/{doc['id']}/file")
    assert served.status_code == 200
    assert served.headers["content-type"] == "application/pdf"
    assert served.content.startswith(b"%PDF-")

    again = client.post(
        "/api/expenses/documents/upload",
        files={"files": ("otra-vez.jpg", io.BytesIO(photo), "image/jpeg")},
    )
    assert again.json()[0]["id"] == doc["id"]
    assert len(stub_queue.jobs) == before + 1

    client.delete(f"/api/expenses/documents/{doc['id']}")


def test_upload_rejects_unsupported_and_broken_files(client, admin):
    from tests.conftest import stub_queue

    before = len(stub_queue.jobs)
    good = b"%PDF-1.4 good file in a rejected batch 2071"
    for name, payload, mime in (
        ("notas.txt", b"just some text", "text/plain"),
        ("disfrazado.pdf", b"PK\x03\x04 a zip named pdf", "application/pdf"),
        ("rota.jpg", b"\xff\xd8\xff truncated garbage", "image/jpeg"),
    ):
        # The bad file comes second: nothing of the batch may be stored.
        result = client.post(
            "/api/expenses/documents/upload",
            files=[
                ("files", ("buena.pdf", io.BytesIO(good), "application/pdf")),
                ("files", (name, io.BytesIO(payload), mime)),
            ],
        )
        assert result.status_code == 415, (name, result.text)
    assert len(stub_queue.jobs) == before
    docs = client.get("/api/expenses/documents").json()
    assert len(docs) == len({d["id"] for d in docs})


def test_manual_purchase_rejects_zero_total(client, admin):
    listing = client.get("/api/expenses", params={"q": "Comercio Cero 2071"}).json()
    assert listing["total"] == 0
    zero = client.post("/api/expenses", json={
        "merchant": "Comercio Cero 2071",
        "subtotal": "0.00", "tax_total": "0.00", "total": "0.00",
    })
    assert zero.status_code == 422, zero.text
    assert client.get("/api/expenses", params={"q": "Comercio Cero 2071"}).json()["total"] == 0
