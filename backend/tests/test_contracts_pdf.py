"""Unit tests for the PDF primitives behind contract signing.

Pure functions, no HTTP and no database: this is where the geometry is pinned
down. If to_pdf_rect drifts, signatures land in the wrong place on a legally
binding document and nothing else in the suite would notice.
"""

import base64
import io

import pytest
from pypdf import PdfReader

from app.core.errors import InvalidStateError
from app.modules.contracts import pdfops
from tests.test_contracts import make_pdf

A4_W, A4_H = 595.28, 841.89


# ---- Coordinate mapping ----


def test_full_page_box_maps_to_the_whole_mediabox():
    assert pdfops.to_pdf_rect(0, 0, 1, 1, A4_W, A4_H) == (0.0, 0.0, A4_W, A4_H)


def test_top_left_quadrant_maps_to_the_upper_half_in_pdf_space():
    """Normalized origin is top-left; PDF's is bottom-left, so y flips."""
    x, y, w, h = pdfops.to_pdf_rect(0, 0, 0.5, 0.5, 600, 800)
    assert (x, w, h) == (0.0, 300.0, 400.0)
    assert y == 400.0, "a box at the top of the page must sit in the upper half"


def test_bottom_right_corner_maps_to_the_origin_corner():
    x, y, w, h = pdfops.to_pdf_rect(0.9, 0.9, 0.1, 0.1, 600, 800)
    assert (round(x), round(y)) == (540, 0)
    assert (round(w), round(h)) == (60, 80)


def test_mapping_is_proportional_to_page_size():
    """The same normalized box must scale to Letter and A4 alike."""
    a4 = pdfops.to_pdf_rect(0.25, 0.25, 0.5, 0.5, A4_W, A4_H)
    letter = pdfops.to_pdf_rect(0.25, 0.25, 0.5, 0.5, 612, 792)
    assert a4[2] == pytest.approx(A4_W * 0.5)
    assert letter[2] == pytest.approx(612 * 0.5)


# ---- Upload validation ----


def test_validate_rejects_non_pdf_bytes():
    with pytest.raises(InvalidStateError, match="no es un PDF"):
        pdfops.validate_upload(b"soy un txt disfrazado")


def test_validate_rejects_empty_input():
    with pytest.raises(InvalidStateError, match="vacío"):
        pdfops.validate_upload(b"")


def test_validate_rejects_pdf_magic_with_garbage_body():
    with pytest.raises(InvalidStateError):
        pdfops.validate_upload(b"%PDF-1.7\nesto no es una estructura valida")


def test_validate_rejects_an_oversized_upload():
    with pytest.raises(InvalidStateError, match="límite"):
        pdfops.validate_upload(b"%PDF-" + b"0" * (pdfops.MAX_UPLOAD_BYTES + 1))


def test_validate_accepts_a_real_pdf():
    pdfops.validate_upload(make_pdf(3))  # must not raise


# ---- Normalization ----


def test_normalize_bakes_rotation_into_the_content():
    rotated = make_pdf(1, rotate=90)
    assert PdfReader(io.BytesIO(rotated)).pages[0].get("/Rotate") == 90

    normalized, sizes = pdfops.normalize_pdf(rotated)
    page = PdfReader(io.BytesIO(normalized)).pages[0]
    assert page.get("/Rotate") in (0, None)
    # Portrait source rotated 90 degrees is a landscape page.
    assert sizes[0]["width"] > sizes[0]["height"]


def test_normalize_preserves_page_count_and_sizes():
    normalized, sizes = pdfops.normalize_pdf(make_pdf(4))
    assert len(sizes) == 4
    assert len(PdfReader(io.BytesIO(normalized)).pages) == 4
    assert sizes[0]["width"] == pytest.approx(A4_W, abs=0.5)


def test_normalize_strips_document_level_active_content():
    normalized, _ = pdfops.normalize_pdf(make_pdf(1))
    root = PdfReader(io.BytesIO(normalized)).trailer["/Root"]
    for key in ("/OpenAction", "/AA", "/Names", "/AcroForm", "/JavaScript"):
        assert key not in root, f"{key} survived normalization"


# ---- Signature images ----


def _png_data_url(width: int, height: int) -> str:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGBA", (width, height), (0, 0, 0, 0)).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def test_signature_must_be_a_png_data_url():
    with pytest.raises(InvalidStateError):
        pdfops.normalize_signature_png("data:image/jpeg;base64,AAAA")
    with pytest.raises(InvalidStateError):
        pdfops.normalize_signature_png("no soy una data url")


def test_signature_rejects_invalid_base64():
    with pytest.raises(InvalidStateError):
        pdfops.normalize_signature_png("data:image/png;base64,!!!no-base64!!!")


def test_signature_is_downscaled_and_reencoded():
    """Re-encoding through Pillow is what discards smuggled payloads."""
    from PIL import Image

    out = pdfops.normalize_signature_png(_png_data_url(3000, 400))
    image = Image.open(io.BytesIO(out))
    assert image.format == "PNG"
    assert max(image.size) <= pdfops.SIGNATURE_MAX_DIM


def test_signature_rejects_an_oversized_payload():
    with pytest.raises(InvalidStateError, match="demasiado grande"):
        pdfops.normalize_signature_png(
            "data:image/png;base64," + "A" * (pdfops.MAX_SIGNATURE_B64_BYTES + 4)
        )


# ---- Stamping ----


def test_stamping_preserves_page_count_and_produces_a_valid_pdf():
    normalized, _ = pdfops.normalize_pdf(make_pdf(3))
    signature = pdfops.normalize_signature_png(_png_data_url(200, 80))
    stamped = pdfops.stamp_fields(normalized, {
        1: [
            {"kind": "signature", "x": 0.1, "y": 0.7, "w": 0.3, "h": 0.08,
             "image": signature},
            {"kind": "date", "x": 0.5, "y": 0.7, "w": 0.2, "h": 0.03,
             "value": "2091-01-01", "font_size_pt": 10},
            {"kind": "checkbox", "x": 0.1, "y": 0.8, "w": 0.02, "h": 0.02,
             "value": "true"},
            {"kind": "text", "x": 0.1, "y": 0.85, "w": 0.4, "h": 0.03,
             "value": "Mark", "font_size_pt": 11},
        ],
    })
    assert stamped[:5] == b"%PDF-"
    assert len(PdfReader(io.BytesIO(stamped)).pages) == 3


def test_stamping_no_fields_is_a_passthrough():
    normalized, _ = pdfops.normalize_pdf(make_pdf(2))
    stamped = pdfops.stamp_fields(normalized, {})
    assert len(PdfReader(io.BytesIO(stamped)).pages) == 2


def test_append_concatenates_documents():
    combined = pdfops.append_pdf(make_pdf(2), make_pdf(1))
    assert len(PdfReader(io.BytesIO(combined)).pages) == 3


# ---- Rasterization ----


def test_render_page_returns_png_bytes():
    normalized, _ = pdfops.normalize_pdf(make_pdf(2))
    png = pdfops.render_page_png(normalized, 1, 800)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


def test_render_page_clamps_the_requested_width():
    from PIL import Image

    normalized, _ = pdfops.normalize_pdf(make_pdf(1))
    png = pdfops.render_page_png(normalized, 0, 99_999)
    assert Image.open(io.BytesIO(png)).width <= pdfops.MAX_RASTER_WIDTH


def test_render_page_rejects_a_missing_page():
    normalized, _ = pdfops.normalize_pdf(make_pdf(1))
    with pytest.raises(InvalidStateError):
        pdfops.render_page_png(normalized, 7, 800)
