"""Import wizard: file-first flow for bank statement imports.

The classic flow (banking/router.py) needs a pre-existing ImportProfile. The
wizard inverts it: upload a file, get auto-detected structure (encoding,
delimiter, header row — Holded/MoraBanc exports carry title rows above the
header) plus mapping suggestions, iterate with a dry-run validate, then commit.
Commit optionally persists the working configuration as a reusable
ImportProfile. Excel files (.xlsx via openpyxl, .xls via xlrd) are read into
string rows so the same pipeline applies. Debit/credit two-column statements
are supported by synthesizing the signed amount (credit - debit) here before
handing rows to the shared importer, which keeps both dedup levels and the
whole-file sha256 short-circuit intact.
"""

import csv
import io
import json
import logging
import re
import unicodedata
import uuid
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import partial
from types import SimpleNamespace

import openpyxl
import xlrd
from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit
from app.core.deps import require_role
from app.core.errors import InvalidStateError, NotFoundError
from app.db.models.banking import BankAccount, ImportProfile
from app.db.models.users import User, UserRole
from app.db.session import get_db
from app.modules.banking import importer

router = APIRouter(prefix="/banking/import", tags=["banking"])

accountant = require_role(UserRole.accountant)

logger = logging.getLogger(__name__)

# Formats tried (in order) when guessing how a candidate date column is written
_DATE_FORMATS = ["%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"]

_DATE_RE = re.compile(r"^\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}([ T].*)?$")
_NUMBER_RE = re.compile(r"^[+-]?[0-9][0-9.,\s ]*$")

# Counterparty headers. Some banks spread the counterparty over several
# mutually exclusive columns (Wise: payee on outgoing transfers, payer on
# incoming ones, merchant on card payments), so every column matching these is
# also a per-row fallback for the mapped one — see _counterparty_fallbacks.
_COUNTERPARTY_HINTS = ("beneficiario", "payee", "payer", "pagador", "merchant",
                       "comercio", "contraparte", "titular", "operacio")
# The card holder is the account owner, never the counterparty ("Nombre
# completo del titular de la tarjeta" would otherwise match "titular").
_NOT_COUNTERPARTY = ("tarjeta", "card", "cuenta", "account", "iban")

# Header-name hints, checked as substrings of the accent-stripped lowercase
# header. Order matters: earlier fields claim their column first.
# Hints are accent-stripped substrings; Catalan terms cover Andorran banks
# (Andbank/MoraBanc export "Data operació / Concepte / Import").
_NAME_HINTS: list[tuple[str, tuple[str, ...]]] = [
    ("booking_date", ("fecha", "date", "booking", "data")),
    ("amount", ("importe", "amount", "cantidad", "import")),
    ("description", ("concepto", "description", "descripcion", "detalle", "concepte")),
    # Before counterparty_name: "Número de cuenta del beneficiario" also carries
    # the "beneficiario" hint and must not be taken for the name column.
    ("counterparty_iban", ("payee account", "cuenta del beneficiario",
                           "partner iban", "counterparty iban")),
    ("counterparty_name", _COUNTERPARTY_HINTS),
    ("structured_ref", ("referencia", "reference")),
    ("currency", ("divisa", "currency", "moneda")),
    ("fee", ("comision", "fee", "comissio")),
    # Last on purpose: these are specific enough not to steal another field's
    # column, and mapping them matters — external_id is the strongest dedup key
    # on re-import. Wise's Spanish xlsx calls it "Documento de identidad".
    ("external_id", ("transferwise id", "documento de identidad",
                     "transaction id", "id de transaccion")),
]

# A free-text detail column next to a separate concept column carries the
# counterparty (MoraBanc: "Concepto" = operation type, "Detalle" = who). Matched
# as whole tokens, and never when the header names a type/category instead:
# Wise's "Tipo de detalles de transacción" / "Transaction Details Type" only
# holds CARD/TRANSFER/DEPOSIT.
_DETAIL_TOKENS = {"detalle", "detalles", "detall", "detalls", "detail", "details"}
_DETAIL_TYPE_TOKENS = {"tipo", "tipus", "type"}
# An amount with its currency attached ("12,50 USD", "€ 3.20"): what a column
# like "Detalle del importe original" holds.
_AMOUNT_WITH_CURRENCY_RE = re.compile(
    r"^[+-]?\s*(?:[A-Za-z]{3}|[€$£])?\s*[+-]?[0-9][0-9.,\s\u00a0]*(?:[A-Za-z]{3}|[€$£])?$"
)

_DEBIT_TOKENS = {"debe", "cargo"}
_CREDIT_TOKENS = {"haber", "abono"}


# ---- File reading (CSV / xlsx / xls → rows of strings) ----


def _cell_to_str(value) -> str:
    """Spreadsheet cell → string: dates as ISO, numbers without float noise."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        if (value.hour, value.minute, value.second, value.microsecond) == (0, 0, 0, 0):
            return value.date().isoformat()
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float):
        # repr gives the shortest string that round-trips (no 0.30000000000004)
        return str(int(value)) if value.is_integer() else repr(value)
    return str(value).strip()


def _read_xlsx(content: bytes) -> list[list[str]]:
    workbook = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        return importer.pick_data_sheet([
            [[_cell_to_str(cell) for cell in row] for row in importer.reset_sheet(sheet)]
            for sheet in workbook.worksheets
        ])
    finally:
        workbook.close()


def _read_xls(content: bytes) -> list[list[str]]:
    book = xlrd.open_workbook(file_contents=content)

    def native(cell):
        if cell.ctype == xlrd.XL_CELL_DATE:
            return xlrd.xldate_as_datetime(cell.value, book.datemode)
        if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK, xlrd.XL_CELL_ERROR):
            return None
        if cell.ctype == xlrd.XL_CELL_BOOLEAN:
            return bool(cell.value)
        return cell.value

    return importer.pick_data_sheet([
        [
            [_cell_to_str(native(sheet.cell(r, c))) for c in range(sheet.ncols)]
            for r in range(sheet.nrows)
        ]
        for sheet in book.sheets()
    ])


def describe_workbook(content: bytes, filename: str | None) -> list[dict]:
    """What each sheet of an Excel file actually contains.

    Shown to the user when a file yields no rows: "0 movimientos" alone gives
    them nothing to act on, whereas the sheet names and their row counts say
    immediately whether the export is empty or we are reading the wrong thing.
    Returns [] for CSV and for anything that fails to open."""
    kind = _file_kind(filename, content)
    if kind not in ("xlsx", "xls"):
        return []
    try:
        if kind == "xlsx":
            workbook = openpyxl.load_workbook(
                io.BytesIO(content), read_only=True, data_only=True
            )
            try:
                sheets = [
                    (sheet.title,
                     [[_cell_to_str(c) for c in row] for row in importer.reset_sheet(sheet)])
                    for sheet in workbook.worksheets
                ]
            finally:
                workbook.close()
        else:
            book = xlrd.open_workbook(file_contents=content)
            sheets = [
                (sheet.name,
                 [[_cell_to_str(sheet.cell_value(r, c)) for c in range(sheet.ncols)]
                  for r in range(sheet.nrows)])
                for sheet in book.sheets()
            ]
    except Exception:  # noqa: BLE001 — diagnostics must never break the preview
        logger.warning("Could not describe workbook", exc_info=True)
        return []

    described = []
    for name, rows in sheets:
        filled = [row for row in rows if any(cell.strip() for cell in row)]
        described.append({
            "name": name,
            "rows": len(filled),
            "columns": max((len(row) for row in filled), default=0),
            # First non-empty row, truncated: enough to recognise a header.
            "first_row": [cell[:40] for cell in filled[0][:8]] if filled else [],
        })
    return described


def _decode_csv(content: bytes, encoding: str | None) -> tuple[str, str]:
    """Decode CSV bytes, auto-trying utf-8-sig / utf-8 / latin-1."""
    if encoding:
        return content.decode(encoding, errors="replace"), encoding
    if content.startswith(b"\xef\xbb\xbf"):
        return content.decode("utf-8-sig"), "utf-8-sig"
    try:
        return content.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return content.decode("latin-1"), "latin-1"


def _detect_delimiter(text: str) -> str:
    lines = [line for line in text.splitlines() if line.strip()][:20]
    sample = "\n".join(lines)
    try:
        return csv.Sniffer().sniff(sample, delimiters=";,\t").delimiter
    except csv.Error:
        # Fallback: the candidate that appears most often wins; ties keep order
        return max((";", ",", "\t"), key=lambda d: sample.count(d))


def _file_kind(filename: str | None, content: bytes) -> str:
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")):
        return "xlsx"
    if name.endswith(".xls"):
        return "xls"
    if name.endswith(".csv"):
        return "csv"
    if content[:4] == b"PK\x03\x04":
        return "xlsx"
    if content[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return "xls"
    return "csv"


def _read_tabular(
    content: bytes, filename: str | None,
    encoding: str | None = None, delimiter: str | None = None,
) -> tuple[list[list[str]], str | None, str | None]:
    """Return (rows-of-strings without fully blank lines, encoding, delimiter).

    Encoding/delimiter are None for Excel files (they do not apply there).
    """
    kind = _file_kind(filename, content)
    if kind == "xlsx":
        rows = _read_xlsx(content)
        used_encoding = used_delimiter = None
    elif kind == "xls":
        rows = _read_xls(content)
        used_encoding = used_delimiter = None
    else:
        text, used_encoding = _decode_csv(content, encoding)
        used_delimiter = delimiter or _detect_delimiter(text)
        rows = list(csv.reader(io.StringIO(text), delimiter=used_delimiter))
    return [row for row in rows if any(cell.strip() for cell in row)], used_encoding, used_delimiter


# ---- Structure detection & suggestions ----


def _is_dateish(value: str) -> bool:
    return bool(_DATE_RE.match(value.strip()))


def _is_numberish(value: str) -> bool:
    value = value.strip()
    return bool(value) and bool(_NUMBER_RE.fullmatch(value))


def _is_valueish(value: str) -> bool:
    """A number, an amount with its currency or a date: never a name."""
    value = value.strip()
    return (
        _is_numberish(value)
        or _is_dateish(value)
        or bool(_AMOUNT_WITH_CURRENCY_RE.fullmatch(value))
    )


def _detect_header_row(rows: list[list[str]]) -> int:
    """First row with >=2 non-numeric text cells whose next row parses
    differently (contains number/date-like cells). Bank exports often carry
    title/metadata rows above the real header."""
    for index, row in enumerate(rows):
        texty = [
            cell for cell in row
            if cell.strip() and not _is_numberish(cell) and not _is_dateish(cell)
        ]
        if len(texty) < 2:
            continue
        if index + 1 >= len(rows):
            return index
        below = rows[index + 1]
        if any(cell.strip() and (_is_numberish(cell) or _is_dateish(cell)) for cell in below):
            return index
    return 0


def _strip_accents(text: str) -> str:
    return "".join(
        char for char in unicodedata.normalize("NFKD", text) if not unicodedata.combining(char)
    )


def _column_values(data: list[list[str]], index: int, limit: int = 50) -> list[str]:
    values = []
    for row in data:
        if index < len(row) and row[index].strip():
            values.append(row[index].strip())
        if len(values) >= limit:
            break
    return values


def _detect_date_format(values: list[str]) -> str | None:
    best, best_hits = None, 0
    for fmt in _DATE_FORMATS:
        hits = 0
        for value in values:
            try:
                datetime.strptime(value, fmt)
                hits += 1
            except ValueError:
                pass
        if values and hits == len(values):
            return fmt
        if hits > best_hits:
            best, best_hits = fmt, hits
    return best


def _detect_decimal_separator(values: list[str]) -> str:
    # Thousands-grouped patterns are unambiguous: 1.234,56 vs 1,234.56
    for value in values:
        cleaned = value.strip().replace(" ", "").replace(" ", "").lstrip("+-")
        if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", cleaned):
            return ","
        if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", cleaned):
            return "."
    for value in values:
        value = value.strip()
        if "," in value and "." in value:
            return "," if value.rfind(",") > value.rfind(".") else "."
        if "," in value:
            return ","
        if "." in value:
            return "."
    return "."


class PreviewSuggestions(BaseModel):
    mapping: dict[str, str]
    date_format: str
    decimal_separator: str
    debit_credit_mode: bool
    debit_column: str | None = None
    credit_column: str | None = None


def _suggest(headers: list[str], data: list[list[str]]) -> PreviewSuggestions:
    normalized = [_strip_accents(header).lower().strip() for header in headers]
    tokens = [set(re.split(r"[^a-z0-9]+", norm)) - {""} for norm in normalized]
    used: set[int] = set()
    mapping: dict[str, str] = {}
    mapping_index: dict[str, int] = {}

    def claim(field: str, hints: tuple[str, ...], token_only: bool = False) -> None:
        for index, norm in enumerate(normalized):
            if index in used or not headers[index]:
                continue
            matched = (
                any(hint in tokens[index] for hint in hints)
                if token_only else any(hint in norm for hint in hints)
            )
            if matched:
                used.add(index)
                mapping[field] = headers[index]
                mapping_index[field] = index
                return

    for field, hints in _NAME_HINTS:
        claim(field, hints)
    # 'id' only as a whole token: "Transaction ID" yes, "Divisa" no
    claim("external_id", ("id",), token_only=True)

    # Leftover detail column → counterparty, only when another column already
    # took the description (a lone "Detalle" is the description itself) and no
    # real counterparty column exists. The header alone is not enough: a detail
    # column holding only amounts or dates ("Detalle del importe original")
    # names nobody and stays unmapped.
    if "description" in mapping and "counterparty_name" not in mapping:
        for index, header_tokens in enumerate(tokens):
            if index in used or not headers[index]:
                continue
            if header_tokens & _DETAIL_TOKENS and not header_tokens & _DETAIL_TYPE_TOKENS:
                values = _column_values(data, index)
                if values and all(_is_valueish(value) for value in values):
                    continue
                used.add(index)
                mapping["counterparty_name"] = headers[index]
                mapping_index["counterparty_name"] = index
                break

    debit_index = credit_index = None
    for index, header_tokens in enumerate(tokens):
        if index in used:
            continue
        if debit_index is None and header_tokens & _DEBIT_TOKENS:
            debit_index = index
            continue
        if credit_index is None and header_tokens & _CREDIT_TOKENS:
            credit_index = index
    debit_credit_mode = (
        debit_index is not None and credit_index is not None and "amount" not in mapping
    )

    # Content-based fallbacks: a column of dates → booking_date; a numeric
    # column with mixed signs → amount.
    if "booking_date" not in mapping:
        for index, header in enumerate(headers):
            if index in used or not header or index in (debit_index, credit_index):
                continue
            values = _column_values(data, index)
            if values and all(_is_dateish(value) for value in values):
                used.add(index)
                mapping["booking_date"] = header
                mapping_index["booking_date"] = index
                break
    if "amount" not in mapping and not debit_credit_mode:
        for index, header in enumerate(headers):
            if index in used or not header or index in (debit_index, credit_index):
                continue
            values = _column_values(data, index)
            if not values or not all(_is_numberish(value) for value in values):
                continue
            signs = {value.lstrip().startswith("-") for value in values}
            if signs == {True, False}:
                used.add(index)
                mapping["amount"] = header
                mapping_index["amount"] = index
                break

    date_format = "%d/%m/%Y"
    if "booking_date" in mapping_index:
        detected = _detect_date_format(_column_values(data, mapping_index["booking_date"]))
        date_format = detected or date_format

    amount_values: list[str] = []
    if "amount" in mapping_index:
        amount_values = _column_values(data, mapping_index["amount"])
    else:
        for index in (debit_index, credit_index):
            if index is not None:
                amount_values += _column_values(data, index)

    return PreviewSuggestions(
        mapping=mapping,
        date_format=date_format,
        decimal_separator=_detect_decimal_separator(amount_values),
        debit_credit_mode=debit_credit_mode,
        debit_column=headers[debit_index] if debit_index is not None else None,
        credit_column=headers[credit_index] if credit_index is not None else None,
    )


# ---- Row parsing (mirrors importer.parse_csv conventions, plus debit/credit) ----


def _col(raw: dict[str, str], mapping: dict, field: str) -> str | None:
    source = mapping.get(field)
    if not source:
        return None
    # A list means fallback order: first column with content wins
    candidates = source if isinstance(source, list) else [source]
    for candidate in candidates:
        value = raw.get(candidate)
        if value and value.strip():
            return value.strip()
    return None


def _is_counterparty_header(header: str) -> bool:
    norm = _strip_accents(header).lower()
    return (
        any(hint in norm for hint in _COUNTERPARTY_HINTS)
        and not any(word in norm for word in _NOT_COUNTERPARTY)
    )


def _counterparty_fallbacks(headers: list[str], mapping: dict) -> list[str]:
    """Other counterparty-like columns, tried when the mapped one is empty.

    Only applies when a counterparty column is mapped at all, and never reuses a
    column already assigned to another field.
    """
    if not mapping.get("counterparty_name"):
        return []
    taken: set[str] = set()
    for source in mapping.values():
        taken.update(source if isinstance(source, list) else [source])
    return [
        header for header in headers
        if header and header not in taken and _is_counterparty_header(header)
    ]


def _dec(raw: dict[str, str], mapping: dict, decimal_separator: str, field: str) -> Decimal | None:
    value = _col(raw, mapping, field)
    return importer._parse_decimal(value, decimal_separator) if value else None


def _parse_rows(
    headers: list[str],
    data: list[list[str]],
    mapping: dict,
    date_format: str,
    decimal_separator: str,
    debit_column: str | None,
    credit_column: str | None,
    first_row_number: int,
) -> tuple[list[importer.ParsedRow], list[tuple[int, str]]]:
    rows: list[importer.ParsedRow] = []
    errors: list[tuple[int, str]] = []
    counterparty_fallbacks = _counterparty_fallbacks(headers, mapping)
    for offset, values in enumerate(data):
        row_number = first_row_number + offset
        raw: dict[str, str] = {}
        for index, header in enumerate(headers):
            if header:
                raw.setdefault(header, values[index] if index < len(values) else "")
        try:
            col = partial(_col, raw, mapping)
            dec = partial(_dec, raw, mapping, decimal_separator)

            booking_raw = col("booking_date")
            if not booking_raw:
                errors.append((row_number, "missing booking_date"))
                continue
            if debit_column or credit_column:
                debit_raw = (raw.get(debit_column) or "").strip() if debit_column else ""
                credit_raw = (raw.get(credit_column) or "").strip() if credit_column else ""
                if not debit_raw and not credit_raw:
                    errors.append((row_number, "missing debit/credit amount"))
                    continue
                debit = (
                    importer._parse_decimal(debit_raw, decimal_separator)
                    if debit_raw else Decimal("0")
                )
                credit = (
                    importer._parse_decimal(credit_raw, decimal_separator)
                    if credit_raw else Decimal("0")
                )
                amount = credit - debit
            else:
                amount_raw = col("amount")
                if not amount_raw:
                    errors.append((row_number, "missing amount"))
                    continue
                amount = importer._parse_decimal(amount_raw, decimal_separator)

            rows.append(importer.ParsedRow(
                booking_date=datetime.strptime(booking_raw, date_format).date(),
                value_date=(
                    datetime.strptime(col("value_date"), date_format).date()
                    if col("value_date") else None
                ),
                amount=amount,
                currency=col("currency"),
                description=col("description"),
                counterparty_name=col("counterparty_name") or next(
                    (raw[header].strip() for header in counterparty_fallbacks
                     if raw.get(header, "").strip()),
                    None,
                ),
                counterparty_iban=col("counterparty_iban"),
                structured_ref=col("structured_ref"),
                external_id=col("external_id"),
                fee=dec("fee"),
                original_amount=dec("original_amount"),
                original_currency=col("original_currency"),
                fx_rate=dec("fx_rate"),
                raw={key: value for key, value in raw.items() if value},
            ))
        except (ValueError, InvalidOperation, KeyError) as exc:
            errors.append((row_number, str(exc)))
    return rows, errors


def _load_mapping(mapping_json: str, debit_column: str | None, credit_column: str | None) -> dict:
    try:
        mapping = json.loads(mapping_json)
    except json.JSONDecodeError as exc:
        raise InvalidStateError(f"mapping must be valid JSON: {exc}") from exc
    if not isinstance(mapping, dict):
        raise InvalidStateError("mapping must be a JSON object")
    unknown = set(mapping) - set(importer.MAPPABLE_FIELDS)
    if unknown:
        raise InvalidStateError(f"Unknown mapped fields: {sorted(unknown)}")
    if "booking_date" not in mapping:
        raise InvalidStateError("Mapping must include 'booking_date'")
    if bool(debit_column) != bool(credit_column):
        raise InvalidStateError("debit_column and credit_column must be provided together")
    if debit_column:
        if "amount" in mapping:
            raise InvalidStateError("Map either 'amount' or debit/credit columns, not both")
    elif "amount" not in mapping:
        raise InvalidStateError("Mapping must include 'amount' (or set debit/credit columns)")
    return mapping


def _prepare(
    content: bytes, filename: str | None,
    delimiter: str | None, encoding: str | None, skip_rows: int, header_row: int,
) -> tuple[list[str], list[list[str]], str | None, str | None]:
    rows, used_encoding, used_delimiter = _read_tabular(
        content, filename, encoding=encoding, delimiter=delimiter
    )
    if skip_rows:
        rows = rows[skip_rows:]
    if not rows:
        raise InvalidStateError("File contains no rows")
    if header_row < 0 or header_row >= len(rows):
        raise InvalidStateError("header_row is out of range")
    headers = [header.strip() for header in rows[header_row]]
    return headers, rows[header_row + 1:], used_encoding, used_delimiter


# ---- Endpoints ----


class PreviewOut(BaseModel):
    encoding: str | None
    delimiter: str | None
    header_row: int
    headers: list[str]
    rows: list[list[str]]
    total_rows: int
    suggestions: PreviewSuggestions
    # Per-sheet contents for Excel uploads; [] for CSV. Only meaningful to show
    # when the file yielded no rows, but always returned so the UI can decide.
    sheets: list[dict] = []


@router.post("/preview", response_model=PreviewOut)
async def preview_file(
    file: UploadFile,
    delimiter: str | None = Form(None),
    encoding: str | None = Form(None),
    skip_rows: int = Form(0),
    header_row: int | None = Form(None),
    _: User = Depends(accountant),
):
    """Detect structure + suggest a mapping. Overrides re-run detection with
    the user's choices; nothing is written."""
    content = await file.read()
    if len(content) > 20 * 1024 * 1024:
        raise HTTPException(413, "Statement file exceeds 20 MB")
    rows, used_encoding, used_delimiter = _read_tabular(
        content, file.filename, encoding=encoding, delimiter=delimiter
    )
    if skip_rows:
        rows = rows[skip_rows:]
    if not rows:
        raise InvalidStateError("File contains no rows")
    detected_header = header_row if header_row is not None else _detect_header_row(rows)
    if detected_header < 0 or detected_header >= len(rows):
        raise InvalidStateError("header_row is out of range")
    headers = [header.strip() for header in rows[detected_header]]
    data = rows[detected_header + 1:]
    return PreviewOut(
        encoding=used_encoding,
        delimiter=used_delimiter,
        header_row=detected_header,
        headers=headers,
        rows=data[:20],
        total_rows=len(data),
        suggestions=_suggest(headers, data),
        # Only when there is nothing to show: the point is to explain an empty
        # result, not to clutter a preview that already worked.
        sheets=describe_workbook(content, file.filename) if not data else [],
    )


class RowError(BaseModel):
    row_number: int
    error: str


class ValidateOut(BaseModel):
    valid_rows: int
    error_rows: list[RowError]
    sample: list[dict]


@router.post("/validate", response_model=ValidateOut)
async def validate_file(
    file: UploadFile,
    mapping: str = Form(...),
    date_format: str = Form("%Y-%m-%d"),
    decimal_separator: str = Form("."),
    delimiter: str | None = Form(None),
    encoding: str | None = Form(None),
    skip_rows: int = Form(0),
    header_row: int = Form(0),
    debit_column: str | None = Form(None),
    credit_column: str | None = Form(None),
    _: User = Depends(accountant),
):
    """Dry-run parse of every row with the chosen configuration. No DB writes."""
    mapping_dict = _load_mapping(mapping, debit_column, credit_column)
    content = await file.read()
    if len(content) > 20 * 1024 * 1024:
        raise HTTPException(413, "Statement file exceeds 20 MB")
    headers, data, _enc, _delim = _prepare(
        content, file.filename, delimiter, encoding, skip_rows, header_row
    )
    rows, errors = _parse_rows(
        headers, data, mapping_dict, date_format, decimal_separator,
        debit_column, credit_column, first_row_number=skip_rows + header_row + 2,
    )
    return ValidateOut(
        valid_rows=len(rows),
        error_rows=[RowError(row_number=number, error=error) for number, error in errors[:50]],
        sample=[
            {
                "booking_date": row.booking_date.isoformat(),
                "amount": str(row.amount),
                "description": row.description,
                "counterparty_name": row.counterparty_name,
                "currency": row.currency,
            }
            for row in rows[:10]
        ],
    )


class CommitOut(BaseModel):
    id: uuid.UUID
    filename: str
    rows_total: int
    rows_imported: int
    rows_duplicated: int
    profile_id: uuid.UUID | None = None
    # Our figure vs the one the statement declares; None when it has no balance
    # column. A mismatch means missing movements or an unset opening balance.
    balance_check: dict | None = None


@router.post("/commit", response_model=CommitOut)
async def commit_import(
    file: UploadFile,
    account_id: uuid.UUID = Form(...),
    mapping: str = Form(...),
    date_format: str = Form("%Y-%m-%d"),
    decimal_separator: str = Form("."),
    delimiter: str | None = Form(None),
    encoding: str | None = Form(None),
    skip_rows: int = Form(0),
    header_row: int = Form(0),
    debit_column: str | None = Form(None),
    credit_column: str | None = Form(None),
    save_profile_name: str | None = Form(None),
    user: User = Depends(accountant),
    db: AsyncSession = Depends(get_db),
):
    """Import with the wizard configuration through the shared importer
    (whole-file sha256 + both row-level dedup layers apply, Excel included:
    the hash covers the uploaded bytes)."""
    mapping_dict = _load_mapping(mapping, debit_column, credit_column)
    account = await db.get(BankAccount, account_id)
    if account is None:
        raise NotFoundError("Account not found")
    content = await file.read()
    if len(content) > 20 * 1024 * 1024:
        raise HTTPException(413, "Statement file exceeds 20 MB")
    headers, data, used_encoding, used_delimiter = _prepare(
        content, file.filename, delimiter, encoding, skip_rows, header_row
    )
    rows, _errors = _parse_rows(
        headers, data, mapping_dict, date_format, decimal_separator,
        debit_column, credit_column, first_row_number=skip_rows + header_row + 2,
    )

    profile_id: uuid.UUID | None = None
    if save_profile_name:
        if debit_column:
            # The stored profile format has a single signed amount column; the
            # importer cannot replay the debit/credit synthesis done here.
            raise InvalidStateError("Debit/credit configurations cannot be saved as a profile")
        # skip_rows absorbs the header offset so the classic importer starts
        # reading exactly at the header line.
        # The saved mapping spells the counterparty fallbacks out as a list, so
        # the classic importer reads the same columns this run did.
        fallbacks = _counterparty_fallbacks(headers, mapping_dict)
        saved_mapping = dict(mapping_dict)
        if fallbacks:
            chosen = mapping_dict["counterparty_name"]
            saved_mapping["counterparty_name"] = [
                *(chosen if isinstance(chosen, list) else [chosen]), *fallbacks
            ]
        profile = ImportProfile(
            name=save_profile_name,
            bank_label=None,
            column_mapping=saved_mapping,
            date_format=date_format,
            decimal_separator=decimal_separator,
            delimiter=used_delimiter or ",",
            encoding=used_encoding or "utf-8",
            skip_rows=skip_rows + header_row,
        )
        db.add(profile)
        await db.flush()
        profile_id = profile.id
        profile_ref = profile
    else:
        # import_rows only reads profile.id; a transient config needs no row
        profile_ref = SimpleNamespace(id=None)

    batch = await importer.import_rows(
        db, account, profile_ref, rows, file.filename or "import", content, user.id
    )
    await audit(db, user_id=user.id, entity="import_batch", entity_id=batch.id, action="import",
                after={"imported": batch.rows_imported, "duplicated": batch.rows_duplicated,
                       "profile_id": str(profile_id) if profile_id else None})
    await db.commit()
    balance_check = await importer.check_statement_balance(
        db, account, rows, decimal_separator
    )
    # Personal orgs get transfers paired and movements categorized in the
    # background; the job no-ops for business orgs. Never raises (see helper).
    await importer.enqueue_post_import(account.id)
    return CommitOut(
        id=batch.id,
        filename=batch.filename,
        rows_total=batch.rows_total,
        rows_imported=batch.rows_imported,
        rows_duplicated=batch.rows_duplicated,
        profile_id=profile_id,
        balance_check=balance_check,
    )
