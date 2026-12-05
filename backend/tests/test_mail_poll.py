"""IMAP poller: reads mail without touching the mailbox and keeps a UID cursor.

The IMAP server is a fake that understands the three searches the worker sends
(SINCE date, UID n:*, UID list) and fails the test on anything that would
change the mailbox (move, flag, delete, mark as seen). Everything runs in its
own organization so the expense documents it creates stay out of the tests that
count the bootstrap organization's tray.
"""

import re
import uuid
from datetime import date, datetime, timedelta
from email.message import EmailMessage as RawEmail

import pytest
from imap_tools import MailMessage
from sqlalchemy import select

import app.workers.mail as mail_worker
from app.core.crypto import encrypt_secret
from app.db.models.expenses import ExpenseDocument
from app.db.models.mail import EmailMessage, EmailStatus
from app.db.models.orgs import Organization
from app.db.models.settings import ImapAccount
from app.db.session import async_session
from app.db.tenancy import tenant_context

ORG_NAME = "Mail Poll Test Org"
TODAY = date.today()


def _raw(subject: str, *, received: date, pdf: bytes | None = None) -> bytes:
    msg = RawEmail()
    msg["From"] = "billing@supplier.example"
    msg["To"] = "mark@example.com"
    msg["Subject"] = subject
    msg["Message-ID"] = f"<{uuid.uuid4()}@supplier.example>"
    msg["Date"] = datetime.combine(received, datetime.min.time()).strftime(
        "%a, %d %b %Y %H:%M:%S +0000"
    )
    msg.set_content("Adjuntamos la factura.")
    if pdf is not None:
        msg.add_attachment(pdf, maintype="application", subtype="pdf", filename=f"{subject}.pdf")
    return msg.as_bytes()


class FakeImap:
    """Inbox with numbered messages; records every fetch."""

    def __init__(self, validity: int = 1):
        self.validity = validity
        self.messages: dict[int, tuple[date, bytes]] = {}
        self.next_uid = 1
        self.fetched: list[list[int]] = []

    def add(self, raw: bytes, received: date) -> int:
        uid = self.next_uid
        self.messages[uid] = (received, raw)
        self.next_uid += 1
        return uid

    # -- MailBox API used by the worker --------------------------------------
    def __call__(self, host, port):
        return self

    def login(self, username, password, initial_folder="INBOX"):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    @property
    def folder(self):
        fake = self

        class _Folder:
            def status(self, folder, options):
                return {"UIDVALIDITY": fake.validity, "UIDNEXT": fake.next_uid}

        return _Folder()

    def uids(self, criteria):
        text = str(criteria)
        if match := re.search(r"SINCE (\S+)\)", text):
            since = datetime.strptime(match.group(1), "%d-%b-%Y").date()
            return [str(u) for u, (d, _) in sorted(self.messages.items()) if d >= since]
        if match := re.search(r"UID (\d+):\*", text):
            start = int(match.group(1))
            found = [u for u in sorted(self.messages) if u >= start]
            # Real IMAP: "n:*" always includes the newest message.
            if not found and self.messages:
                found = [max(self.messages)]
            return [str(u) for u in found]
        raise AssertionError(f"unexpected search {text}")

    def fetch(self, criteria, mark_seen=True, bulk=False, **kwargs):
        assert mark_seen is False, "the poller must not mark mail as read"
        match = re.fullmatch(r"\(UID ([\d,]+)\)", str(criteria))
        assert match, f"unexpected fetch {criteria}"
        uids = [int(u) for u in match.group(1).split(",")]
        self.fetched.append(uids)
        for uid in uids:
            raw = self.messages[uid][1]
            yield MailMessage([(f"1 (UID {uid} RFC822 {{{len(raw)}}}".encode(), raw)])

    def _forbidden(self, *args, **kwargs):
        raise AssertionError("the poller must not modify the mailbox")

    move = copy = flag = delete = append = _forbidden


class _Queue:
    def __init__(self):
        self.jobs = []

    async def enqueue_job(self, name, *args):
        self.jobs.append((name, args))


@pytest.fixture()
async def mailbox_setup(client, admin, monkeypatch):
    async with async_session() as db:
        org = (await db.execute(
            select(Organization).where(Organization.name == ORG_NAME)
        )).scalars().first()
        if org is None:
            org = Organization(name=ORG_NAME)
            db.add(org)
            await db.commit()
        org_id = org.id

    with tenant_context(org_id):
        async with async_session() as db:
            account = ImapAccount(
                name=f"poll-{uuid.uuid4().hex[:6]}", host="imap.example", username="mark",
                secret_encrypted=encrypt_secret("x"), folder_inbox="INBOX",
            )
            db.add(account)
            await db.commit()
            account_id = account.id

    fake = FakeImap()
    queue = _Queue()

    async def _create_pool(*args, **kwargs):
        return queue

    monkeypatch.setattr(mail_worker, "MailBox", fake)
    monkeypatch.setattr(mail_worker, "create_pool", _create_pool)
    yield org_id, account_id, fake, queue


async def _poll(org_id, account_id):
    with tenant_context(org_id):
        return await mail_worker.process_account(account_id)


async def _account(org_id, account_id) -> ImapAccount:
    with tenant_context(org_id):
        async with async_session() as db:
            return await db.get(ImapAccount, account_id)


async def test_first_poll_reads_recent_mail_and_leaves_the_mailbox_alone(mailbox_setup):
    org_id, account_id, fake, queue = mailbox_setup
    sixty_days_ago = TODAY - timedelta(days=60)
    yesterday = TODAY - timedelta(days=1)
    old = fake.add(_raw("old", received=sixty_days_ago, pdf=b"%PDF-old"), sixty_days_ago)
    recent = fake.add(_raw("recent", received=yesterday, pdf=b"%PDF-recent-1"), yesterday)
    plain = fake.add(_raw("hello", received=TODAY), TODAY)

    counters = await _poll(org_id, account_id)

    assert counters == {"seen": 2, "pdfs": 1, "review": 0, "errors": 0, "skipped": 0}
    assert fake.fetched == [[recent, plain]]  # the 60-day-old message is outside the window
    assert old not in fake.fetched[0]
    assert [name for name, _ in queue.jobs] == ["extract_expense_document"]
    account = await _account(org_id, account_id)
    assert (account.last_uid, account.uid_validity) == (plain, 1)

    with tenant_context(org_id):
        async with async_session() as db:
            rows = (await db.execute(
                select(EmailMessage).where(EmailMessage.imap_account_id == account_id)
            )).scalars().all()
            assert sorted(r.status for r in rows) == sorted([EmailStatus.processed, EmailStatus.ignored])
            docs = (await db.execute(
                select(ExpenseDocument).where(
                    ExpenseDocument.email_message_id.in_([r.id for r in rows])
                )
            )).scalars().all()
            assert len(docs) == 1


async def test_later_polls_only_fetch_new_mail(mailbox_setup):
    org_id, account_id, fake, _ = mailbox_setup
    fake.add(_raw("a", received=TODAY), TODAY)
    await _poll(org_id, account_id)
    fake.fetched.clear()

    # Nothing new: the search still returns the newest message, but it is not fetched.
    assert (await _poll(org_id, account_id))["seen"] == 0
    assert fake.fetched == []

    new = fake.add(_raw("b", received=TODAY, pdf=b"%PDF-later-2"), TODAY)
    counters = await _poll(org_id, account_id)
    assert counters["seen"] == 1 and counters["pdfs"] == 1
    assert fake.fetched == [[new]]
    assert (await _account(org_id, account_id)).last_uid == new


async def test_a_failing_message_is_retried_on_the_next_poll(mailbox_setup, monkeypatch):
    org_id, account_id, fake, _ = mailbox_setup
    first = fake.add(_raw("first", received=TODAY), TODAY)
    await _poll(org_id, account_id)

    broken = fake.add(_raw("broken", received=TODAY, pdf=b"%PDF-retry-3"), TODAY)
    after = fake.add(_raw("after", received=TODAY), TODAY)
    real = mail_worker._process_message

    async def _boom(account, msg, queue):
        raise RuntimeError("storage down")

    monkeypatch.setattr(mail_worker, "_process_message", _boom)
    counters = await _poll(org_id, account_id)
    assert counters["errors"] == 1 and counters["seen"] == 1
    assert (await _account(org_id, account_id)).last_uid == first  # not past the failure

    monkeypatch.setattr(mail_worker, "_process_message", real)
    fake.fetched.clear()
    counters = await _poll(org_id, account_id)
    assert fake.fetched == [[broken, after]]
    assert counters["pdfs"] == 1 and counters["errors"] == 0
    assert (await _account(org_id, account_id)).last_uid == after


async def test_a_new_uidvalidity_rebuilds_the_cursor(mailbox_setup):
    org_id, account_id, fake, _ = mailbox_setup
    fake.add(_raw("a", received=TODAY), TODAY)
    await _poll(org_id, account_id)

    # The server renumbered the folder: UIDs restart, the old cursor is meaningless.
    renumbered = FakeImap(validity=2)
    renumbered.add(_raw("x", received=TODAY - timedelta(days=30)), TODAY - timedelta(days=30))
    recent = renumbered.add(_raw("y", received=TODAY), TODAY)
    mail_worker.MailBox = renumbered  # monkeypatch restores the original afterwards

    counters = await _poll(org_id, account_id)
    assert renumbered.fetched == [[recent]]
    assert counters["seen"] == 1
    account = await _account(org_id, account_id)
    assert (account.last_uid, account.uid_validity) == (recent, 2)


async def test_empty_window_still_sets_the_cursor(mailbox_setup):
    org_id, account_id, fake, _ = mailbox_setup
    fake.add(_raw("ancient", received=TODAY - timedelta(days=90)), TODAY - timedelta(days=90))

    assert (await _poll(org_id, account_id))["seen"] == 0
    assert fake.fetched == []
    # Below UIDNEXT, so the next poll does not walk the whole folder.
    assert (await _account(org_id, account_id)).last_uid == 1


async def test_editing_the_mailbox_resets_the_cursor(client, admin):
    rows = client.get("/api/settings/imap").json()
    body = {"name": "Facturas", "host": "imap.example", "username": "facturas@example.com",
            "secret": "s3cret", "folder_inbox": "INBOX", "invoice_aliases": []}
    if rows:
        account_id = rows[0]["id"]
        assert client.put(f"/api/settings/imap/{account_id}", json=body).status_code == 200
    else:
        response = client.post("/api/settings/imap", json=body)
        assert response.status_code == 201, response.text
        account_id = response.json()["id"]
    out = client.get("/api/settings/imap").json()[0]
    assert "folder_done" not in out and "folder_error" not in out

    async with async_session() as db:
        account = await db.get(ImapAccount, uuid.UUID(account_id))
        account.last_uid, account.uid_validity = 500, 7
        await db.commit()

    # Same mailbox and folder: the cursor survives a save.
    assert client.put(f"/api/settings/imap/{account_id}", json={**body, "name": "Otro"}).status_code == 200
    async with async_session() as db:
        account = await db.get(ImapAccount, uuid.UUID(account_id))
        assert (account.last_uid, account.uid_validity) == (500, 7)

    # Another folder: it is rebuilt on the next poll.
    assert client.put(
        f"/api/settings/imap/{account_id}", json={**body, "folder_inbox": "Facturas"}
    ).status_code == 200
    async with async_session() as db:
        account = await db.get(ImapAccount, uuid.UUID(account_id))
        assert (account.last_uid, account.uid_validity) == (None, None)
        account.active = False  # nothing else in the suite should ever poll it
        await db.commit()
