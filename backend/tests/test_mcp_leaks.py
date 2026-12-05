"""What the tools are allowed to put in a model's context.

Two guards, aimed at two failure modes that both shipped for real.

`test_field_allowlists_name_real_fields` catches the typo. Every tool that
projects does it against a tuple of names, and nothing checked those names
against the schema they project from: `_TX_FIELDS` asked for `counterparty`
while `TxOut` has `counterparty_name`, so every bank movement reached the model
with no counterparty and nobody noticed, because `project` omits what it cannot
find. That direction is merely useless. The symmetric typo — a name that lands on
a *sensitive* field — is a silent leak, and the same absence of checking would
have hidden it just as well.

`test_no_tool_leaks_a_capability_or_a_bank_account` catches the leak directly, by
calling the read tools and walking their real output. It asserts on the shape
that actually burned us: not a top-level column with an obvious name, but
`supplier_iban` nested inside an opaque JSON column, where `scrub`'s key-name
pass cannot see it.

Why a denylist here when the fix everywhere else is an allowlist: as a *test* a
denylist is the right tool. It states "these names must never appear in any read
tool's output", which is exactly the invariant, and it fails on a tool added next
year that nobody thought to project. (`instructions` is on it because on a read
path it means the payment method's bank details. The confirmation previews in
`confirm.issue` also use that key, but no write tool is called here.)

Isolated in fiscal year 2085 with its own series prefix, per the suite's
shared-database convention.
"""

import json
import os
import uuid
from datetime import date, datetime
from decimal import Decimal

import pytest

from app.db.base import new_uuid
from app.db.models.contacts import Contact
from app.db.models.expenses import ExpenseDocSource, ExpenseDocStatus
from app.db.models.invoicing import Invoice, InvoiceEmail, InvoiceLine
from app.db.models.paymethods import PaymentMethod
from app.db.models.payroll import Employee
from app.db.models.projects import (
    Project,
    ProjectStage,
    ProjectTask,
    TimeEntry,
    TimeEntryStatus,
)
from app.mcp import fields as mcp_fields
from app.mcp.tools import banking, contacts, expenses, sales
from app.mcp.tools import projects as mcp_projects
from app.modules.ai.extractor import InvoiceExtraction
from app.modules.banking.router import TxOut
from app.modules.expenses.router import ExpenseDocOut, ExpenseOut
from app.modules.projects.router import MemberOut, ProjectDetailOut, StageOut, TaskOut
from app.modules.projects.time import TimeEntryOut

DEV_TOKEN = "test-mcp-dev-token-please-do-not-use-in-prod"
os.environ["CUBEBOOKS_MCP_DEV_TOKEN"] = DEV_TOKEN

MCP_URL = "/api/mcp"
AUTH = {"Authorization": f"Bearer {DEV_TOKEN}"}

SHARE_CANARY = "shr_LEAK_CANARY_5f3a"
TRACK_CANARY = "trk_LEAK_CANARY_5f3a"
SUPPLIER_IBAN_CANARY = "AD9900012030200359100999"
CONTACT_IBAN_CANARY = "AD1200012030200359100100"
INSTRUCTIONS_CANARY = "IBAN AD12 0001 2030 2003 5910 0100 / BIC CRDAADAD"
TX_IBAN_CANARY = "AD5500012030200359100555"


def _call(client, name, arguments=None):
    """Return `(parsed payload, raw text)` for a tool call.

    The parse matters. A tool result travels as a JSON *string* inside
    `content[0].text`, so walking the JSON-RPC envelope never descends into the
    tool's own keys — an earlier version of this file asserted over the envelope
    and its key check could not have fired for any leak at all. Only the
    substring canaries were doing the work. Parse first, then both checks are
    real.
    """
    response = client.post(
        MCP_URL,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        },
        headers=AUTH,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert "error" not in body, body["error"]
    result = body["result"]
    assert not result.get("isError"), result["content"][0]["text"]
    text = result["content"][0]["text"]
    return json.loads(text), text


# ---------------------------------------------------------------- allowlists


def _model_field_names(model) -> set[str]:
    """Column names plus relationship names for an ORM class."""
    return {c.key for c in model.__table__.columns} | set(model.__mapper__.relationships.keys())


# Every allowlist in the tool layer, paired with what it projects from. A tuple
# added without a line here is the gap this file exists to close, so the coverage
# test below fails if one goes unlisted.
ALLOWLISTS = [
    ("fields.DOCUMENT_FIELDS", mcp_fields.DOCUMENT_FIELDS, _model_field_names(Invoice)),
    (
        "fields.DOCUMENT_LINE_FIELDS",
        mcp_fields.DOCUMENT_LINE_FIELDS,
        _model_field_names(InvoiceLine),
    ),
    ("sales._EMAIL_FIELDS", sales._EMAIL_FIELDS, _model_field_names(InvoiceEmail)),
    ("banking._TX_FIELDS", banking._TX_FIELDS, set(TxOut.model_fields)),
    ("expenses._EXPENSE_FIELDS", expenses._EXPENSE_FIELDS, set(ExpenseOut.model_fields)),
    ("expenses._DOC_FIELDS", expenses._DOC_FIELDS, set(ExpenseDocOut.model_fields)),
    (
        "expenses._EXTRACTION_FIELDS",
        expenses._EXTRACTION_FIELDS,
        set(InvoiceExtraction.model_fields),
    ),
    (
        "contacts._PAYMENT_METHOD_FIELDS",
        contacts._PAYMENT_METHOD_FIELDS,
        _model_field_names(PaymentMethod),
    ),
    ("contacts._CONTACT_FIELDS", contacts._CONTACT_FIELDS, _model_field_names(Contact)),
    (
        "projects._PROJECT_FIELDS",
        mcp_projects._PROJECT_FIELDS,
        set(ProjectDetailOut.model_fields),
    ),
    ("projects._TASK_FIELDS", mcp_projects._TASK_FIELDS, set(TaskOut.model_fields)),
    (
        "projects._TIME_ENTRY_FIELDS",
        mcp_projects._TIME_ENTRY_FIELDS,
        set(TimeEntryOut.model_fields),
    ),
    ("projects._MEMBER_FIELDS", mcp_projects._MEMBER_FIELDS, set(MemberOut.model_fields)),
    ("projects._STAGE_FIELDS", mcp_projects._STAGE_FIELDS, set(StageOut.model_fields)),
]


@pytest.mark.parametrize(
    "label,declared,available", ALLOWLISTS, ids=[a[0] for a in ALLOWLISTS]
)
def test_field_allowlists_name_real_fields(label, declared, available):
    unknown = sorted(set(declared) - available)
    assert not unknown, (
        f"{label} names fields that do not exist: {unknown}. "
        "`project` omits silently, so this ships either as data the tool promised "
        "and never returns, or — with an unlucky typo — as a field nobody vetted."
    )


def test_every_tool_allowlist_is_covered_by_this_test():
    """A tuple of field names that nobody checks is how the last one got through."""
    checked = {label.split(".", 1)[1] for label, _, _ in ALLOWLISTS}
    modules = {
        "fields": mcp_fields,
        "sales": sales,
        "banking": banking,
        "expenses": expenses,
        "contacts": contacts,
        "projects": mcp_projects,
    }
    missing = [
        f"{mod_name}.{attr}"
        for mod_name, module in modules.items()
        for attr in dir(module)
        if attr.endswith("_FIELDS")
        and attr not in checked
        # `_LIST_FIELDS` project from computed query results (contact_name,
        # effective_status), not from a declared schema, so there is nothing to
        # check them against; the output test below covers them instead.
        and not attr.endswith("_LIST_FIELDS")
    ]
    assert not missing, f"allowlists with no schema check: {sorted(missing)}"


# ------------------------------------------------------------------- output

FORBIDDEN_KEYS = {
    "share_token",
    "track_token",
    "iban",
    "supplier_iban",
    "counterparty_iban",
    "bic",
    "swift",
    "instructions",
    "password_hash",
    "totp_secret",
}

CANARIES = {
    SHARE_CANARY: "share token (public, unauthenticated document access)",
    TRACK_CANARY: "open-tracking token (forgeable read receipts)",
    SUPPLIER_IBAN_CANARY: "supplier IBAN from an unreviewed AI extraction",
    CONTACT_IBAN_CANARY: "contact IBAN",
    INSTRUCTIONS_CANARY: "company bank details inside payment instructions",
    TX_IBAN_CANARY: "counterparty IBAN of a bank movement",
}


def _walk_keys(node, path="$"):
    """Every (key, path) pair in a nested structure, including inside JSON columns."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield key, f"{path}.{key}"
            yield from _walk_keys(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _walk_keys(value, f"{path}[{index}]")


_SEEDED: dict = {}


async def _seed() -> dict:
    """Rows carrying every sensitive value, written directly because none of
    these fields is settable over the API: `share_token` appears when a share
    link is created, `track_token` when an email is actually sent, and
    `ai_extraction` is written by the worker.

    Seeding matters more than it looks. An earlier regression test of mine seeded
    nothing, and a list tool over an empty table never enters its loop — so it
    passed against code that leaked, twice.
    """
    from app.db.models.banking import BankAccount, BankTransaction, TxSourceFormat
    from app.db.models.documents import Document
    from app.db.models.expenses import ExpenseDocument
    from app.db.models.invoicing import InvoiceKind, InvoiceStatus
    from app.db.session import async_session

    # Seeded once for the file: `share_token` and `track_token` are UNIQUE, so a
    # second insert of the same canary would collide.
    if _SEEDED:
        return _SEEDED

    async with async_session() as db:
        contact = Contact(
            id=new_uuid(),
            kind="customer",
            legal_name="Cliente Fuga 2085 SL",
            iban=CONTACT_IBAN_CANARY,
        )
        db.add(contact)
        await db.flush()

        invoice = Invoice(
            id=new_uuid(),
            kind=InvoiceKind.invoice,
            contact_id=contact.id,
            status=InvoiceStatus.draft,
            issue_date=date(2085, 3, 1),
            currency="EUR",
            subtotal=Decimal("100.00"),
            tax_total=Decimal("4.50"),
            total=Decimal("104.50"),
            share_token=SHARE_CANARY,
        )
        invoice.lines.append(
            InvoiceLine(
                id=new_uuid(),
                position=0,
                description="Servicio de fuga 2085",
                qty=Decimal("1"),
                unit_price=Decimal("100"),
                line_subtotal=Decimal("100.00"),
                line_tax=Decimal("4.50"),
                line_total=Decimal("104.50"),
            )
        )
        db.add(invoice)
        await db.flush()

        db.add(
            InvoiceEmail(
                id=new_uuid(),
                invoice_id=invoice.id,
                to_addr="cliente@example.com",
                subject="Su factura 2085",
                sent_at=datetime(2085, 3, 2),
                track_token=TRACK_CANARY,
                error="SMTP 535 auth failed for smtp-prod@example.com",
            )
        )
        db.add(
            PaymentMethod(
                id=new_uuid(),
                name="Transferencia fuga 2085",
                kind="transfer",
                instructions=INSTRUCTIONS_CANARY,
            )
        )

        document = Document(
            id=new_uuid(),
            sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            storage_path="test/leaks-2085.pdf",
            mime="application/pdf",
            size=1024,
        )
        db.add(document)
        await db.flush()
        db.add(
            ExpenseDocument(
                id=new_uuid(),
                source=ExpenseDocSource.upload,
                document_id=document.id,
                received_at=datetime(2085, 3, 3),
                status=ExpenseDocStatus.pending_review,
                ai_confidence=0.9,
                ai_extraction={
                    "is_invoice": True,
                    "supplier_name": "Proveedor Fuga SA",
                    "supplier_iban": SUPPLIER_IBAN_CANARY,
                    "supplier_email": "billing@proveedor.example",
                    "total": 1210.0,
                },
            )
        )

        # A second document in another state, so "the tray defaults to pending"
        # is testable. Without it the only row is the pending one and an
        # unfiltered query returns the same set — the assertion passes against
        # code that does not filter at all.
        approved_doc = Document(
            id=new_uuid(),
            sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            storage_path="test/leaks-2085-approved.pdf",
            mime="application/pdf",
            size=2048,
        )
        db.add(approved_doc)
        await db.flush()
        db.add(
            ExpenseDocument(
                id=new_uuid(),
                source=ExpenseDocSource.migration,
                document_id=approved_doc.id,
                received_at=datetime(2085, 3, 5),
                status=ExpenseDocStatus.approved,
                review_flags=["backfilled_migration"],
            )
        )

        account = BankAccount(id=new_uuid(), name="Cuenta fuga 2085", currency="EUR")
        db.add(account)
        await db.flush()
        db.add(
            BankTransaction(
                id=new_uuid(),
                bank_account_id=account.id,
                booking_date=date(2085, 3, 4),
                amount=Decimal("-1210.00"),
                currency="EUR",
                counterparty_name="PROVEEDOR FUGA SA",
                counterparty_iban=TX_IBAN_CANARY,
                description="TRANSFERENCIA 2085",
                dedupe_hash=uuid.uuid4().hex,
                source_format=TxSourceFormat.manual,
            )
        )
        # A project for the customer that carries the canary IBAN, with an hour
        # logged and approved: a list tool over an empty table never enters its
        # loop, so without rows the project tools would "pass" untested.
        # Inactive on purpose: a payroll run makes one payslip per *active*
        # employee, and test_payroll asserts those counts on the shared database.
        # The tools only need the row to exist to resolve employee_name.
        employee = Employee(id=new_uuid(), name="Empleado fuga 2085", active=False,
                            gross_monthly=Decimal("3000.00"), iban=CONTACT_IBAN_CANARY)
        db.add(employee)
        project_row = Project(id=new_uuid(), name="Proyecto fuga 2085",
                              contact_id=contact.id, hourly_rate=Decimal("90.0000"))
        db.add(project_row)
        await db.flush()
        stage = ProjectStage(id=new_uuid(), project_id=project_row.id,
                             name="Hecho", position=0, is_done=True)
        db.add(stage)
        await db.flush()
        task = ProjectTask(id=new_uuid(), project_id=project_row.id, stage_id=stage.id,
                           name="Tarea fuga 2085")
        db.add(task)
        await db.flush()
        db.add(
            TimeEntry(
                id=new_uuid(), project_id=project_row.id, task_id=task.id,
                employee_id=employee.id, entry_date=date(2085, 3, 6), minutes=60,
                description="Hora fuga 2085", billable=True,
                status=TimeEntryStatus.approved,
                hourly_rate=Decimal("90.0000"), hourly_cost=Decimal("22.0000"),
            )
        )
        await db.commit()
        _SEEDED.update({
            "invoice_id": str(invoice.id),
            "account_id": str(account.id),
            "project_id": str(project_row.id),
        })
        return _SEEDED


async def test_no_tool_leaks_a_capability_or_a_bank_account(client, admin):
    seeded = await _seed()
    calls = [
        ("cubebooks_invoice_get", {"invoice_id": seeded["invoice_id"]}),
        ("cubebooks_invoice_emails", {"invoice_id": seeded["invoice_id"]}),
        ("cubebooks_invoices_list", {}),
        ("cubebooks_contacts_list", {}),
        ("cubebooks_catalog_list", {"kind": "payment_methods"}),
        ("cubebooks_expense_documents_pending", {}),
        ("cubebooks_bank_transactions_list", {"account_id": seeded["account_id"]}),
        ("cubebooks_finance_overview", {}),
        # Projects: the seeded contact carries the canary IBAN, and a project
        # names its customer, so these walk the same minefield as the rest.
        ("cubebooks_projects_list", {}),
        ("cubebooks_projects_overview", {}),
        ("cubebooks_project_get", {"project_id": seeded["project_id"], "include_tasks": True}),
        ("cubebooks_project_profitability", {"project_id": seeded["project_id"]}),
        ("cubebooks_project_time_entries", {"project_id": seeded["project_id"]}),
        ("cubebooks_project_billable", {"project_id": seeded["project_id"]}),
    ]
    for name, arguments in calls:
        payload, text = _call(client, name, arguments)
        for key, path in _walk_keys(payload):
            assert key not in FORBIDDEN_KEYS, f"{name} leaked key {key!r} at {path}"
        # Belt and braces: the values must not appear under *any* key, including
        # one renamed on the way out or embedded in free text.
        for canary, what in CANARIES.items():
            assert canary not in text, f"{name} leaked the {what}"


async def test_invoice_get_returns_its_lines(client, admin):
    """`include_lines` was dead code: it popped a key `as_dict` never produced, so
    the model got a total with no breakdown and no sign anything was missing."""
    seeded = await _seed()
    _, with_lines = _call(client, "cubebooks_invoice_get", {"invoice_id": seeded["invoice_id"]})
    assert "Servicio de fuga 2085" in with_lines, "the breakdown never reached the model"

    _, without = _call(
        client,
        "cubebooks_invoice_get",
        {"invoice_id": seeded["invoice_id"], "include_lines": False},
    )
    assert "Servicio de fuga 2085" not in without, "include_lines=False did not drop them"


async def test_the_document_tray_defaults_to_what_is_pending(client, admin):
    """The tool answers "do I have anything to review?". Defaulting to no filter
    returned the whole history — in production 414 rows, nearly all approved
    migration backfills — so the few genuinely pending ones fell past the
    truncation limit and the model saw only noise."""
    await _seed()  # the seeded document is pending_review
    default, _text = _call(client, "cubebooks_expense_documents_pending", {})
    statuses = {item["status"] for item in default if isinstance(item, dict)}
    assert statuses <= {"pending_review"}, f"the tray returned {statuses - {'pending_review'}}"

    approved, _text = _call(
        client, "cubebooks_expense_documents_pending", {"status": "approved"}
    )
    assert all(item["status"] == "approved" for item in approved), "explicit status ignored"


async def test_bank_movements_carry_their_counterparty(client, admin):
    """The other half of the `counterparty`/`counterparty_name` typo: the field
    has to actually arrive, or the tool cannot answer who was paid."""
    seeded = await _seed()
    _, text = _call(
        client, "cubebooks_bank_transactions_list", {"account_id": seeded["account_id"]}
    )
    assert "PROVEEDOR FUGA SA" in text, "the counterparty is still being dropped"
