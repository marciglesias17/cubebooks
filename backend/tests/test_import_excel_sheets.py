"""Excel statements: read all the rows, from the sheet that holds them.

Two independent ways an Excel import silently found nothing:

1. A wrong <dimension>. In read_only mode openpyxl trusts it, and Wise's xlsx
   statement declares ref="A1" while holding 73 rows — so the reader stopped at
   the first cell and the wizard showed "0 valid / 0 errors" with a dead grey
   button. Note the declaration is a bare cell ref, not a range: an "A1:A1"
   fixture does NOT reproduce it, which is why this one writes the XML by hand.
2. Assuming the statement lives on sheet 1, when exports lead with a cover.
"""

import io
import re
import zipfile

import openpyxl

from app.modules.banking.importer import pick_data_sheet
from app.modules.banking.wizard import _read_tabular, _suggest

STATEMENT_ROWS = [
    ["Date", "Amount", "Description"],
    ["05-07-2026", "-12.30", "COMPRA A"],
    ["06-07-2026", "-4.50", "COMPRA B"],
    ["07-07-2026", "120.00", "INGRESO"],
]


def _workbook(sheets: list[tuple[str, list[list]]]) -> bytes:
    workbook = openpyxl.Workbook()
    workbook.remove(workbook.active)
    for title, rows in sheets:
        sheet = workbook.create_sheet(title=title)
        for row in rows:
            sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def test_picks_the_sheet_with_the_most_rows():
    cover = [["Wise Business Statement"]]
    assert pick_data_sheet([cover, STATEMENT_ROWS]) == STATEMENT_ROWS
    # Order must not matter
    assert pick_data_sheet([STATEMENT_ROWS, cover]) == STATEMENT_ROWS


def test_ties_keep_the_first_sheet():
    first = [["a", "b"], ["1", "2"]]
    second = [["c", "d"], ["3", "4"]]
    assert pick_data_sheet([first, second]) == first


def test_blank_rows_do_not_win_a_sheet():
    padded = [["", ""], ["", ""], ["", ""], ["", ""]]
    real = [["Date", "Amount"], ["05-07-2026", "-1.00"]]
    assert pick_data_sheet([padded, real]) == real


def test_no_sheets_is_empty():
    assert pick_data_sheet([]) == []


def test_xlsx_with_a_cover_sheet_reads_the_statement():
    """The regression: before this, a cover sheet meant one row and no data."""
    content = _workbook([
        ("Resumen", [["Extracto de cuenta"]]),
        ("Movimientos", STATEMENT_ROWS),
    ])
    rows, encoding, delimiter = _read_tabular(content, "statement_EUR_2026-07.xlsx")

    assert encoding is None and delimiter is None  # not applicable to Excel
    assert rows == STATEMENT_ROWS
    assert len(rows) - 1 == 3  # three data rows below the header


def test_single_sheet_xlsx_is_unaffected():
    content = _workbook([("Movimientos", STATEMENT_ROWS)])
    rows, _encoding, _delimiter = _read_tabular(content, "extracto.xlsx")
    assert rows == STATEMENT_ROWS


def _with_bare_dimension(content: bytes) -> bytes:
    """Rewrite the sheet's dimension to `ref="A1"` — exactly what Wise emits."""
    source = zipfile.ZipFile(io.BytesIO(content))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as target:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename.startswith("xl/worksheets/sheet"):
                data = re.sub(rb'<dimension ref="[^"]*"\s*/>', b'<dimension ref="A1"/>', data)
            target.writestr(item, data)
    return out.getvalue()


# Wise's Spanish xlsx export, trimmed to the columns that matter.
WISE_HEADERS = [
    "Documento de identidad", "Fecha", "Cantidad", "Divisa", "Descripción",
    "Referencia del pago", "Nombre del beneficiario", "Comisiones totales",
]
WISE_ROWS = [
    WISE_HEADERS,
    ["TRANSFER-0000002", "2026-08-10", "-1000", "EUR", "Se ha enviado dinero", "", "Socio", ""],
    ["CARD-0000003", "2026-08-10", "-50.00", "EUR", "Transacción con tarjeta", "", "", "0.32"],
]


def test_bare_a1_dimension_does_not_truncate_the_file():
    """The regression that made the Wise statement import nothing."""
    content = _with_bare_dimension(_workbook([("All transactions", WISE_ROWS)]))

    # Guard: the fixture really does declare the broken dimension.
    sheet_xml = zipfile.ZipFile(io.BytesIO(content)).read("xl/worksheets/sheet1.xml")
    assert b'<dimension ref="A1"/>' in sheet_xml

    rows, _encoding, _delimiter = _read_tabular(content, "statement_EUR.xlsx")
    assert rows == WISE_ROWS
    assert len(rows) - 1 == 2  # both movements survive


def test_wise_spanish_columns_are_mapped_automatically():
    """No saved profile fits this file, so auto-detection has to carry it —
    external_id included, since it is the strongest dedup key on re-import."""
    mapping = _suggest(WISE_HEADERS, WISE_ROWS[1:]).mapping
    assert mapping["booking_date"] == "Fecha"
    assert mapping["amount"] == "Cantidad"
    assert mapping["description"] == "Descripción"
    assert mapping["currency"] == "Divisa"
    assert mapping["counterparty_name"] == "Nombre del beneficiario"
    assert mapping["structured_ref"] == "Referencia del pago"
    assert mapping["fee"] == "Comisiones totales"
    assert mapping["external_id"] == "Documento de identidad"


def test_genuinely_empty_statement_still_reads_only_its_header():
    """Not every 0-row file is this bug: an export with no movements really has
    nothing under the header, and must stay distinguishable from it."""
    content = _workbook([("Movimientos", [["Date", "Amount", "Description"]])])
    rows, _encoding, _delimiter = _read_tabular(content, "vacio.xlsx")
    assert rows == [["Date", "Amount", "Description"]]
