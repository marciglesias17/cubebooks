"""Scheduled monthly accountant export (worker cron).

Once an hour the cron checks every organization's accountant-export settings:
if enabled and today is on/after the configured day of month at the configured
hour, it builds CSV/XLSX exports of the previous full calendar month's sales
(ventas = invoices) and purchases (compras = expenses) and emails them to the
gestoría recipients through the org's default SMTP account.

Idempotency: a separate `accountant_export_state` key records the last reporting
month sent, so re-runs (hourly polling, worker restarts) are no-ops and a send
failure leaves the month unmarked so it retries.

Runs without a request, so nothing sets the tenant ContextVar: the task lists
every organization and processes each one inside tenant_context(org_id). The
CSV/XLSX row builders are reused headlessly from the exports router.
"""

from calendar import monthrange
from datetime import date

import structlog
from sqlalchemy import select

from app.core.settings_service import get_setting, put_setting
from app.db.models.orgs import Organization
from app.db.session import async_session
from app.db.tenancy import tenant_context
from app.modules.exports.emailer import send_report_email
from app.modules.exports.router import (
    PURCHASE_HEADERS,
    PURCHASE_MONEY_COLS,
    PURCHASES_TITLE,
    SALES_HEADERS,
    SALES_MONEY_COLS,
    SALES_TITLE,
    ExpenseExportFilters,
    InvoiceExportFilters,
    _build_csv,
    _build_xlsx,
    _company_name,
    _purchase_rows,
    _sales_rows,
)

log = structlog.get_logger()


def _previous_month(today: date) -> tuple[int, int]:
    """Return (year, month) of the full calendar month before `today`."""
    if today.month > 1:
        return today.year, today.month - 1
    return today.year - 1, 12


async def process_accountant_export(today: date | None = None) -> str:
    """Iterate every organization and send its due monthly export. `today` is
    injectable for tests; defaults to the current date."""
    today = today or date.today()
    async with async_session() as db:
        # Organization is not tenant-scoped: a plain select lists every org.
        org_ids = (await db.execute(select(Organization.id))).scalars().all()
    if not org_ids:
        return "accountant_export: no organizations"

    messages = []
    for org_id in org_ids:
        with tenant_context(org_id):
            try:
                messages.append(await _process_org(today))
            except Exception as exc:                       # isolate per-org failure
                log.error("accountant_export.failed",
                          organization_id=str(org_id), error=str(exc))
                messages.append(f"error: {exc}")
    return "accountant_export: " + "; ".join(messages)


async def _process_org(today: date) -> str:
    """Build and send the previous month's export for the active tenant; every
    query here is auto-scoped by the tenancy listener."""
    async with async_session() as db:
        cfg = await get_setting(db, "accountant_export")
        if not cfg.enabled:
            return "disabled"
        # Cron runs hourly: gate on the configured day and hour.
        if today.day < cfg.day_of_month or today.hour != cfg.send_hour:
            return "not due"
        if not cfg.recipients:
            return "no recipients"

        year, month = _previous_month(today)
        target_ym = f"{year:04d}-{month:02d}"

        # Idempotency marker the UI never writes.
        state = await get_setting(db, "accountant_export_state")
        if state.last_sent_ym == target_ym:
            return f"already sent {target_ym}"

        d_from = date(year, month, 1)
        d_to = date(year, month, monthrange(year, month)[1])
        company = await _company_name(db)
        fmt = cfg.file_format

        attachments: list[tuple[str, bytes]] = []
        if cfg.include_sales:
            rows = await _sales_rows(db, InvoiceExportFilters(date_from=d_from, date_to=d_to))
            attachments.append((
                f"ventas_{target_ym}.{fmt}",
                _serialize(fmt, company, SALES_TITLE, target_ym,
                           SALES_HEADERS, rows, SALES_MONEY_COLS),
            ))
        if cfg.include_purchases:
            rows = await _purchase_rows(db, ExpenseExportFilters(date_from=d_from, date_to=d_to))
            attachments.append((
                f"compras_{target_ym}.{fmt}",
                _serialize(fmt, company, PURCHASES_TITLE, target_ym,
                           PURCHASE_HEADERS, rows, PURCHASE_MONEY_COLS),
            ))
        if not attachments:
            return "nothing to send (both datasets off)"

        try:
            await send_report_email(
                db,
                to_addrs=cfg.recipients,
                subject=f"{company} — Ventas y Compras {target_ym}",
                body_text=(
                    f"Adjuntamos los ficheros de ventas y compras de {target_ym}.\n\n"
                    f"{company}"
                ),
                attachments=attachments,
                file_format=fmt,
            )
        except Exception as exc:                           # e.g. no SMTP account
            log.error("accountant_export.send_failed",
                      ym=target_ym, error=str(exc))
            return f"send failed: {exc}"                    # NOT marked sent → retries

        # Mark sent only after a successful send. Worker has no Redis handle
        # here; the API picks the new value up on its next cache expiry.
        await put_setting(db, None, "accountant_export_state", {"last_sent_ym": target_ym})
        await db.commit()
        log.info("accountant_export.sent", ym=target_ym, recipients=len(cfg.recipients))
        return f"sent {target_ym} to {len(cfg.recipients)}"


def _serialize(
    fmt: str, company: str, title: str, range_label: str,
    headers: list[str], rows: list[list], money_cols: set[int],
) -> bytes:
    """Serialize export rows to the configured format (csv default, xlsx opt)."""
    if fmt == "xlsx":
        return _build_xlsx(company, title, range_label, headers, rows, money_cols)
    return _build_csv(headers, rows)
