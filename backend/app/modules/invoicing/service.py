"""Invoice domain logic: totals, sequential numbering, issue/void transitions.

Invariants:
- Issued documents are immutable (edits only while draft).
- Numbers are sequential per series, assigned atomically at issue time
  (SELECT ... FOR UPDATE on the series row).
"""

import uuid
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import InvalidStateError, NotFoundError
from app.db.base import utcnow
from app.db.models.catalog import NumberSeries, SeriesDocType, Tax
from app.db.models.invoicing import Invoice, InvoiceLine, InvoiceStatus
from app.db.models.services import Service

TWO_PLACES = Decimal("0.01")


def _round(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


async def default_series_id(db: AsyncSession, doc_type: SeriesDocType) -> uuid.UUID | None:
    """The organization's default series for a document type, or None if it has
    none. Tenant-scoped by the ORM listener, so callers without a request (the
    recurring cron) must already be inside tenant_context.

    Deliberately NOT called from issue_invoice: that function is shared with
    quotes, so a hardcoded doc_type there would let a series-less quote consume
    the invoice sequence. Callers resolve the default when building the document."""
    stmt = (
        select(NumberSeries.id)
        .where(NumberSeries.doc_type == doc_type)
        .order_by(NumberSeries.is_default.desc(), NumberSeries.created_at)
    )
    return (await db.execute(stmt)).scalars().first()


async def compute_line(db: AsyncSession, line: InvoiceLine) -> None:
    """Fill snapshot rate and cached amounts for a line.

    Lines referencing a catalog service inherit its name/price/tax as
    defaults; values set explicitly on the line always win."""
    if line.service_id is not None:
        catalog_service = await db.get(Service, line.service_id)
        if catalog_service is None:
            raise NotFoundError("Service not found")
        if not line.description:
            line.description = catalog_service.name
            if catalog_service.description:
                line.description += f"\n{catalog_service.description}"
        if not line.unit_price or Decimal(line.unit_price) == 0:
            line.unit_price = catalog_service.unit_price
        if line.tax_id is None:
            line.tax_id = catalog_service.tax_id
    rate = Decimal("0")
    if line.tax_id is not None:
        tax = await db.get(Tax, line.tax_id)
        if tax is None:
            raise NotFoundError("Tax not found")
        rate = Decimal(tax.rate)
    gross = Decimal(line.qty) * Decimal(line.unit_price)
    discounted = gross * (Decimal("1") - Decimal(line.discount_pct) / Decimal("100"))
    line.tax_rate_snapshot = rate
    line.line_subtotal = _round(discounted)
    line.line_tax = _round(discounted * rate / Decimal("100"))
    line.line_total = _round(line.line_subtotal + line.line_tax)


def compute_totals(invoice: Invoice) -> None:
    invoice.subtotal = _round(sum((line.line_subtotal for line in invoice.lines), Decimal("0")))
    invoice.tax_total = _round(sum((line.line_tax for line in invoice.lines), Decimal("0")))
    invoice.total = _round(invoice.subtotal + invoice.tax_total)


def render_number(series: NumberSeries, number: int, on_date: date) -> str:
    out = series.format.replace("%YYYY%", f"{on_date.year:04d}").replace("%YY%", f"{on_date.year % 100:02d}")
    # %N..N% width equals the number of N characters
    import re

    match = re.search(r"%(N+)%", out)
    if match:
        width = len(match.group(1))
        out = out[: match.start()] + f"{number:0{width}d}" + out[match.end():]
    else:
        out = f"{out}{number}"
    return f"{series.prefix}{out}"


async def _last_number_in_year(db: AsyncSession, series_id: uuid.UUID, year: int) -> int:
    """Highest number already issued from a series for documents dated in `year`."""
    stmt = select(func.max(Invoice.number)).where(
        Invoice.series_id == series_id,
        Invoice.issue_date >= date(year, 1, 1),
        Invoice.issue_date <= date(year, 12, 31),
    )
    return (await db.execute(stmt)).scalar_one_or_none() or 0


async def next_number(db: AsyncSession, series_id: uuid.UUID, on_date: date) -> tuple[int, str]:
    """Atomically reserve the next sequential number of a series.

    The series counter always belongs to `current_year`. A document dated in an
    earlier year (issued late, backdated) must not touch it: resetting would
    restart the older year at 1 and, on the next current-year document, restart
    the current year too, handing out numbers that already exist."""
    stmt = select(NumberSeries).where(NumberSeries.id == series_id).with_for_update()
    series = (await db.execute(stmt)).scalar_one_or_none()
    if series is None:
        raise NotFoundError("Number series not found")
    if series.year_reset and series.current_year is not None and on_date.year < series.current_year:
        number = await _last_number_in_year(db, series.id, on_date.year) + 1
        return number, render_number(series, number, on_date)
    if series.year_reset and series.current_year != on_date.year:
        series.current_year = on_date.year
        series.next_number = 1
    number = series.next_number
    series.next_number += 1
    return number, render_number(series, number, on_date)


async def issue_invoice(db: AsyncSession, invoice: Invoice, issue_date: date) -> Invoice:
    if invoice.status != InvoiceStatus.draft:
        raise InvalidStateError("Only draft documents can be issued")
    if not invoice.lines:
        raise InvalidStateError("Cannot issue a document without lines")
    if invoice.series_id is None:
        raise InvalidStateError("A number series is required to issue")
    compute_totals(invoice)
    number, full_number = await next_number(db, invoice.series_id, issue_date)
    invoice.number = number
    invoice.full_number = full_number
    invoice.issue_date = issue_date
    invoice.status = InvoiceStatus.issued
    invoice.issued_at = utcnow()
    return invoice


def assert_editable(invoice: Invoice) -> None:
    if invoice.status != InvoiceStatus.draft:
        raise InvalidStateError("Issued documents are immutable; create a credit note instead")
