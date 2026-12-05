"""CSV bank statement importer.

A profile maps CSV columns to the canonical transaction model. Dedup happens
at two levels:
 1. (account_id, external_id) when the bank provides a stable id
    (Wise referenceNumber, Revolut Transaction ID, OFX FITID).
 2. (account_id, dedupe_hash) where the hash covers stable fields plus an
    occurrence index within the same day, so two legitimate identical
    payments on one day do not collide (Firefly III pattern).
Re-importing a file (or overlapping ranges) is a no-op; a whole-file sha256
short-circuits identical re-uploads.
"""

import asyncio
import csv
import hashlib
import io
import logging
import re
import uuid
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import partial

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, InvalidStateError
from app.db.models.banking import (
    BankAccount,
    BankTransaction,
    ImportBatch,
    ImportProfile,
    TxSourceFormat,
    TxStatus,
)

logger = logging.getLogger(__name__)

# Ceiling for the post-import enqueue; the import itself is already committed.
ENQUEUE_TIMEOUT_SECONDS = 5.0

# Canonical fields a profile may map (all optional except booking_date & amount)
MAPPABLE_FIELDS = [
    "booking_date", "value_date", "amount", "currency", "description",
    "counterparty_name", "counterparty_iban", "structured_ref", "external_id",
    "fee", "original_amount", "original_currency", "fx_rate",
]


class ParsedRow(BaseModel):
    booking_date: date
    value_date: date | None = None
    amount: Decimal
    currency: str | None = None
    description: str | None = None
    counterparty_name: str | None = None
    counterparty_iban: str | None = None
    structured_ref: str | None = None
    external_id: str | None = None
    fee: Decimal | None = None
    original_amount: Decimal | None = None
    original_currency: str | None = None
    fx_rate: Decimal | None = None
    raw: dict = {}


class ImportPreview(BaseModel):
    rows_total: int
    rows_valid: int
    errors: list[str]
    sample: list[dict]


def _parse_decimal(value: str, decimal_separator: str) -> Decimal:
    cleaned = value.strip().replace(" ", "").replace(" ", "")
    if decimal_separator == ",":
        cleaned = cleaned.replace(".", "").replace(",", ".")
    else:
        cleaned = cleaned.replace(",", "")
    return Decimal(cleaned)


def reset_sheet(sheet):
    """Rows of a read-only openpyxl worksheet, ignoring its declared dimension.

    In read_only mode openpyxl trusts <dimension>, and exporters get it wrong:
    Wise's xlsx statement declares `ref="A1"` while holding 73 rows, so the
    reader stopped after the first cell and the import silently found nothing.
    reset_dimensions() makes openpyxl derive the real extent from the data.
    Guarded because only read-only worksheets expose it."""
    reset = getattr(sheet, "reset_dimensions", None)
    if reset is not None:
        reset()
    return sheet.iter_rows(values_only=True)


def pick_data_sheet(sheets: list[list[list[str]]]) -> list[list[str]]:
    """The sheet that actually holds the statement.

    Never assume it is the first one: exports routinely lead with a cover or
    metadata sheet, and reading that yields a header with nothing under it —
    which surfaces as a silent "0 movements" rather than an error. Pick the
    sheet with the most non-empty rows, first sheet winning ties."""
    if not sheets:
        return []
    return max(sheets, key=lambda rows: sum(1 for row in rows if any(c.strip() for c in row)))


def _excel_to_csv(content: bytes, delimiter: str) -> str:
    """Convert an .xlsx/.xls workbook to delimited text so the same
    profile-based parser handles Excel exports too. Dates render ISO, numbers
    without float noise. The sheet is chosen by content, not position."""
    if content[:2] == b"PK":  # xlsx (zip container)
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        sheets = [
            [[("" if c is None else str(c)) for c in row] for row in reset_sheet(sheet)]
            for sheet in wb.worksheets
        ]
    else:  # legacy .xls (OLE compound file)
        import xlrd

        wb = xlrd.open_workbook(file_contents=content)
        sheets = [
            [
                [("" if sheet.cell_value(r, c) == "" else str(sheet.cell_value(r, c)))
                 for c in range(sheet.ncols)]
                for r in range(sheet.nrows)
            ]
            for sheet in wb.sheets()
        ]
    rows_iter = iter(pick_data_sheet(sheets))
    out = io.StringIO()
    csv.writer(out, delimiter=delimiter).writerows(rows_iter)
    return out.getvalue()


def _column(mapping: dict, raw: dict, field: str) -> str | None:
    """Value of a mapped field in one CSV row, or None when unmapped/empty."""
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


def parse_csv(profile: ImportProfile, content: bytes) -> tuple[list[ParsedRow], list[str]]:
    """Parse file bytes using the profile mapping. Returns (rows, errors).

    Accepts CSV and Excel (.xlsx/.xls) — Excel is converted to delimited text
    up front so the mapping/dedup logic is shared with plain CSV."""
    if content[:2] == b"PK" or content[:4] == b"\xd0\xcf\x11\xe0":
        text = _excel_to_csv(content, profile.delimiter)
    else:
        text = content.decode(profile.encoding, errors="replace")
    reader = csv.DictReader(
        io.StringIO(text).readlines()[profile.skip_rows :], delimiter=profile.delimiter
    )
    mapping: dict[str, str] = profile.column_mapping
    rows: list[ParsedRow] = []
    errors: list[str] = []

    for index, raw in enumerate(reader, start=1 + profile.skip_rows):
        try:
            # Bound per row (partial), not a closure over the loop variable
            col = partial(_column, mapping, raw)
            booking_raw = col("booking_date")
            amount_raw = col("amount")
            if not booking_raw or not amount_raw:
                errors.append(f"row {index}: missing booking_date/amount")
                continue
            row = ParsedRow(
                booking_date=datetime.strptime(booking_raw, profile.date_format).date(),
                value_date=(
                    datetime.strptime(col("value_date"), profile.date_format).date()
                    if col("value_date") else None
                ),
                amount=_parse_decimal(amount_raw, profile.decimal_separator),
                currency=col("currency"),
                description=col("description"),
                counterparty_name=col("counterparty_name"),
                counterparty_iban=col("counterparty_iban"),
                structured_ref=col("structured_ref"),
                external_id=col("external_id"),
                fee=(
                    _parse_decimal(col("fee"), profile.decimal_separator)
                    if col("fee") else None
                ),
                original_amount=(
                    _parse_decimal(col("original_amount"), profile.decimal_separator)
                    if col("original_amount") else None
                ),
                original_currency=col("original_currency"),
                fx_rate=(
                    _parse_decimal(col("fx_rate"), profile.decimal_separator)
                    if col("fx_rate") else None
                ),
                raw={k: v for k, v in raw.items() if v},
            )
            rows.append(row)
        except (ValueError, InvalidOperation, KeyError) as exc:
            errors.append(f"row {index}: {exc}")
    return rows, errors


def _normalize_desc(text: str | None) -> str:
    return " ".join((text or "").upper().split())


def compute_dedupe_hash(
    account_id: uuid.UUID, row: ParsedRow, occurrence_index: int
) -> str:
    """Stable-field hash + same-day occurrence counter."""
    parts = "|".join([
        str(account_id),
        row.booking_date.isoformat(),
        str(row.amount),
        row.currency or "",
        _normalize_desc(row.description),
        row.structured_ref or "",
        str(occurrence_index),
    ])
    return hashlib.sha256(parts.encode()).hexdigest()


async def import_rows(
    db: AsyncSession,
    account: BankAccount,
    profile: ImportProfile,
    rows: list[ParsedRow],
    filename: str,
    file_content: bytes,
    imported_by: uuid.UUID | None,
) -> ImportBatch:
    """Idempotent import of parsed rows into bank_transactions."""
    file_sha = hashlib.sha256(file_content).hexdigest()
    duplicate_file = (
        await db.execute(
            select(ImportBatch).where(
                ImportBatch.bank_account_id == account.id,
                ImportBatch.file_sha256 == file_sha,
            )
        )
    ).scalars().first()
    if duplicate_file is not None:
        raise ConflictError(
            f"This exact file was already imported on {duplicate_file.created_at:%Y-%m-%d}"
        )

    batch = ImportBatch(
        bank_account_id=account.id, filename=filename, file_sha256=file_sha,
        source_format=TxSourceFormat.csv, import_profile_id=profile.id,
        rows_total=len(rows), imported_by=imported_by,
    )
    db.add(batch)
    await db.flush()

    # Existing dedup keys for this account (hashes survive soft-deletes on purpose)
    existing_hashes = set(
        (await db.execute(
            select(BankTransaction.dedupe_hash).where(
                BankTransaction.bank_account_id == account.id
            )
        )).scalars().all()
    )
    # Keyed by (id, amount): banks reuse ids across related movements (e.g.
    # Wise card authorizations and their reversals share the CARD id), so the
    # id alone must not dedupe a row with a different amount.
    existing_external = {}
    for ext_id, amount in (await db.execute(
        select(BankTransaction.external_id, BankTransaction.amount).where(
            BankTransaction.bank_account_id == account.id,
            BankTransaction.external_id.is_not(None),
        )
    )).all():
        existing_external.setdefault(ext_id, set()).add(str(amount))

    imported = duplicated = 0
    day_counters: dict[tuple, int] = {}
    for row in rows:
        if row.external_id and str(row.amount) in existing_external.get(row.external_id, ()):
            duplicated += 1
            continue
        # Occurrence index counts identical (date, amount, desc) rows within
        # this file, so two legitimate identical payments hash differently,
        # while a re-import of the same file reproduces identical hashes.
        day_key = (row.booking_date, str(row.amount), _normalize_desc(row.description))
        occurrence = day_counters.get(day_key, 0)
        day_counters[day_key] = occurrence + 1
        dedupe_hash = compute_dedupe_hash(account.id, row, occurrence)
        if dedupe_hash in existing_hashes:
            duplicated += 1
            continue

        tx = BankTransaction(
            bank_account_id=account.id,
            booking_date=row.booking_date,
            value_date=row.value_date,
            amount=row.amount,
            currency=row.currency or account.currency,
            original_amount=row.original_amount,
            original_currency=row.original_currency,
            fx_rate=row.fx_rate,
            fee=row.fee,
            counterparty_name=row.counterparty_name,
            counterparty_iban=row.counterparty_iban,
            description=row.description,
            structured_ref=row.structured_ref,
            external_id=(
                f"{row.external_id}#{len(existing_external.get(row.external_id, ()))}"
                if row.external_id and row.external_id in existing_external
                else row.external_id
            ),
            dedupe_hash=dedupe_hash,
            source_format=TxSourceFormat.csv,
            import_batch_id=batch.id,
            raw_payload=row.raw,
            status=TxStatus.unmatched,
        )
        db.add(tx)
        existing_hashes.add(dedupe_hash)
        if row.external_id:
            existing_external.setdefault(row.external_id, set()).add(str(row.amount))
        imported += 1

    batch.rows_imported = imported
    batch.rows_duplicated = duplicated
    return batch


# Statement columns carrying the running balance after each movement
# ("Saldo" on Andorran banks, "Saldo corriente" on Wise, "Balance" in English).
_BALANCE_HEADER_RE = re.compile(r"saldo|balance", re.IGNORECASE)


def _statement_balance(rows: list[ParsedRow], decimal_separator: str):
    """(date, balance) the statement itself declares after its last movement.

    Banks ship a running-balance column and we have always thrown it away, which
    is exactly the ground truth needed to tell a complete import from one that
    silently misses movements or an opening balance. None when absent."""
    if not rows:
        return None
    columns = {key for row in rows for key in row.raw}
    column = next((c for c in sorted(columns) if _BALANCE_HEADER_RE.search(c)), None)
    if column is None:
        return None
    latest = max(row.booking_date for row in rows)
    same_day = [row for row in rows if row.booking_date == latest]
    # Within the last day, take the chronologically final row: statements come
    # newest-first as often as oldest-first, so infer the order from the file.
    descending = rows[0].booking_date >= rows[-1].booking_date
    candidate = same_day[0] if descending else same_day[-1]
    raw_value = (candidate.raw.get(column) or "").strip()
    if not raw_value:
        return None
    try:
        return latest, _parse_decimal(raw_value, decimal_separator)
    except (InvalidOperation, ValueError):
        return None


async def check_statement_balance(
    db: AsyncSession, account: BankAccount, rows: list[ParsedRow],
    decimal_separator: str = ".",
) -> dict | None:
    """Compare what we hold against the balance the statement declares.

    Call after the import commits. Returns None when the statement has no
    balance column; otherwise the two figures and their difference, so a partial
    history or a missing opening balance is visible on the spot instead of six
    weeks later when a total looks wrong."""
    declared = _statement_balance(rows, decimal_separator)
    if declared is None:
        return None
    as_of, statement_balance = declared
    total = (await db.execute(
        select(func.coalesce(func.sum(BankTransaction.amount), 0)).where(
            BankTransaction.bank_account_id == account.id,
            BankTransaction.deleted_at.is_(None),
            BankTransaction.booking_date <= as_of,
        )
    )).scalar()
    computed = (Decimal(str(account.opening_balance or 0)) + Decimal(str(total or 0)))
    difference = (statement_balance - computed).quantize(Decimal("0.01"))
    return {
        "as_of": as_of.isoformat(),
        "statement_balance": str(statement_balance.quantize(Decimal("0.01"))),
        "computed_balance": str(computed.quantize(Decimal("0.01"))),
        "difference": str(difference),
        "matches": difference == 0,
    }


async def enqueue_post_import(account_id: uuid.UUID) -> str | None:
    """Queue the post-import automation for the active organization.

    Best-effort by design: the rows are already committed by the time this runs,
    so a queue outage must not turn a successful import into a 500. The manual
    buttons remain the fallback, hence the warning rather than a raise. Bounded
    because arq's create_pool retries for ~a minute when Redis is unreachable,
    which would otherwise stall an already-successful import request."""
    from app.core.queue import get_arq
    from app.db.tenancy import require_current_org

    async def _enqueue() -> str | None:
        queue = await get_arq()
        job = await queue.enqueue_job(
            "process_import", str(require_current_org()), str(account_id)
        )
        return job.job_id if job else None

    try:
        return await asyncio.wait_for(_enqueue(), timeout=ENQUEUE_TIMEOUT_SECONDS)
    except Exception:  # noqa: BLE001 — never fail an import over the queue
        logger.warning("Could not enqueue post-import processing", exc_info=True)
        return None


# ---- Built-in profile seeds (editable from the panel) ----

BUILTIN_PROFILES: list[dict] = [
    {
        "name": "MoraBanc (export Excel→CSV)",
        "bank_label": "MoraBanc",
        "column_mapping": {
            "booking_date": "Fecha operación",
            "value_date": "Fecha valor",
            "description": "Concepto",
            "counterparty_name": "Detalle",
            "amount": "Importe",
            "currency": "Divisa",
        },
        "date_format": "%d/%m/%Y",
        "decimal_separator": ".",
        "delimiter": ",",
        "encoding": "utf-8",
        "skip_rows": 0,
    },
    {
        "name": "Wise (CSV export)",
        "bank_label": "Wise",
        "column_mapping": {
            "booking_date": "Date",
            "amount": "Amount",
            "currency": "Currency",
            "description": "Description",
            "counterparty_name": ["Payee Name", "Payer Name", "Merchant"],
            "structured_ref": "Payment Reference",
            "external_id": "TransferWise ID",
            "fee": "Total fees",
            "original_amount": "Source amount (after fees)",
            "original_currency": "Source currency",
            "fx_rate": "Exchange rate",
        },
        "date_format": "%d-%m-%Y",
        "decimal_separator": ".",
        "delimiter": ",",
        "encoding": "utf-8",
    },
    {
        "name": "Revolut Business (CSV)",
        "bank_label": "Revolut",
        "column_mapping": {
            "booking_date": "Date completed (UTC)",
            "amount": "Amount",
            "currency": "Payment currency",
            "description": "Description",
            "counterparty_name": "Payer",
            "external_id": "ID",
            "fee": "Total fees",
            "original_amount": "Orig amount",
            "original_currency": "Orig currency",
        },
        "date_format": "%Y-%m-%d",
        "decimal_separator": ".",
        "delimiter": ",",
        "encoding": "utf-8",
    },
    {
        "name": "N26 (CSV)",
        "bank_label": "N26",
        "column_mapping": {
            "booking_date": "Booking Date",
            "value_date": "Value Date",
            "amount": "Amount (EUR)",
            "description": "Payment Reference",
            "counterparty_name": "Partner Name",
            "counterparty_iban": "Partner Iban",
            "original_amount": "Original Amount",
            "original_currency": "Original Currency",
            "fx_rate": "Exchange Rate",
        },
        "date_format": "%Y-%m-%d",
        "decimal_separator": ".",
        "delimiter": ",",
        "encoding": "utf-8",
    },
    {
        "name": "Genérico (Fecha; Concepto; Importe)",
        "bank_label": None,
        "column_mapping": {
            "booking_date": "Fecha",
            "amount": "Importe",
            "description": "Concepto",
        },
        "date_format": "%d/%m/%Y",
        "decimal_separator": ",",
        "delimiter": ";",
        "encoding": "utf-8",
    },
]


def validate_mapping(mapping: dict) -> None:
    unknown = set(mapping) - set(MAPPABLE_FIELDS)
    if unknown:
        raise InvalidStateError(f"Unknown mapped fields: {sorted(unknown)}")
    for required in ("booking_date", "amount"):
        if required not in mapping:
            raise InvalidStateError(f"Mapping must include '{required}'")
