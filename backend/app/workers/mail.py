"""IMAP ingestion worker.

For each active mailbox: fetch the messages that arrived in the inbox folder
since the last poll, store the raw .eml, extract PDF attachments (ZIP expanded
one level with anti zip-bomb limits), dedup by Message-ID + attachment sha256,
create expense documents and queue AI extraction.

The mailbox is never modified: messages are read with BODY.PEEK so they stay
unread, and nothing is moved, labelled or flagged. Progress lives in the
database as a UID cursor on the account (last_uid, valid for one UIDVALIDITY
of the folder); Message-ID dedup covers any message seen twice when the cursor
is rebuilt.

Never follows download links in email bodies (phishing vector) — those
messages are flagged for human review instead.
"""

import io
import re
import uuid
import zipfile
from datetime import date, timedelta

import structlog
from arq.connections import RedisSettings as ArqRedisSettings
from arq.connections import create_pool
from imap_tools import AND, MailBox, MailMessage, U
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_infra
from app.core.crypto import decrypt_secret
from app.core.storage import store_bytes
from app.db.models.documents import Document
from app.db.models.expenses import ExpenseDocSource
from app.db.models.mail import EmailMessage, EmailSender, EmailStatus, SenderTrust
from app.db.models.settings import ImapAccount
from app.db.session import async_session
from app.db.tenancy import tenant_context, untenanted
from app.modules.expenses.service import ingest_document

log = structlog.get_logger()

MAX_ZIP_MEMBERS = 20
MAX_ZIP_UNCOMPRESSED = 50 * 1024 * 1024  # 50 MB
# When the cursor has to be (re)built — first poll of an account, the server
# renumbered the folder, or the account now points at another mailbox — only
# mail received in this window is read, so connecting a large inbox does not
# ingest years of history.
CURSOR_REBUILD_LOOKBACK_DAYS = 7
# Messages fetched per IMAP round trip; keeps memory bounded on big windows.
FETCH_BATCH = 20
LINK_HINTS = re.compile(
    r"(descarga\w* (tu |la )?factura|download (your )?invoice|ver factura|view invoice)",
    re.IGNORECASE,
)


def _extract_pdfs(msg: MailMessage) -> tuple[list[tuple[str, bytes]], list[str]]:
    """Return ([(filename, bytes)], flags). Expands ZIPs one level with limits."""
    pdfs: list[tuple[str, bytes]] = []
    flags: list[str] = []
    for att in msg.attachments:
        name = (att.filename or "attachment").strip()
        payload = att.payload or b""
        lower = name.lower()
        if lower.endswith(".pdf") or att.content_type == "application/pdf":
            pdfs.append((name, payload))
        elif lower.endswith(".zip"):
            try:
                with zipfile.ZipFile(io.BytesIO(payload)) as zf:
                    members = zf.infolist()
                    if len(members) > MAX_ZIP_MEMBERS:
                        flags.append("zip_too_many_files")
                        continue
                    total = sum(m.file_size for m in members)
                    if total > MAX_ZIP_UNCOMPRESSED:
                        flags.append("zip_too_large")
                        continue
                    for member in members:
                        if member.filename.lower().endswith(".pdf") and not member.is_dir():
                            pdfs.append((member.filename, zf.read(member)))
            except RuntimeError:
                flags.append("zip_password_protected")
            except zipfile.BadZipFile:
                flags.append("zip_corrupt")
    return pdfs, flags


def _addressed_to_alias(msg: MailMessage, aliases) -> bool:
    """True if the message is addressed to one of the configured invoice aliases.

    Empty/None aliases → True (accept all, backward compatible). Matching is
    case-insensitive and uses a substring test against the union of the recipient
    headers (To + Cc + Delivered-To + X-Original-To + Envelope-To), so a
    display-name wrapper like `"Facturas <fact@x.com>"` still matches.
    """
    if not aliases:
        return True
    recipients = [*(msg.to or ()), *(msg.cc or ())]
    header_values: list[str] = []
    for header in ("delivered-to", "x-original-to", "envelope-to"):
        header_values.extend(msg.headers.get(header, ()))
    haystack = " ".join([*recipients, *header_values]).lower()
    return any(alias in haystack for alias in aliases if alias)


def _auth_flags(msg: MailMessage) -> list[str]:
    """Inspect Authentication-Results for SPF/DKIM/DMARC failures."""
    flags = []
    header = "\n".join(msg.headers.get("authentication-results", ()))
    for mechanism in ("spf", "dkim", "dmarc"):
        if re.search(rf"{mechanism}\s*=\s*fail", header, re.IGNORECASE):
            flags.append(f"{mechanism}_fail")
    return flags


async def _sender_trust(db: AsyncSession, from_addr: str) -> tuple[SenderTrust, bool]:
    """Match sender against allow/block lists (full address first, then domain)."""
    domain = from_addr.split("@")[-1].lower() if "@" in from_addr else from_addr.lower()
    stmt = select(EmailSender).where(EmailSender.pattern.in_([from_addr.lower(), domain]))
    rows = (await db.execute(stmt)).scalars().all()
    for row in sorted(rows, key=lambda r: 0 if "@" in r.pattern else 1):
        return row.trust, row.auto_approve
    return SenderTrust.unknown, False


async def process_account(account_id: uuid.UUID) -> dict:
    """Poll one mailbox; returns counters.

    Reads every message with a UID above the stored cursor. When the cursor is
    missing or belongs to another UIDVALIDITY it is rebuilt from the mail of
    the last CURSOR_REBUILD_LOOKBACK_DAYS days and saved only once that window
    went through cleanly, so a failure repeats the window (dedup skips what was
    already ingested) instead of rescanning the whole folder.

    A message that fails stops the poll and the cursor stays just before it, so
    the next poll retries it; mail is never skipped silently.
    """
    counters = {"seen": 0, "pdfs": 0, "review": 0, "errors": 0, "skipped": 0}
    async with async_session() as db:
        account = await db.get(ImapAccount, account_id)
        if account is None or not account.active:
            return counters
        secret = decrypt_secret(account.secret_encrypted)

    queue = await create_pool(ArqRedisSettings.from_dsn(get_infra().redis_url))
    # imap-tools is sync; acceptable inside a worker job
    with MailBox(account.host, account.port).login(
        account.username, secret, initial_folder=account.folder_inbox
    ) as mailbox:
        status = mailbox.folder.status(account.folder_inbox, ("UIDVALIDITY", "UIDNEXT"))
        validity, uid_next = int(status["UIDVALIDITY"]), int(status["UIDNEXT"])
        rebuilding = account.last_uid is None or account.uid_validity != validity
        if rebuilding:
            since = date.today() - timedelta(days=CURSOR_REBUILD_LOOKBACK_DAYS)
            uids = sorted(int(u) for u in mailbox.uids(AND(date_gte=since)))
            cursor = 0
        else:
            cursor = account.last_uid
            # "N:*" always matches the newest message even when its UID is
            # below N, so the search alone would refetch it on every poll.
            uids = sorted(
                u for u in (int(x) for x in mailbox.uids(AND(uid=U(cursor + 1, "*"))))
                if u > cursor
            )

        failed = False
        if uids:
            criteria = AND(uid=[str(u) for u in uids])
            for msg in mailbox.fetch(criteria, mark_seen=False, bulk=FETCH_BATCH):
                uid = int(msg.uid)
                counters["seen"] += 1
                if not _addressed_to_alias(msg, account.invoice_aliases):
                    counters["skipped"] += 1
                else:
                    try:
                        result = await _process_message(account, msg, queue)
                    except Exception as exc:
                        log.error("mail.process_failed", uid=msg.uid, error=str(exc))
                        counters["errors"] += 1
                        failed = True
                        break
                    counters["pdfs"] += result["pdfs"]
                    counters["review"] += result["review"]
                cursor = uid

    if rebuilding:
        if not failed:
            # Everything below UIDNEXT (taken before the search) is either in
            # the window just read or older than it.
            await _save_cursor(account.id, max(cursor, uid_next - 1), validity)
    elif cursor != account.last_uid:
        await _save_cursor(account.id, cursor, validity)
    return counters


async def _save_cursor(account_id: uuid.UUID, last_uid: int, validity: int) -> None:
    async with async_session() as db:
        account = await db.get(ImapAccount, account_id)
        if account is None:
            return
        account.last_uid, account.uid_validity = last_uid, validity
        await db.commit()


async def _process_message(account: ImapAccount, msg: MailMessage, queue) -> dict:
    result = {"pdfs": 0, "review": 0}
    async with async_session() as db:
        # Technical dedup level 1: Message-ID per mailbox
        message_id = (msg.headers.get("message-id", ("",))[0] or f"uid-{msg.uid}").strip()
        existing = (
            await db.execute(
                select(EmailMessage).where(
                    EmailMessage.imap_account_id == account.id,
                    EmailMessage.message_id_header == message_id,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return result

        # Store the raw .eml as source of truth
        eml_sha, eml_path = store_bytes(msg.obj.as_bytes(), suffix=".eml")
        eml_doc = (
            await db.execute(select(Document).where(Document.sha256 == eml_sha))
        ).scalar_one_or_none()
        if eml_doc is None:
            eml_doc = Document(
                sha256=eml_sha, storage_path=eml_path, mime="message/rfc822",
                size=len(msg.obj.as_bytes()), original_filename=f"{msg.uid}.eml",
            )
            db.add(eml_doc)
            await db.flush()

        from_addr = (msg.from_ or "").lower()
        trust, _auto_approve = await _sender_trust(db, from_addr)
        flags = _auth_flags(msg)
        if trust == SenderTrust.blocklist:
            flags.append("sender_blocklisted")
        elif trust == SenderTrust.unknown:
            flags.append("new_sender")

        pdfs, zip_flags = _extract_pdfs(msg)
        flags += zip_flags

        status = EmailStatus.processed
        if not pdfs:
            body = (msg.text or "") + (msg.html or "")
            if LINK_HINTS.search(body):
                # Never auto-follow links: flag for human review with the email kept
                flags.append("download_link_only")
                status = EmailStatus.needs_review
                result["review"] += 1
            else:
                status = EmailStatus.ignored

        email_row = EmailMessage(
            imap_account_id=account.id, message_id_header=message_id, uid=int(msg.uid or 0),
            folder=account.folder_inbox, from_addr=from_addr, subject=msg.subject,
            received_at=msg.date.replace(tzinfo=None) if msg.date else None,
            auth_results="\n".join(msg.headers.get("authentication-results", ())) or None,
            eml_document_id=eml_doc.id, status=status,
        )
        db.add(email_row)
        await db.flush()

        if trust != SenderTrust.blocklist:
            for filename, payload in pdfs:
                doc, is_new = await ingest_document(
                    db, payload, filename, source=ExpenseDocSource.email,
                    email_message_id=email_row.id, review_flags=flags or None,
                )
                if is_new:
                    await queue.enqueue_job("extract_expense_document", str(doc.id))
                    result["pdfs"] += 1
        await db.commit()
    return result


async def poll_all_accounts() -> str:
    """Entry point called from the arq cron.

    Runs without a request, so nothing sets the tenant ContextVar: accounts of
    every organization are listed untenanted, then each one is polled inside
    tenant_context(account.organization_id) so email messages, documents and
    expense documents land in the account's organization."""
    async with async_session() as db:
        with untenanted():
            accounts = (
                await db.execute(select(ImapAccount).where(ImapAccount.active.is_(True)))
            ).scalars().all()
        account_refs = [(a.id, a.organization_id) for a in accounts]
    totals = {"seen": 0, "pdfs": 0, "review": 0, "errors": 0, "skipped": 0}
    for account_id, org_id in account_refs:
        try:
            with tenant_context(org_id):
                counters = await process_account(account_id)
            for key in totals:
                totals[key] += counters[key]
        except Exception as exc:
            log.error("mail.account_failed", account_id=str(account_id), error=str(exc))
            totals["errors"] += 1
    return f"mail poll: {totals}"
