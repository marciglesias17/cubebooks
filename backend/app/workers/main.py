"""arq worker: background jobs + scheduled mail polling.

Run with:  uv run arq app.workers.main.WorkerSettings
"""

import uuid
from datetime import date
from decimal import Decimal, InvalidOperation

from arq import cron
from arq.connections import RedisSettings as ArqRedisSettings

from app.core.config import get_infra
from app.db.models.expenses import ExpenseDocStatus
from app.db.session import async_session
from app.db.tenancy import tenant_context, untenanted

# Review flags that must never be auto-approved past — each means the document
# needs a human look regardless of confidence.
_BLOCKING_FLAGS = {"not_an_invoice", "low_confidence", "not_pdf"}

# Ceiling on post-import categorization passes. Each pass places up to 300
# movements, so this clears a few thousand of backlog and still bounds both the
# AI spend and the job's runtime.
MAX_CATEGORIZE_PASSES = 10


def _is_blocking(flag: str) -> bool:
    return flag in _BLOCKING_FLAGS or flag.startswith("extraction_failed")


def _parse_iso_date(value: str | None) -> date | None:
    """Parse an AI-supplied ISO date, tolerating junk (→ None)."""
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _to_decimal(value) -> Decimal:
    """Coerce an AI-extracted number to a 2dp Decimal (None/garbage → 0)."""
    if value is None:
        return Decimal("0")
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return Decimal("0")


async def extract_expense_document(ctx: dict, doc_id: str) -> str:
    """Extract a pending expense document with Anthropic and move it to review."""
    from app.core.storage import read_bytes
    from app.db.models.documents import Document
    from app.db.models.expenses import ExpenseDocument
    from app.modules.ai.extractor import check_budget, extract_invoice
    from app.modules.expenses.service import expense_category_names

    async with async_session() as db:
        # Job args carry no organization: locate the document untenanted, then
        # run everything else inside its organization's tenant context so all
        # reads (settings, categories) and writes (AI job) stay in that org.
        with untenanted():
            doc = await db.get(ExpenseDocument, uuid.UUID(doc_id))
        if doc is None or doc.status not in (
            ExpenseDocStatus.received, ExpenseDocStatus.extracting
        ):
            return "skipped"
        with tenant_context(doc.organization_id):
            binary = await db.get(Document, doc.document_id)
            if binary is None or not binary.mime.startswith("application/pdf"):
                doc.status = ExpenseDocStatus.pending_review
                doc.review_flags = (doc.review_flags or []) + ["not_pdf"]
                await db.commit()
                return "not_pdf"

            doc.status = ExpenseDocStatus.extracting
            await db.commit()

            try:
                await check_budget(db)
                categories = await expense_category_names(db)
                extraction, _job = await extract_invoice(
                    db, read_bytes(binary.storage_path), categories,
                    input_ref=f"expense_document:{doc.id}",
                )
                doc.ai_extraction = extraction.model_dump()
                doc.ai_confidence = extraction.confidence
                doc.ai_model = _job.model
                # A successful pass supersedes earlier failures: drop stale flags
                flags = [
                    flag for flag in (doc.review_flags or [])
                    if not flag.startswith("extraction_failed")
                ]
                if not extraction.is_invoice:
                    flags.append("not_an_invoice")
                from app.core.settings_service import get_setting

                ai_settings = await get_setting(db, "ai")
                if extraction.confidence < ai_settings.confidence_review_threshold:
                    flags.append("low_confidence")
                doc.review_flags = flags
                # Persist the extraction result and default the doc to human
                # review FIRST, so the AI output is never lost if the optional,
                # gated auto-approval below fails or is declined.
                doc.status = ExpenseDocStatus.pending_review
                await db.commit()

                # Configurable scanner auto-approval (default OFF). Only a
                # high-confidence, clean extraction with a resolvable supplier
                # and a positive total is posted straight to an Expense —
                # creating the supplier and its journal entry — with no human
                # in the loop. Anything else stays in pending_review.
                if (
                    ai_settings.auto_approve_enabled
                    and extraction.is_invoice
                    and extraction.confidence >= ai_settings.auto_approve_min_confidence
                    and not any(_is_blocking(flag) for flag in flags)
                    and extraction.supplier_name
                    and (extraction.total or 0) > 0
                ):
                    from app.modules.expenses.service import (
                        ApproveFields,
                        approve_expense_document,
                    )

                    fields = ApproveFields(
                        new_supplier_name=extraction.supplier_name,
                        new_supplier_tax_id=extraction.supplier_tax_id,
                        new_supplier_iban=extraction.supplier_iban,
                        new_supplier_email=extraction.supplier_email,
                        supplier_invoice_number=extraction.invoice_number,
                        issue_date=_parse_iso_date(extraction.issue_date),
                        due_date=_parse_iso_date(extraction.due_date),
                        currency=extraction.currency or "EUR",
                        subtotal=_to_decimal(extraction.subtotal),
                        tax_total=_to_decimal(extraction.tax_amount),
                        total=_to_decimal(extraction.total),
                    )
                    try:
                        await approve_expense_document(db, doc, fields, reviewed_by=None)
                        return "auto_approved"
                    except Exception as exc:
                        # Auto-approval must never block the intake queue: on any
                        # failure (including a duplicate, which the service already
                        # committed as `duplicate`) the doc keeps its last committed
                        # state and the work falls back to normal human review.
                        await db.rollback()
                        return f"auto_approve_skipped: {exc}"[:120]
                return "ok"
            except Exception as exc:
                doc.status = ExpenseDocStatus.pending_review
                doc.review_flags = (doc.review_flags or []) + [f"extraction_failed: {exc}"[:120]]
                await db.commit()
                return f"failed: {exc}"


async def ai_recon_suggest(ctx: dict, org_id: str, account_id: str | None = None) -> str:
    """Annotate an organization's unmatched money-out residual with AI posting
    suggestions. Runs entirely inside the org's tenant context (job args carry no
    organization); never touches another org or the active-org pointer."""
    from app.modules.ai.recon_suggest import run_ai_recon_suggest

    async with async_session() as db:
        with tenant_context(uuid.UUID(org_id)):
            return await run_ai_recon_suggest(
                db, uuid.UUID(account_id) if account_id else None
            )


async def process_import(ctx: dict, org_id: str, account_id: str | None = None) -> str:
    """Post-import automation for PERSONAL organizations: pair own-account
    transfers, then categorize the new movements, so uploading a statement needs
    no follow-up clicks.

    Business organizations are deliberately excluded. Their reconciliation
    cascade auto-matches documents and posts journal entries
    (engine.py -> accounting.post_reconciliation), and firing that off an upload
    would put real accounting entries in the books with nobody reviewing them.
    Only the transfer step runs here, never the document cascade: transfer links
    post nothing (engine.apply_transfer), so this job cannot touch the journal.

    Job args carry no organization: the kind lookup is untenanted, everything
    else runs inside the org's tenant context."""
    from sqlalchemy import select

    from app.db.models.banking import BankTransaction, TxStatus
    from app.db.models.orgs import Organization, OrganizationKind
    from app.modules.banking.categorize import run_auto_categorize
    from app.modules.recon import engine

    org_uuid = uuid.UUID(org_id)
    async with async_session() as db:
        with untenanted():
            org = await db.get(Organization, org_uuid)
        if org is None:
            return "skipped: organization not found"
        if org.kind != OrganizationKind.personal:
            return "skipped: business organization"

        with tenant_context(org_uuid):
            conditions = [
                BankTransaction.deleted_at.is_(None),
                BankTransaction.status == TxStatus.unmatched,
            ]
            if account_id is not None:
                conditions.append(BankTransaction.bank_account_id == uuid.UUID(account_id))
            txs = (await db.execute(select(BankTransaction).where(*conditions))).scalars().all()
            paired = ambiguous = 0
            for tx in txs:
                # A counterpart settled earlier in this loop leaves its partner
                # already matched; skip it rather than re-pairing.
                if tx.status != TxStatus.unmatched:
                    continue
                if await engine.detect_transfer(db, tx):
                    # detect_transfer returns True for both outcomes: an
                    # unambiguous pair is settled, anything else only suggests.
                    if tx.status == TxStatus.matched_auto:
                        paired += 1
                    else:
                        ambiguous += 1
            await db.flush()

            # Not scoped to the imported account: the point is to leave nothing
            # pending in the org, backlog included. run_auto_categorize caps each
            # pass, so loop until it stops making progress — bounded by
            # MAX_CATEGORIZE_PASSES so a batch the AI cannot place (or a bug)
            # can never spin.
            org_rules = rules = ai = passes = 0
            remaining = 0
            ai_error: str | None = None
            while passes < MAX_CATEGORIZE_PASSES:
                result = await run_auto_categorize(db, account_id=None, use_ai=True)
                org_rules += result.org_rules
                rules += result.rules
                ai += result.ai
                remaining = result.remaining
                ai_error = result.ai_error
                passes += 1
                # Stop on: nothing left, nothing placed this pass, or the AI
                # failed (budget spent / no key) — retrying would just repeat it.
                if remaining == 0 or (result.org_rules + result.rules + result.ai) == 0 or ai_error:
                    break
            await db.commit()

    summary = (
        f"transfers={paired} ambiguous={ambiguous} org_rules={org_rules} "
        f"rules={rules} ai={ai} passes={passes} remaining={remaining}"
    )
    return f"{summary} ai_error={ai_error}" if ai_error else summary


async def contract_finalize(ctx: dict, contract_id: str) -> str:
    """Retry building a signed contract's final PDF.

    Enqueued when the signature was committed but the artifact could not be
    produced — typically WeasyPrint missing for the certificate page. Idempotent:
    a contract that already has its signed document is a no-op."""
    from app.modules.contracts.service import finalize_in_worker

    return await finalize_in_worker(uuid.UUID(contract_id))


async def run_recurring_invoices(ctx: dict) -> str:
    """Cron entry: create invoices for due recurring templates."""
    from app.modules.recurring.tasks import process_due_recurring_invoices

    return await process_due_recurring_invoices()


async def run_monthly_payroll(ctx: dict) -> str:
    """Cron entry: auto-generate the current month's payroll run when due."""
    from app.modules.payroll.tasks import process_monthly_payroll

    return await process_monthly_payroll()


async def run_accountant_export(ctx: dict) -> str:
    """Cron entry: email the previous month's sales/purchases exports to the
    gestoría for every organization whose schedule is due this hour."""
    from app.modules.exports.tasks import process_accountant_export

    return await process_accountant_export()


async def poll_mailboxes(ctx: dict) -> str:
    """Cron entry: poll every active IMAP account that is due."""
    from app.workers.mail import poll_all_accounts

    return await poll_all_accounts()


async def purge_oauth_rows(ctx: dict) -> str:
    """Cron entry: drop expired authorization requests and unused anonymous
    OAuth clients. Both tables are written by anonymous endpoints and nothing
    else ever deletes from them."""
    from app.modules.oauth.tasks import purge_oauth_flow_rows

    return await purge_oauth_flow_rows()


async def startup(ctx: dict) -> None:
    pass


async def shutdown(ctx: dict) -> None:
    pass


class WorkerSettings:
    functions = [extract_expense_document, ai_recon_suggest, contract_finalize, process_import]
    cron_jobs = [
        cron(poll_mailboxes, minute=set(range(0, 60, 2)), run_at_startup=True),
        cron(run_recurring_invoices, minute={5}, run_at_startup=True),
        cron(run_monthly_payroll, hour={6}, minute={10}, run_at_startup=True),
        # Hourly: the task gates on each org's day_of_month + send_hour, so a
        # top-of-hour tick honors per-org schedules; run_at_startup off so a
        # mid-month restart doesn't fire it.
        cron(run_accountant_export, minute={15}, run_at_startup=False),
        # Daily. Nothing here is time-critical: the grace periods are days, so a
        # missed run costs nothing and a restart should not trigger a sweep.
        cron(purge_oauth_rows, hour={4}, minute={30}, run_at_startup=False),
    ]
    redis_settings = ArqRedisSettings.from_dsn(get_infra().redis_url)
    on_startup = startup
    on_shutdown = shutdown
    max_jobs = 4
    job_timeout = 600
