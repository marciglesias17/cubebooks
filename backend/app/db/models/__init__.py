"""Import every model so Base.metadata is complete for Alembic/create_all."""

from app.db.models.accounting import (
    AccountKind,
    ChartAccount,
    JournalEntry,
    JournalLine,
    JournalSource,
)
from app.db.models.ai import AIJob, AIJobKind, AIJobStatus
from app.db.models.banking import (
    BankAccount,
    BankAccountKind,
    BankTransaction,
    CategoryRule,
    ImportBatch,
    ImportProfile,
    TxSourceFormat,
    TxStatus,
)
from app.db.models.catalog import (
    Category,
    CategoryKind,
    NumberSeries,
    SeriesDocType,
    Tax,
    TaxKind,
)
from app.db.models.contacts import Contact, ContactKind
from app.db.models.contracts import (
    Contract,
    ContractEmail,
    ContractEmailKind,
    ContractEmailStatus,
    ContractEvent,
    ContractEventKind,
    ContractField,
    ContractSigner,
    ContractStatus,
    FieldKind,
    SignatureKind,
    SignerStatus,
)
from app.db.models.documents import AuditLog, Document
from app.db.models.expenses import (
    Expense,
    ExpenseDocSource,
    ExpenseDocStatus,
    ExpenseDocument,
    ExpenseLine,
    ExpenseStatus,
)
from app.db.models.invoicing import (
    Invoice,
    InvoiceEmail,
    InvoiceEmailStatus,
    InvoiceKind,
    InvoiceLine,
    InvoiceStatus,
)
from app.db.models.mail import EmailMessage, EmailSender, EmailStatus, SenderTrust
from app.db.models.oauth import OAuthAuthorizationRequest, OAuthClient, OAuthGrant
from app.db.models.orgs import (
    Invitation,
    InvitationStatus,
    Organization,
    OrganizationKind,
    OrganizationMember,
)
from app.db.models.paymethods import PaymentMethod, PaymentMethodKind
from app.db.models.payroll import (
    Employee,
    PayrollRun,
    PayrollRunStatus,
    Payslip,
)
from app.db.models.projects import (
    MilestoneStatus,
    Project,
    ProjectBillingMode,
    ProjectMember,
    ProjectMilestone,
    ProjectStage,
    ProjectStatus,
    ProjectTask,
    TimeEntry,
    TimeEntryStatus,
)
from app.db.models.recon import (
    MatchedBy,
    ReconAlias,
    Reconciliation,
    ReconciliationRule,
    ReconTargetType,
    WriteoffKind,
)
from app.db.models.recurring import (
    RecurringFrequency,
    RecurringInvoice,
    RecurringRun,
    RecurringRunStatus,
)
from app.db.models.services import Service
from app.db.models.settings import (
    EmailTemplate,
    EmailTemplateKind,
    FeatureFlag,
    ImapAccount,
    ImapAuthKind,
    PdfTemplate,
    Setting,
    SmtpAccount,
)
from app.db.models.tokens import UserToken, UserTokenKind
from app.db.models.totp import UserTotpRecoveryCode
from app.db.models.users import User, UserRole

__all__ = [
    "Invitation", "InvitationStatus", "Organization", "OrganizationKind", "OrganizationMember",
    "AccountKind", "ChartAccount", "JournalEntry", "JournalLine", "JournalSource",
    "AIJob", "AIJobKind", "AIJobStatus",
    "AuditLog", "BankAccount", "BankAccountKind", "BankTransaction",
    "Category", "CategoryKind", "CategoryRule", "Contact", "ContactKind", "Document",
    "Contract", "ContractEmail", "ContractEmailKind", "ContractEmailStatus",
    "ContractEvent", "ContractEventKind", "ContractField", "ContractSigner",
    "ContractStatus", "FieldKind", "SignatureKind", "SignerStatus",
    "EmailMessage", "EmailSender", "EmailStatus", "EmailTemplate", "EmailTemplateKind",
    "Expense", "ExpenseDocSource", "ExpenseDocStatus", "ExpenseDocument",
    "ExpenseLine", "ExpenseStatus", "FeatureFlag", "ImapAccount", "ImapAuthKind",
    "ImportBatch", "ImportProfile", "Invoice", "InvoiceEmail", "InvoiceEmailStatus",
    "InvoiceKind", "InvoiceLine", "InvoiceStatus", "MatchedBy", "MilestoneStatus",
    "NumberSeries",
    "OAuthAuthorizationRequest", "OAuthClient", "OAuthGrant",
    "PaymentMethod", "PaymentMethodKind",
    "PdfTemplate", "PayrollRun", "PayrollRunStatus", "Payslip", "Employee",
    "Project", "ProjectBillingMode", "ProjectMember", "ProjectMilestone",
    "ProjectStage", "ProjectStatus", "ProjectTask",
    "TimeEntry", "TimeEntryStatus",
    "ReconAlias", "Reconciliation", "ReconciliationRule", "ReconTargetType",
    "RecurringFrequency", "RecurringInvoice", "RecurringRun", "RecurringRunStatus",
    "SenderTrust", "SeriesDocType", "Service", "Setting", "SmtpAccount", "Tax", "TaxKind",
    "TxSourceFormat", "TxStatus", "User", "UserRole", "UserToken", "UserTokenKind",
    "UserTotpRecoveryCode", "WriteoffKind",
]
