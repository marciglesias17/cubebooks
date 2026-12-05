"""Sales/purchases exports (XLSX / CSV / PDF) mirroring the Holded layout the
data was migrated from: company name, report title and date range on top,
then one row per document and a final totals row.

The query parameters are the same as the invoice/expense list endpoints and
the filtering logic is re-implemented here 1:1 (see _sales_rows/_purchase_rows)
so an export always matches what the user sees in the filtered list.

Column choices (Holded reference):
- Sales "Fecha operación": we have no separate operation date, so it repeats
  the issue date (Holded fills both with the same value for services).
- Sales "Cuenta": left blank — the income account is only decided at journal
  posting time (per-line/category mapping) and is not trivially available on
  the Invoice row itself.
- Sales "Cobrado": full total when status == paid (covers migrated invoices
  that carry no reconciliation links), otherwise the summed reconciliation
  amount_applied — one grouped query over the exported set.
- Sales "Descripción": first invoice line description.
- Purchases "Cuenta": expense category name.
- Purchases "Estado": Pendiente / Pagado / Disputado.
- Purchases "Descripción": free-form expense notes.

PDF rendering reuses the invoicing WeasyPrint pattern: lazy import + a clear
422 InvalidStateError when the system libraries (pango/cairo) are missing.
"""

import csv
import io
import unicodedata
import uuid
from datetime import date
from decimal import Decimal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Response
from jinja2 import BaseLoader, Environment
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.deps import get_current_user
from app.core.errors import InvalidStateError
from app.core.periods import effective_date, period_conditions
from app.core.settings_service import CompanySettings, get_setting
from app.core.spreadsheet import neutralize_cell as _safe_cell
from app.db.models.catalog import Category
from app.db.models.contacts import Contact
from app.db.models.expenses import Expense, ExpenseStatus
from app.db.models.invoicing import Invoice, InvoiceKind, InvoiceStatus
from app.db.models.recon import Reconciliation, ReconTargetType
from app.db.models.users import User
from app.db.session import get_db

router = APIRouter(prefix="/exports", tags=["exports"])

TWO_PLACES = Decimal("0.01")

SALES_TITLE = "Ingresos"
PURCHASES_TITLE = "Gastos"

SALES_HEADERS = [
    "Fecha", "Num", "Fecha operación", "Vencimiento", "Cliente", "Descripción",
    "Tags", "Cuenta", "F.Pago", "Subtotal", "IGI", "Total", "Cobrado",
]
SALES_MONEY_COLS = {9, 10, 11, 12}

PURCHASE_HEADERS = [
    "Fecha emisión", "Num", "Num interno", "Vencimiento", "Proveedor", "Descripción",
    "Tags", "Cuenta", "F.Pago", "Subtotal", "IGI", "Total", "Estado",
]
PURCHASE_MONEY_COLS = {9, 10, 11}

EXPENSE_STATUS_LABELS = {
    ExpenseStatus.pending: "Pendiente",
    ExpenseStatus.paid: "Pagado",
    ExpenseStatus.disputed: "Disputado",
}

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


# ------------------------------------------------------------ shared filters


class InvoiceExportFilters:
    """Same query params as GET /invoices (list)."""

    def __init__(
        self,
        q: str | None = None,
        status: InvoiceStatus | None = None,
        kind: InvoiceKind | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        tag: str | None = None,
        contact_id: uuid.UUID | None = None,
    ):
        self.q = q
        self.status = status
        self.kind = kind
        self.date_from = date_from
        self.date_to = date_to
        self.tag = tag
        self.contact_id = contact_id


class ExpenseExportFilters:
    """Same query params as GET /expenses (list)."""

    def __init__(
        self,
        q: str | None = None,
        status: ExpenseStatus | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        tag: str | None = None,
        contact_id: uuid.UUID | None = None,
    ):
        self.q = q
        self.status = status
        self.date_from = date_from
        self.date_to = date_to
        self.tag = tag
        self.contact_id = contact_id


# --------------------------------------------------------------- data access


def _money(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(TWO_PLACES)


def _iso(value: date | None) -> str:
    return value.isoformat() if value else ""


async def _collected_amounts(db: AsyncSession, invoice_ids: list[uuid.UUID]) -> dict:
    """Sum of reconciliation amount_applied per invoice, one grouped query."""
    if not invoice_ids:
        return {}
    rows = (await db.execute(
        select(
            Reconciliation.target_id,
            func.coalesce(func.sum(Reconciliation.amount_applied), 0),
        )
        .where(
            Reconciliation.target_type == ReconTargetType.invoice,
            Reconciliation.target_id.in_(invoice_ids),
        )
        .group_by(Reconciliation.target_id)
    )).all()
    return {target_id: _money(total) for target_id, total in rows}


async def _sales_rows(db: AsyncSession, f: InvoiceExportFilters) -> list[list]:
    """Invoice rows for the export — same filter semantics as list_invoices,
    but ordered chronologically (a report, not a working list)."""
    stmt = (
        select(Invoice, Contact.legal_name)
        .join(Contact, Contact.id == Invoice.contact_id)
        .options(selectinload(Invoice.lines))
        .order_by(effective_date(Invoice), Invoice.full_number)
    )
    if f.kind is not None:
        stmt = stmt.where(Invoice.kind == f.kind)
    else:
        stmt = stmt.where(Invoice.kind != InvoiceKind.quote)
    if f.status is not None:
        stmt = stmt.where(Invoice.status == f.status)
    if f.contact_id is not None:
        stmt = stmt.where(Invoice.contact_id == f.contact_id)
    if f.q:
        pattern = f"%{f.q}%"
        stmt = stmt.where(
            or_(Invoice.full_number.ilike(pattern), Contact.legal_name.ilike(pattern))
        )
    # Same period semantics as the list: issue date, else creation day.
    stmt = stmt.where(*period_conditions(Invoice, f.date_from, f.date_to))

    rows = (await db.execute(stmt)).all()
    if f.tag:
        rows = [(invoice, name) for invoice, name in rows if f.tag in (invoice.tags or [])]

    collected = await _collected_amounts(db, [invoice.id for invoice, _n in rows])
    result = []
    for invoice, contact_name in rows:
        cobrado = (
            _money(invoice.total) if invoice.status == InvoiceStatus.paid
            else collected.get(invoice.id, Decimal("0.00"))
        )
        result.append([
            _iso(invoice.issue_date),
            invoice.full_number or "",
            _iso(invoice.issue_date),  # Fecha operación: same as issue date
            _iso(invoice.due_date),
            contact_name,
            invoice.lines[0].description if invoice.lines else "",
            ", ".join(invoice.tags or []),
            "",  # Cuenta: not resolvable from the invoice row (see module docstring)
            invoice.payment_method or "",
            _money(invoice.subtotal),
            _money(invoice.tax_total),
            _money(invoice.total),
            cobrado,
        ])
    return result


async def _purchase_rows(db: AsyncSession, f: ExpenseExportFilters) -> list[list]:
    """Expense rows for the export — same filter semantics as list_expenses."""
    stmt = (
        select(Expense, Contact.legal_name, Category.name)
        .outerjoin(Contact, Contact.id == Expense.contact_id)
        .outerjoin(Category, Category.id == Expense.category_id)
        .order_by(effective_date(Expense), Expense.internal_number)
    )
    if f.status is not None:
        stmt = stmt.where(Expense.status == f.status)
    if f.contact_id is not None:
        stmt = stmt.where(Expense.contact_id == f.contact_id)
    if f.q:
        pattern = f"%{f.q}%"
        stmt = stmt.where(or_(
            Expense.supplier_invoice_number.ilike(pattern),
            Expense.internal_number.ilike(pattern),
            Expense.merchant.ilike(pattern),
            Contact.legal_name.ilike(pattern),
        ))
    stmt = stmt.where(*period_conditions(Expense, f.date_from, f.date_to))

    rows = (await db.execute(stmt)).all()
    if f.tag:
        rows = [
            (expense, contact_name, category_name)
            for expense, contact_name, category_name in rows
            if f.tag in (expense.tags or [])
        ]

    return [
        [
            _iso(expense.issue_date),
            expense.supplier_invoice_number or "",
            expense.internal_number or "",
            _iso(expense.due_date),
            contact_name or expense.merchant or "",
            expense.notes or "",
            ", ".join(expense.tags or []),
            category_name or "",
            expense.payment_method or "",
            _money(expense.subtotal),
            _money(expense.tax_total),
            _money(expense.total),
            EXPENSE_STATUS_LABELS[expense.status],
        ]
        for expense, contact_name, category_name in rows
    ]


def _totals_row(rows: list[list], money_cols: set[int], width: int) -> list:
    totals: list = [""] * width
    totals[0] = "Total"
    for col in money_cols:
        totals[col] = sum((row[col] for row in rows), Decimal("0")).quantize(TWO_PLACES)
    return totals


# ------------------------------------------------------- filenames / headers


def _range_label(date_from: date | None, date_to: date | None) -> str:
    if date_from and date_to:
        return f"{date_from.isoformat()} a {date_to.isoformat()}"
    if date_from:
        return f"desde {date_from.isoformat()}"
    if date_to:
        return f"hasta {date_to.isoformat()}"
    return "todo"


def _attachment_headers(filename: str) -> dict[str, str]:
    """Content-Disposition with an ASCII fallback plus RFC 5987 UTF-8 name."""
    fallback = (
        unicodedata.normalize("NFKD", filename)
        .encode("ascii", "ignore").decode().replace('"', "")
    ) or "export"
    return {
        "Content-Disposition":
            f'attachment; filename="{fallback}"; filename*=UTF-8\'\'{quote(filename)}'
    }


# ------------------------------------------------------------------ builders



def _build_xlsx(
    company_name: str, title: str, range_label: str,
    headers: list[str], rows: list[list], money_cols: set[int],
) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    bold = Font(bold=True)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = title

    sheet.append([_safe_cell(company_name)])
    sheet.cell(row=1, column=1).font = bold
    sheet.append([title])
    sheet.append([range_label])
    sheet.append([])

    sheet.append(headers)
    for col in range(1, len(headers) + 1):
        sheet.cell(row=5, column=col).font = bold

    for row in rows:
        sheet.append([float(cell) if isinstance(cell, Decimal) else _safe_cell(cell) for cell in row])

    totals = _totals_row(rows, money_cols, len(headers))
    sheet.append([float(cell) if isinstance(cell, Decimal) else _safe_cell(cell) for cell in totals])
    totals_index = sheet.max_row
    for col in range(1, len(headers) + 1):
        sheet.cell(row=totals_index, column=col).font = bold

    for col in money_cols:
        for row_index in range(6, totals_index + 1):
            sheet.cell(row=row_index, column=col + 1).number_format = "#,##0.00"

    # Column widths sized to the longest rendered value (capped)
    for col, header in enumerate(headers):
        longest = max(
            [len(header)]
            + [len(f"{cell:.2f}" if isinstance(cell, Decimal) else str(cell))
               for source in (rows, [totals]) for cell in (r[col] for r in source)]
        )
        sheet.column_dimensions[get_column_letter(col + 1)].width = min(longest + 2, 45)

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _format_cell(cell) -> str:
    if isinstance(cell, Decimal):
        return f"{cell:.2f}"
    return _safe_cell(str(cell))


def _build_csv(headers: list[str], rows: list[list]) -> bytes:
    """Headers + data only (no title/totals rows), ';' delimiter and UTF-8 BOM
    so a double-click in Spanish Excel opens it correctly."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow(headers)
    for row in rows:
        writer.writerow([_format_cell(cell) for cell in row])
    return buffer.getvalue().encode("utf-8-sig")


_env = Environment(loader=BaseLoader(), autoescape=True)

_PDF_TEMPLATE = """<!doctype html>
<html><head><meta charset="utf-8"><style>
@page { size: A4 landscape; margin: 12mm; }
body { font-family: Helvetica, Arial, sans-serif; color: #24292f; margin: 0; }
h1 { font-size: 15px; margin: 0 0 2px; }
.subtitle { font-size: 10px; color: #57606a; margin-bottom: 10px; }
table { width: 100%; border-collapse: collapse; font-size: 9px; }
th { text-align: left; text-transform: uppercase; letter-spacing: .05em;
  font-size: 7.5px; color: #57606a; border-bottom: 1.5px solid #24292f;
  padding: 4px 5px; }
td { padding: 4px 5px; border-bottom: 1px solid #eceef1; vertical-align: top; }
tbody tr:nth-child(even) td { background: #f6f8fa; }
th.num, td.num { text-align: right; font-variant-numeric: tabular-nums; }
tfoot td { font-weight: bold; background: #eef1f4; border-top: 1.5px solid #24292f;
  border-bottom: none; }
</style></head>
<body>
  <h1>{{ company_name }} — {{ title }}</h1>
  <div class="subtitle">{{ range_label }}</div>
  <table>
    <thead><tr>
      {%- for header in headers %}
      <th{% if loop.index0 in money_cols %} class="num"{% endif %}>{{ header }}</th>
      {%- endfor %}
    </tr></thead>
    <tbody>
    {%- for row in rows %}
      <tr>
      {%- for cell in row %}
        <td{% if loop.index0 in money_cols %} class="num"{% endif %}>{{ cell }}</td>
      {%- endfor %}
      </tr>
    {%- endfor %}
    </tbody>
    <tfoot><tr>
      {%- for cell in totals %}
      <td{% if loop.index0 in money_cols %} class="num"{% endif %}>{{ cell }}</td>
      {%- endfor %}
    </tr></tfoot>
  </table>
</body></html>"""


def _build_pdf(
    company_name: str, title: str, range_label: str,
    headers: list[str], rows: list[list], money_cols: set[int],
) -> bytes:
    try:
        from weasyprint import HTML
    except Exception as exc:  # missing system libs (pango/cairo)
        raise InvalidStateError(
            "PDF engine unavailable: WeasyPrint system libraries not installed"
        ) from exc
    html = _env.from_string(_PDF_TEMPLATE).render(
        company_name=company_name, title=title, range_label=range_label,
        headers=headers, money_cols=money_cols,
        rows=[[_format_cell(cell) for cell in row] for row in rows],
        totals=[_format_cell(cell) for cell in _totals_row(rows, money_cols, len(headers))],
    )
    return HTML(string=html).write_pdf()


# ----------------------------------------------------------------- endpoints


async def _company_name(db: AsyncSession) -> str:
    company: CompanySettings = await get_setting(db, "company")
    return company.legal_name


@router.get("/invoices.xlsx")
async def export_invoices_xlsx(
    filters: InvoiceExportFilters = Depends(),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    company_name = await _company_name(db)
    range_label = _range_label(filters.date_from, filters.date_to)
    rows = await _sales_rows(db, filters)
    content = _build_xlsx(
        company_name, SALES_TITLE, range_label, SALES_HEADERS, rows, SALES_MONEY_COLS
    )
    return Response(
        content, media_type=XLSX_MEDIA_TYPE,
        headers=_attachment_headers(f"{company_name} - {SALES_TITLE} {range_label}.xlsx"),
    )


@router.get("/invoices.csv")
async def export_invoices_csv(
    filters: InvoiceExportFilters = Depends(),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    company_name = await _company_name(db)
    range_label = _range_label(filters.date_from, filters.date_to)
    rows = await _sales_rows(db, filters)
    return Response(
        _build_csv(SALES_HEADERS, rows), media_type="text/csv",
        headers=_attachment_headers(f"{company_name} - {SALES_TITLE} {range_label}.csv"),
    )


@router.get("/invoices.pdf")
async def export_invoices_pdf(
    filters: InvoiceExportFilters = Depends(),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    company_name = await _company_name(db)
    range_label = _range_label(filters.date_from, filters.date_to)
    rows = await _sales_rows(db, filters)
    content = _build_pdf(
        company_name, SALES_TITLE, range_label, SALES_HEADERS, rows, SALES_MONEY_COLS
    )
    return Response(
        content, media_type="application/pdf",
        headers=_attachment_headers(f"{company_name} - {SALES_TITLE} {range_label}.pdf"),
    )


@router.get("/expenses.xlsx")
async def export_expenses_xlsx(
    filters: ExpenseExportFilters = Depends(),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    company_name = await _company_name(db)
    range_label = _range_label(filters.date_from, filters.date_to)
    rows = await _purchase_rows(db, filters)
    content = _build_xlsx(
        company_name, PURCHASES_TITLE, range_label,
        PURCHASE_HEADERS, rows, PURCHASE_MONEY_COLS,
    )
    return Response(
        content, media_type=XLSX_MEDIA_TYPE,
        headers=_attachment_headers(f"{company_name} - {PURCHASES_TITLE} {range_label}.xlsx"),
    )


@router.get("/expenses.csv")
async def export_expenses_csv(
    filters: ExpenseExportFilters = Depends(),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    company_name = await _company_name(db)
    range_label = _range_label(filters.date_from, filters.date_to)
    rows = await _purchase_rows(db, filters)
    return Response(
        _build_csv(PURCHASE_HEADERS, rows), media_type="text/csv",
        headers=_attachment_headers(f"{company_name} - {PURCHASES_TITLE} {range_label}.csv"),
    )


@router.get("/expenses.pdf")
async def export_expenses_pdf(
    filters: ExpenseExportFilters = Depends(),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    company_name = await _company_name(db)
    range_label = _range_label(filters.date_from, filters.date_to)
    rows = await _purchase_rows(db, filters)
    content = _build_pdf(
        company_name, PURCHASES_TITLE, range_label,
        PURCHASE_HEADERS, rows, PURCHASE_MONEY_COLS,
    )
    return Response(
        content, media_type="application/pdf",
        headers=_attachment_headers(f"{company_name} - {PURCHASES_TITLE} {range_label}.pdf"),
    )
