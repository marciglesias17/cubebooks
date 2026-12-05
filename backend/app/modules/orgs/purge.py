"""Organization deletion: purge every tenant-scoped row of one organization.

Bulk DELETEs run in FK-safe order (children before parents); self-referential
FKs (invoice rectifications/quote links, journal reversals) are nulled first.
The tenancy listener only filters SELECTs, so every statement here scopes by
organization_id explicitly. Stored binaries are content-addressed and may be
shared across organizations, so blob files stay on disk (only metadata rows
are removed).
"""

import uuid

from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.accounting import ChartAccount, JournalEntry, JournalLine
from app.db.models.ai import AIJob
from app.db.models.banking import BankAccount, BankTransaction, ImportBatch, ImportProfile
from app.db.models.catalog import Category, NumberSeries, Tax
from app.db.models.contacts import Contact
from app.db.models.documents import AuditLog, Document
from app.db.models.expenses import Expense, ExpenseDocument, ExpenseLine
from app.db.models.invoicing import Invoice, InvoiceEmail, InvoiceLine
from app.db.models.mail import EmailMessage, EmailSender
from app.db.models.orgs import Invitation, Organization, OrganizationMember
from app.db.models.paymethods import PaymentMethod
from app.db.models.payroll import Employee, PayrollRun, Payslip
from app.db.models.recon import Reconciliation, ReconciliationRule
from app.db.models.recurring import RecurringInvoice, RecurringRun
from app.db.models.services import Service
from app.db.models.settings import (
    EmailTemplate,
    FeatureFlag,
    ImapAccount,
    PdfTemplate,
    Setting,
    SmtpAccount,
)
from app.db.models.users import User

# Children before parents. Order matters — review when adding tables.
PURGE_ORDER = [
    Reconciliation, ReconciliationRule,
    JournalLine, JournalEntry,
    InvoiceEmail, InvoiceLine,
    RecurringRun, RecurringInvoice,
    Invoice,
    ExpenseLine, Expense, ExpenseDocument,
    Payslip, PayrollRun, Employee,
    BankTransaction, ImportBatch, BankAccount, ImportProfile,
    EmailMessage, EmailSender,
    AIJob, Service, Contact, Document,
    Tax, Category, NumberSeries, PaymentMethod, ChartAccount,
    Setting, FeatureFlag, SmtpAccount, ImapAccount, PdfTemplate, EmailTemplate,
    AuditLog,
]


async def purge_organization(db: AsyncSession, org_id: uuid.UUID) -> None:
    """Delete the organization and all its data. Caller commits."""
    # Break self-referential FKs so bulk deletes cannot trip on row order
    await db.execute(
        update(Invoice).where(Invoice.organization_id == org_id)
        .values(rectifies_invoice_id=None, source_quote_id=None)
    )
    await db.execute(
        update(JournalEntry).where(JournalEntry.organization_id == org_id)
        .values(reverses_entry_id=None)
    )

    for model in PURGE_ORDER:
        await db.execute(delete(model).where(model.organization_id == org_id))

    # Users pointing at the deleted org fall back to their first remaining
    # membership on the next request (get_current_user heals the pointer).
    await db.execute(
        update(User).where(User.active_organization_id == org_id)
        .values(active_organization_id=None)
    )
    await db.execute(delete(Invitation).where(Invitation.organization_id == org_id))
    await db.execute(
        delete(OrganizationMember).where(OrganizationMember.organization_id == org_id)
    )
    await db.execute(delete(Organization).where(Organization.id == org_id))
