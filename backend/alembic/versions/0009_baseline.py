"""Schema baseline: replaces the original migrations 0001..0009.

Explicit DDL for every table as the 0001..0009 chain left it, so a fresh DB
comes out identical to production (already at 0009, where this runs nothing).
Later changes go in migrations 0010, 0011... (see docs/development.md).

Revision ID: 0009
Revises:
"""

import sqlalchemy as sa

from alembic import op
from app.db.base import GUID

revision = "0009"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ai_jobs",
        sa.Column(
            "kind",
            sa.Enum(
                "extract_invoice",
                "classify",
                "suggest_match",
                "enrich_description",
                name="aijobkind",
                native_enum=False,
                length=25,
            ),
            nullable=False,
        ),
        sa.Column("input_ref", sa.String(length=100), nullable=True),
        sa.Column("model", sa.String(length=50), nullable=True),
        sa.Column(
            "status",
            sa.Enum("queued", "running", "done", "failed", name="aijobstatus", native_enum=False, length=10),
            nullable=False,
        ),
        sa.Column("tokens_in", sa.Integer(), nullable=True),
        sa.Column("tokens_out", sa.Integer(), nullable=True),
        sa.Column("cost_estimate", sa.Numeric(precision=10, scale=6), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_ai_jobs_organization_id"), "ai_jobs", ["organization_id"], unique=False)
    op.create_table(
        "audit_log",
        sa.Column("organization_id", GUID(), nullable=True),
        sa.Column("user_id", GUID(), nullable=True),
        sa.Column("entity", sa.String(length=50), nullable=False),
        sa.Column("entity_id", sa.String(length=40), nullable=True),
        sa.Column("action", sa.String(length=30), nullable=False),
        sa.Column("before", sa.JSON(), nullable=True),
        sa.Column("after", sa.JSON(), nullable=True),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_audit_entity", "audit_log", ["entity"], unique=False)
    op.create_index(op.f("ix_audit_log_organization_id"), "audit_log", ["organization_id"], unique=False)
    op.create_index("ix_audit_org_created", "audit_log", ["organization_id", "created_at"], unique=False)
    op.create_table(
        "categories",
        sa.Column("parent_id", GUID(), nullable=True),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column(
            "kind",
            sa.Enum("income", "expense", name="categorykind", native_enum=False, length=10),
            nullable=False,
        ),
        sa.Column("account_code", sa.String(length=20), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["categories.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_categories_organization_id"), "categories", ["organization_id"], unique=False)
    op.create_table(
        "chart_accounts",
        sa.Column("code", sa.String(length=10), nullable=False),
        sa.Column("name", sa.String(length=150), nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "asset",
                "liability",
                "equity",
                "income",
                "expense",
                name="accountkind",
                native_enum=False,
                length=10,
            ),
            nullable=False,
        ),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "code", name="uq_chart_org_code"),
    )
    op.create_index(
        op.f("ix_chart_accounts_organization_id"), "chart_accounts", ["organization_id"], unique=False
    )
    op.create_table(
        "email_senders",
        sa.Column("pattern", sa.String(length=255), nullable=False),
        sa.Column(
            "trust",
            sa.Enum("allowlist", "blocklist", "unknown", name="sendertrust", native_enum=False, length=10),
            nullable=False,
        ),
        sa.Column("auto_approve", sa.Boolean(), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "pattern", name="uq_sender_org_pattern"),
    )
    op.create_index(
        op.f("ix_email_senders_organization_id"), "email_senders", ["organization_id"], unique=False
    )
    op.create_table(
        "email_templates",
        sa.Column(
            "kind",
            sa.Enum(
                "invoice_send",
                "invoice_reminder",
                "credit_note_send",
                "quote_send",
                "contract_sign_request",
                "contract_completed",
                "contract_declined",
                name="emailtemplatekind",
                native_enum=False,
                length=30,
            ),
            nullable=False,
        ),
        sa.Column("language", sa.String(length=5), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("body_html", sa.Text(), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_email_templates_organization_id"), "email_templates", ["organization_id"], unique=False
    )
    op.create_table(
        "feature_flags",
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("key", sa.String(length=50), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("config", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("organization_id", "key"),
    )
    op.create_table(
        "imap_accounts",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("host", sa.String(length=255), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column(
            "auth_kind",
            sa.Enum("password", "xoauth2", name="imapauthkind", native_enum=False, length=20),
            nullable=False,
        ),
        sa.Column("username", sa.String(length=255), nullable=False),
        sa.Column("secret_encrypted", sa.Text(), nullable=False),
        sa.Column("folder_inbox", sa.String(length=100), nullable=False),
        sa.Column("last_uid", sa.BigInteger(), nullable=True),
        sa.Column("uid_validity", sa.BigInteger(), nullable=True),
        sa.Column("poll_seconds", sa.Integer(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("invoice_aliases", sa.JSON(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_imap_accounts_organization_id"), "imap_accounts", ["organization_id"], unique=False
    )
    op.create_table(
        "import_profiles",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("bank_label", sa.String(length=100), nullable=True),
        sa.Column("column_mapping", sa.JSON(), nullable=False),
        sa.Column("date_format", sa.String(length=30), nullable=False),
        sa.Column("decimal_separator", sa.String(length=1), nullable=False),
        sa.Column("delimiter", sa.String(length=1), nullable=False),
        sa.Column("encoding", sa.String(length=20), nullable=False),
        sa.Column("skip_rows", sa.Integer(), nullable=False),
        sa.Column("is_builtin_seed", sa.Boolean(), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_import_profiles_organization_id"), "import_profiles", ["organization_id"], unique=False
    )
    op.create_table(
        "journal_entries",
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("entry_number", sa.Integer(), nullable=False),
        sa.Column("entry_date", sa.Date(), nullable=False),
        sa.Column("description", sa.String(length=255), nullable=False),
        sa.Column(
            "source",
            sa.Enum(
                "invoice",
                "expense",
                "reconciliation",
                "manual",
                name="journalsource",
                native_enum=False,
                length=15,
            ),
            nullable=False,
        ),
        sa.Column("source_id", GUID(), nullable=True),
        sa.Column("reverses_entry_id", GUID(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["reverses_entry_id"],
            ["journal_entries.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "year", "entry_number", name="uq_journal_year_number"),
    )
    op.create_index(
        op.f("ix_journal_entries_organization_id"), "journal_entries", ["organization_id"], unique=False
    )
    op.create_table(
        "number_series",
        sa.Column(
            "doc_type",
            sa.Enum(
                "invoice",
                "credit_note",
                "quote",
                "purchase",
                name="seriesdoctype",
                native_enum=False,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("prefix", sa.String(length=20), nullable=False),
        sa.Column("format", sa.String(length=50), nullable=False),
        sa.Column("next_number", sa.Integer(), nullable=False),
        sa.Column("year_reset", sa.Boolean(), nullable=False),
        sa.Column("current_year", sa.Integer(), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_number_series_organization_id"), "number_series", ["organization_id"], unique=False
    )
    op.create_table(
        "payment_methods",
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "transfer",
                "card",
                "direct_debit",
                "paypal",
                "cash",
                "other",
                name="paymentmethodkind",
                native_enum=False,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("instructions", sa.Text(), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "name", name="uq_payment_methods_org_name"),
    )
    op.create_index(
        op.f("ix_payment_methods_organization_id"), "payment_methods", ["organization_id"], unique=False
    )
    op.create_table(
        "pdf_templates",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("html", sa.Text(), nullable=False),
        sa.Column("css", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_pdf_templates_organization_id"), "pdf_templates", ["organization_id"], unique=False
    )
    op.create_table(
        "reconciliation_rules",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("conditions", sa.JSON(), nullable=False),
        sa.Column("actions", sa.JSON(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_reconciliation_rules_organization_id"),
        "reconciliation_rules",
        ["organization_id"],
        unique=False,
    )
    op.create_table(
        "settings",
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("key", sa.String(length=100), nullable=False),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("is_secret", sa.Boolean(), nullable=False),
        sa.Column("updated_by", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("organization_id", "key"),
    )
    op.create_table(
        "smtp_accounts",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("host", sa.String(length=255), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("use_tls", sa.Boolean(), nullable=False),
        sa.Column("username", sa.String(length=255), nullable=False),
        sa.Column("password_encrypted", sa.Text(), nullable=False),
        sa.Column("from_addr", sa.String(length=255), nullable=False),
        sa.Column("reply_to", sa.String(length=255), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_smtp_accounts_organization_id"), "smtp_accounts", ["organization_id"], unique=False
    )
    op.create_table(
        "taxes",
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("rate", sa.Numeric(precision=6, scale=3), nullable=False),
        sa.Column(
            "kind",
            sa.Enum("igi", "vat", "withholding", "other", name="taxkind", native_enum=False, length=20),
            nullable=False,
        ),
        sa.Column("valid_from", sa.Date(), nullable=True),
        sa.Column("valid_to", sa.Date(), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_taxes_organization_id"), "taxes", ["organization_id"], unique=False)
    op.create_table(
        "users",
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column(
            "role",
            sa.Enum("admin", "accountant", "readonly", name="userrole", native_enum=False, length=20),
            nullable=False,
        ),
        sa.Column("active_organization_id", GUID(), nullable=True),
        sa.Column("totp_secret", sa.String(length=64), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("is_superadmin", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("email_verified_at", sa.DateTime(), nullable=True),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email"),
    )
    op.create_table(
        "bank_accounts",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column(
            "kind",
            sa.Enum("bank", "cash", name="bankaccountkind", native_enum=False, length=10),
            nullable=False,
        ),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("iban", sa.String(length=42), nullable=True),
        sa.Column("default_import_profile_id", GUID(), nullable=True),
        sa.Column("current_balance", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column(
            "opening_balance", sa.Numeric(precision=15, scale=2), server_default="0.00", nullable=False
        ),
        sa.Column("opening_balance_date", sa.Date(), nullable=True),
        sa.Column("ledger_account_code", sa.String(length=10), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["default_import_profile_id"],
            ["import_profiles.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_bank_accounts_organization_id"), "bank_accounts", ["organization_id"], unique=False
    )
    op.create_table(
        "category_rules",
        sa.Column("pattern", sa.String(length=120), nullable=False),
        sa.Column("category_id", GUID(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("hits", sa.Integer(), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "pattern", name="uq_catrule_pattern"),
    )
    op.create_index(
        op.f("ix_category_rules_organization_id"), "category_rules", ["organization_id"], unique=False
    )
    op.create_table(
        "contacts",
        sa.Column(
            "kind",
            sa.Enum("customer", "supplier", "both", name="contactkind", native_enum=False, length=10),
            nullable=False,
        ),
        sa.Column("legal_name", sa.String(length=255), nullable=False),
        sa.Column("trade_name", sa.String(length=255), nullable=True),
        sa.Column("tax_id", sa.String(length=30), nullable=True),
        sa.Column("vat_number", sa.String(length=30), nullable=True),
        sa.Column("is_company", sa.Boolean(), nullable=False),
        sa.Column("is_shareholder", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("country", sa.String(length=2), nullable=False),
        sa.Column("address", sa.Text(), nullable=True),
        sa.Column("city", sa.String(length=100), nullable=True),
        sa.Column("postal_code", sa.String(length=15), nullable=True),
        sa.Column("province", sa.String(length=100), nullable=True),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("phone", sa.String(length=40), nullable=True),
        sa.Column("mobile", sa.String(length=40), nullable=True),
        sa.Column("website", sa.String(length=255), nullable=True),
        sa.Column("tags", sa.JSON(), nullable=True),
        sa.Column("payment_method", sa.String(length=60), nullable=True),
        sa.Column("iban", sa.String(length=42), nullable=True),
        sa.Column("payment_terms_days", sa.Integer(), nullable=False),
        sa.Column("default_tax_id", GUID(), nullable=True),
        sa.Column("default_category_id", GUID(), nullable=True),
        sa.Column("language", sa.String(length=5), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("archived_at", sa.DateTime(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["default_category_id"],
            ["categories.id"],
        ),
        sa.ForeignKeyConstraint(
            ["default_tax_id"],
            ["taxes.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_contacts_organization_id"), "contacts", ["organization_id"], unique=False)
    op.create_table(
        "documents",
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("storage_path", sa.String(length=255), nullable=False),
        sa.Column("mime", sa.String(length=100), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=True),
        sa.Column("uploaded_by", GUID(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["uploaded_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "sha256", name="uq_documents_org_sha"),
    )
    op.create_index(op.f("ix_documents_organization_id"), "documents", ["organization_id"], unique=False)
    op.create_table(
        "employees",
        sa.Column("name", sa.String(length=150), nullable=False),
        sa.Column("tax_id", sa.String(length=30), nullable=True),
        sa.Column("cass_number", sa.String(length=30), nullable=True),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("iban", sa.String(length=42), nullable=True),
        sa.Column("position", sa.String(length=100), nullable=True),
        sa.Column("user_id", GUID(), nullable=True),
        sa.Column("gross_monthly", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("hourly_cost", sa.Numeric(precision=15, scale=4), nullable=True),
        sa.Column("irpf_pct", sa.Numeric(precision=6, scale=3), nullable=False),
        sa.Column("cass_employee_pct", sa.Numeric(precision=6, scale=3), nullable=False),
        sa.Column("cass_employer_pct", sa.Numeric(precision=6, scale=3), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("hired_at", sa.Date(), nullable=True),
        sa.Column("terminated_at", sa.Date(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_employees_organization_id"), "employees", ["organization_id"], unique=False)
    op.create_index(op.f("ix_employees_user_id"), "employees", ["user_id"], unique=False)
    op.create_table(
        "organizations",
        sa.Column("name", sa.String(length=150), nullable=False),
        sa.Column(
            "kind",
            sa.Enum("business", "personal", name="organizationkind", native_enum=False, length=10),
            server_default="business",
            nullable=False,
        ),
        sa.Column("country", sa.String(length=2), nullable=False),
        sa.Column("created_by", GUID(), nullable=True),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "payroll_runs",
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("month", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.Enum("draft", "confirmed", "paid", name="payrollrunstatus", native_enum=False, length=10),
            nullable=False,
        ),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_by", GUID(), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "year", "month", name="uq_payroll_year_month"),
    )
    op.create_index(
        op.f("ix_payroll_runs_organization_id"), "payroll_runs", ["organization_id"], unique=False
    )
    op.create_table(
        "services",
        sa.Column("code", sa.String(length=30), nullable=True),
        sa.Column("name", sa.String(length=150), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("unit_price", sa.Numeric(precision=15, scale=4), nullable=False),
        sa.Column("tax_id", GUID(), nullable=True),
        sa.Column("category_id", GUID(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
        ),
        sa.ForeignKeyConstraint(
            ["tax_id"],
            ["taxes.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "code", name="uq_services_org_code"),
    )
    op.create_index(op.f("ix_services_organization_id"), "services", ["organization_id"], unique=False)
    op.create_table(
        "user_tokens",
        sa.Column("user_id", GUID(), nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "password_reset",
                "email_verify",
                "totp_pending",
                name="usertokenkind",
                native_enum=False,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("token", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("used_at", sa.DateTime(), nullable=True),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token"),
    )
    op.create_index(op.f("ix_user_tokens_user_id"), "user_tokens", ["user_id"], unique=False)
    op.create_table(
        "user_totp_recovery_codes",
        sa.Column("user_id", GUID(), nullable=False),
        sa.Column("code_hash", sa.String(length=255), nullable=False),
        sa.Column("used_at", sa.DateTime(), nullable=True),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_user_totp_recovery_codes_user_id"), "user_totp_recovery_codes", ["user_id"], unique=False
    )
    op.create_table(
        "contracts",
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("contact_id", GUID(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "draft",
                "sent",
                "viewed",
                "partially_signed",
                "completed",
                "declined",
                "expired",
                "voided",
                name="contractstatus",
                native_enum=False,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("original_document_id", GUID(), nullable=True),
        sa.Column("source_document_id", GUID(), nullable=True),
        sa.Column("signed_document_id", GUID(), nullable=True),
        sa.Column("original_sha256", sa.String(length=64), nullable=True),
        sa.Column("signed_sha256", sa.String(length=64), nullable=True),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column("page_sizes", sa.JSON(), nullable=True),
        sa.Column("legal_notice", sa.Text(), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("declined_at", sa.DateTime(), nullable=True),
        sa.Column("voided_at", sa.DateTime(), nullable=True),
        sa.Column("void_reason", sa.Text(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("tags", sa.JSON(), nullable=True),
        sa.Column("created_by", GUID(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["contact_id"],
            ["contacts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["original_document_id"],
            ["documents.id"],
        ),
        sa.ForeignKeyConstraint(
            ["signed_document_id"],
            ["documents.id"],
        ),
        sa.ForeignKeyConstraint(
            ["source_document_id"],
            ["documents.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_contracts_org_created", "contracts", ["organization_id", "created_at"], unique=False)
    op.create_index("ix_contracts_org_status", "contracts", ["organization_id", "status"], unique=False)
    op.create_index(op.f("ix_contracts_organization_id"), "contracts", ["organization_id"], unique=False)
    op.create_table(
        "email_messages",
        sa.Column("imap_account_id", GUID(), nullable=False),
        sa.Column("message_id_header", sa.String(length=255), nullable=False),
        sa.Column("uid", sa.Integer(), nullable=True),
        sa.Column("folder", sa.String(length=100), nullable=True),
        sa.Column("from_addr", sa.String(length=255), nullable=True),
        sa.Column("subject", sa.String(length=500), nullable=True),
        sa.Column("received_at", sa.DateTime(), nullable=True),
        sa.Column("auth_results", sa.Text(), nullable=True),
        sa.Column("eml_document_id", GUID(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "processed",
                "needs_review",
                "error",
                "ignored",
                name="emailstatus",
                native_enum=False,
                length=15,
            ),
            nullable=False,
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["eml_document_id"],
            ["documents.id"],
        ),
        sa.ForeignKeyConstraint(
            ["imap_account_id"],
            ["imap_accounts.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("imap_account_id", "message_id_header", name="uq_email_msgid"),
    )
    op.create_index(
        op.f("ix_email_messages_organization_id"), "email_messages", ["organization_id"], unique=False
    )
    op.create_table(
        "import_batches",
        sa.Column("bank_account_id", GUID(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("file_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "source_format",
            sa.Enum(
                "csv",
                "n43",
                "camt053",
                "ofx",
                "manual",
                "migration",
                name="txsourceformat",
                native_enum=False,
                length=10,
            ),
            nullable=False,
        ),
        sa.Column("import_profile_id", GUID(), nullable=True),
        sa.Column("rows_total", sa.Integer(), nullable=False),
        sa.Column("rows_imported", sa.Integer(), nullable=False),
        sa.Column("rows_duplicated", sa.Integer(), nullable=False),
        sa.Column("imported_by", GUID(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["bank_account_id"],
            ["bank_accounts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["import_profile_id"],
            ["import_profiles.id"],
        ),
        sa.ForeignKeyConstraint(
            ["imported_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_import_batches_organization_id"), "import_batches", ["organization_id"], unique=False
    )
    op.create_table(
        "invitations",
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column(
            "role",
            sa.Enum("admin", "accountant", "readonly", name="userrole", native_enum=False, length=20),
            nullable=False,
        ),
        sa.Column("token", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.Enum("pending", "accepted", "revoked", name="invitationstatus", native_enum=False, length=10),
            nullable=False,
        ),
        sa.Column("invited_by", GUID(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("accepted_at", sa.DateTime(), nullable=True),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["invited_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token"),
    )
    op.create_index(op.f("ix_invitations_organization_id"), "invitations", ["organization_id"], unique=False)
    op.create_table(
        "journal_lines",
        sa.Column("entry_id", GUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("account_code", sa.String(length=10), nullable=False),
        sa.Column("debit", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("credit", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("contact_id", GUID(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["contact_id"],
            ["contacts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["entry_id"],
            ["journal_entries.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_journal_lines_organization_id"), "journal_lines", ["organization_id"], unique=False
    )
    op.create_table(
        "oauth_authorization_requests",
        sa.Column("handle", sa.String(length=43), nullable=False),
        sa.Column("client_id", sa.String(length=43), nullable=False),
        sa.Column("redirect_uri", sa.String(length=500), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("state", sa.String(length=500), nullable=True),
        sa.Column("code_challenge", sa.String(length=128), nullable=False),
        sa.Column("code_challenge_method", sa.String(length=10), nullable=False),
        sa.Column("resource", sa.String(length=500), nullable=True),
        sa.Column("created_ip", sa.String(length=45), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.Column("approved", sa.Boolean(), nullable=True),
        sa.Column("user_id", GUID(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=True),
        sa.Column("code_hash", sa.String(length=64), nullable=True),
        sa.Column("code_expires_at", sa.DateTime(), nullable=True),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code_hash"),
    )
    op.create_index(
        op.f("ix_oauth_authorization_requests_client_id"),
        "oauth_authorization_requests",
        ["client_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_oauth_authorization_requests_handle"),
        "oauth_authorization_requests",
        ["handle"],
        unique=True,
    )
    op.create_table(
        "oauth_clients",
        sa.Column("client_id", sa.String(length=43), nullable=False),
        sa.Column("client_name", sa.String(length=120), nullable=False),
        sa.Column("client_uri", sa.String(length=500), nullable=True),
        sa.Column("redirect_uris", sa.JSON(), nullable=False),
        sa.Column("is_seeded", sa.Boolean(), nullable=False),
        sa.Column("owner_user_id", GUID(), nullable=True),
        sa.Column("owner_organization_id", GUID(), nullable=True),
        sa.Column("created_ip", sa.String(length=45), nullable=True),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_organization_id"],
            ["organizations.id"],
        ),
        sa.ForeignKeyConstraint(
            ["owner_user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_oauth_clients_client_id"), "oauth_clients", ["client_id"], unique=True)
    op.create_table(
        "oauth_grants",
        sa.Column("client_id", sa.String(length=43), nullable=False),
        sa.Column("user_id", GUID(), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("resource", sa.String(length=500), nullable=True),
        sa.Column("access_token_hash", sa.String(length=64), nullable=True),
        sa.Column("access_expires_at", sa.DateTime(), nullable=True),
        sa.Column("refresh_token_hash", sa.String(length=64), nullable=True),
        sa.Column("refresh_expires_at", sa.DateTime(), nullable=True),
        sa.Column("previous_refresh_token_hash", sa.String(length=64), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("last_used_ip", sa.String(length=45), nullable=True),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("access_token_hash"),
        sa.UniqueConstraint("refresh_token_hash"),
    )
    op.create_index(op.f("ix_oauth_grants_client_id"), "oauth_grants", ["client_id"], unique=False)
    op.create_index(
        op.f("ix_oauth_grants_organization_id"), "oauth_grants", ["organization_id"], unique=False
    )
    op.create_index(
        op.f("ix_oauth_grants_previous_refresh_token_hash"),
        "oauth_grants",
        ["previous_refresh_token_hash"],
        unique=False,
    )
    op.create_index(op.f("ix_oauth_grants_user_id"), "oauth_grants", ["user_id"], unique=False)
    op.create_table(
        "organization_members",
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("user_id", GUID(), nullable=False),
        sa.Column(
            "role",
            sa.Enum("admin", "accountant", "readonly", name="userrole", native_enum=False, length=20),
            nullable=False,
        ),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "user_id", name="uq_org_member"),
    )
    op.create_index(
        op.f("ix_organization_members_organization_id"),
        "organization_members",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_organization_members_user_id"), "organization_members", ["user_id"], unique=False
    )
    op.create_table(
        "payslips",
        sa.Column("payroll_run_id", GUID(), nullable=False),
        sa.Column("employee_id", GUID(), nullable=False),
        sa.Column("gross", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("irpf_amount", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("cass_employee", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("cass_employer", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("net", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("document_id", GUID(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
        ),
        sa.ForeignKeyConstraint(
            ["employee_id"],
            ["employees.id"],
        ),
        sa.ForeignKeyConstraint(
            ["payroll_run_id"],
            ["payroll_runs.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("payroll_run_id", "employee_id", name="uq_payslip_run_employee"),
    )
    op.create_index(op.f("ix_payslips_organization_id"), "payslips", ["organization_id"], unique=False)
    op.create_table(
        "projects",
        sa.Column("code", sa.String(length=20), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("contact_id", GUID(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "active",
                "on_hold",
                "completed",
                "archived",
                name="projectstatus",
                native_enum=False,
                length=12,
            ),
            nullable=False,
        ),
        sa.Column(
            "billing_mode",
            sa.Enum(
                "hourly",
                "fixed_price",
                "non_billable",
                name="projectbillingmode",
                native_enum=False,
                length=14,
            ),
            nullable=False,
        ),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("hourly_rate", sa.Numeric(precision=15, scale=4), nullable=True),
        sa.Column("budget_amount", sa.Numeric(precision=15, scale=2), nullable=True),
        sa.Column("budget_hours", sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column("start_date", sa.Date(), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_by", GUID(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["contact_id"],
            ["contacts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "code", name="uq_projects_code"),
    )
    op.create_index("ix_projects_contact", "projects", ["contact_id"], unique=False)
    op.create_index(op.f("ix_projects_organization_id"), "projects", ["organization_id"], unique=False)
    op.create_table(
        "recon_aliases",
        sa.Column("pattern", sa.String(length=255), nullable=False),
        sa.Column("contact_id", GUID(), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["contact_id"],
            ["contacts.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "pattern", name="uq_recon_alias_org_pattern"),
    )
    op.create_index(
        op.f("ix_recon_aliases_organization_id"), "recon_aliases", ["organization_id"], unique=False
    )
    op.create_table(
        "recurring_invoices",
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("contact_id", GUID(), nullable=False),
        sa.Column("series_id", GUID(), nullable=True),
        sa.Column(
            "frequency",
            sa.Enum(
                "weekly",
                "monthly",
                "quarterly",
                "yearly",
                name="recurringfrequency",
                native_enum=False,
                length=10,
            ),
            nullable=False,
        ),
        sa.Column("interval", sa.Integer(), nullable=False),
        sa.Column("next_run_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("auto_issue", sa.Boolean(), nullable=False),
        sa.Column("auto_send", sa.Boolean(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("payment_method", sa.String(length=60), nullable=True),
        sa.Column("tags", sa.JSON(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("template_lines", sa.JSON(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("last_run_at", sa.DateTime(), nullable=True),
        sa.Column("created_by", GUID(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["contact_id"],
            ["contacts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["series_id"],
            ["number_series.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_recurring_invoices_organization_id"), "recurring_invoices", ["organization_id"], unique=False
    )
    op.create_table(
        "bank_transactions",
        sa.Column("bank_account_id", GUID(), nullable=False),
        sa.Column("category_id", GUID(), nullable=True),
        sa.Column("booking_date", sa.Date(), nullable=False),
        sa.Column("value_date", sa.Date(), nullable=True),
        sa.Column("amount", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("original_amount", sa.Numeric(precision=15, scale=2), nullable=True),
        sa.Column("original_currency", sa.String(length=3), nullable=True),
        sa.Column("fx_rate", sa.Numeric(precision=15, scale=6), nullable=True),
        sa.Column("fee", sa.Numeric(precision=15, scale=2), nullable=True),
        sa.Column("counterparty_name", sa.String(length=255), nullable=True),
        sa.Column("counterparty_iban", sa.String(length=42), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("structured_ref", sa.String(length=140), nullable=True),
        sa.Column("external_id", sa.String(length=100), nullable=True),
        sa.Column("dedupe_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "source_format",
            sa.Enum(
                "csv",
                "n43",
                "camt053",
                "ofx",
                "manual",
                "migration",
                name="txsourceformat",
                native_enum=False,
                length=10,
            ),
            nullable=False,
        ),
        sa.Column("import_batch_id", GUID(), nullable=True),
        sa.Column("raw_payload", sa.JSON(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "unmatched",
                "suggested",
                "matched_auto",
                "matched_manual",
                "excluded",
                name="txstatus",
                native_enum=False,
                length=15,
            ),
            nullable=False,
        ),
        sa.Column("suggestions", sa.JSON(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["bank_account_id"],
            ["bank_accounts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
        ),
        sa.ForeignKeyConstraint(
            ["import_batch_id"],
            ["import_batches.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("bank_account_id", "dedupe_hash", name="uq_banktx_dedupe"),
        sa.UniqueConstraint("bank_account_id", "external_id", name="uq_banktx_external"),
    )
    op.create_index(
        op.f("ix_bank_transactions_organization_id"), "bank_transactions", ["organization_id"], unique=False
    )
    op.create_table(
        "contract_signers",
        sa.Column("contract_id", GUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("role_label", sa.String(length=60), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "sent",
                "viewed",
                "signed",
                "declined",
                name="signerstatus",
                native_enum=False,
                length=12,
            ),
            nullable=False,
        ),
        sa.Column("sign_token", sa.String(length=64), nullable=True),
        sa.Column("token_expires_at", sa.DateTime(), nullable=True),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.Column("first_viewed_at", sa.DateTime(), nullable=True),
        sa.Column("last_viewed_at", sa.DateTime(), nullable=True),
        sa.Column("signed_at", sa.DateTime(), nullable=True),
        sa.Column("declined_at", sa.DateTime(), nullable=True),
        sa.Column("view_count", sa.Integer(), nullable=False),
        sa.Column("decline_reason", sa.Text(), nullable=True),
        sa.Column("signature_document_id", GUID(), nullable=True),
        sa.Column(
            "signature_kind",
            sa.Enum("drawn", "typed", name="signaturekind", native_enum=False, length=10),
            nullable=True,
        ),
        sa.Column("typed_name", sa.String(length=200), nullable=True),
        sa.Column("consent_sha256", sa.String(length=64), nullable=True),
        sa.Column("signed_ip", sa.String(length=45), nullable=True),
        sa.Column("signed_user_agent", sa.String(length=300), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["contract_id"],
            ["contracts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["signature_document_id"],
            ["documents.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("contract_id", "email", name="uq_contract_signer_email"),
        sa.UniqueConstraint("sign_token"),
    )
    op.create_index(
        "ix_contract_signers_contract", "contract_signers", ["contract_id", "position"], unique=False
    )
    op.create_index(
        op.f("ix_contract_signers_organization_id"), "contract_signers", ["organization_id"], unique=False
    )
    op.create_table(
        "expense_documents",
        sa.Column(
            "source",
            sa.Enum("upload", "email", "migration", name="expensedocsource", native_enum=False, length=10),
            nullable=False,
        ),
        sa.Column("document_id", GUID(), nullable=False),
        sa.Column("email_message_id", GUID(), nullable=True),
        sa.Column("received_at", sa.DateTime(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "received",
                "extracting",
                "pending_review",
                "approved",
                "rejected",
                "duplicate",
                name="expensedocstatus",
                native_enum=False,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("ai_extraction", sa.JSON(), nullable=True),
        sa.Column("ai_confidence", sa.Float(), nullable=True),
        sa.Column("ai_model", sa.String(length=50), nullable=True),
        sa.Column("review_flags", sa.JSON(), nullable=True),
        sa.Column("reviewed_by", GUID(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
        ),
        sa.ForeignKeyConstraint(
            ["email_message_id"],
            ["email_messages.id"],
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_expense_documents_organization_id"), "expense_documents", ["organization_id"], unique=False
    )
    op.create_table(
        "invoices",
        sa.Column(
            "kind",
            sa.Enum("invoice", "credit_note", "quote", name="invoicekind", native_enum=False, length=15),
            nullable=False,
        ),
        sa.Column("series_id", GUID(), nullable=True),
        sa.Column("number", sa.Integer(), nullable=True),
        sa.Column("full_number", sa.String(length=40), nullable=True),
        sa.Column("contact_id", GUID(), nullable=False),
        sa.Column("rectifies_invoice_id", GUID(), nullable=True),
        sa.Column("source_quote_id", GUID(), nullable=True),
        sa.Column("project_id", GUID(), nullable=True),
        sa.Column("issue_date", sa.Date(), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("fx_rate", sa.Numeric(precision=15, scale=6), nullable=False),
        sa.Column("subtotal", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("tax_total", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("total", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "draft",
                "issued",
                "sent",
                "partially_paid",
                "paid",
                "overdue",
                "voided",
                "accepted",
                "rejected",
                "invoiced",
                name="invoicestatus",
                native_enum=False,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("pdf_document_id", GUID(), nullable=True),
        sa.Column("pdf_template_version", sa.Integer(), nullable=True),
        sa.Column("share_token", sa.String(length=64), nullable=True),
        sa.Column("tags", sa.JSON(), nullable=True),
        sa.Column("payment_method", sa.String(length=60), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_by", GUID(), nullable=True),
        sa.Column("issued_at", sa.DateTime(), nullable=True),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["contact_id"],
            ["contacts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["pdf_document_id"],
            ["documents.id"],
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
        ),
        sa.ForeignKeyConstraint(
            ["rectifies_invoice_id"],
            ["invoices.id"],
        ),
        sa.ForeignKeyConstraint(
            ["series_id"],
            ["number_series.id"],
        ),
        sa.ForeignKeyConstraint(
            ["source_quote_id"],
            ["invoices.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "full_number", name="uq_invoices_full_number"),
        sa.UniqueConstraint("share_token"),
    )
    op.create_index(op.f("ix_invoices_organization_id"), "invoices", ["organization_id"], unique=False)
    op.create_index(op.f("ix_invoices_project_id"), "invoices", ["project_id"], unique=False)
    op.create_table(
        "project_members",
        sa.Column("project_id", GUID(), nullable=False),
        sa.Column("employee_id", GUID(), nullable=False),
        sa.Column("role", sa.String(length=100), nullable=True),
        sa.Column("hourly_rate", sa.Numeric(precision=15, scale=4), nullable=True),
        sa.Column("hourly_cost", sa.Numeric(precision=15, scale=4), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["employee_id"],
            ["employees.id"],
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "employee_id", name="uq_project_member"),
    )
    op.create_index(
        op.f("ix_project_members_organization_id"), "project_members", ["organization_id"], unique=False
    )
    op.create_table(
        "project_stages",
        sa.Column("project_id", GUID(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("is_done", sa.Boolean(), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_project_stages_organization_id"), "project_stages", ["organization_id"], unique=False
    )
    op.create_table(
        "contract_emails",
        sa.Column("contract_id", GUID(), nullable=False),
        sa.Column("signer_id", GUID(), nullable=True),
        sa.Column(
            "kind",
            sa.Enum(
                "sign_request",
                "completed",
                "declined",
                name="contractemailkind",
                native_enum=False,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("smtp_account_id", GUID(), nullable=True),
        sa.Column("to_addr", sa.String(length=255), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column(
            "status",
            sa.Enum("queued", "sent", "failed", name="contractemailstatus", native_enum=False, length=10),
            nullable=False,
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["contract_id"],
            ["contracts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["signer_id"],
            ["contract_signers.id"],
        ),
        sa.ForeignKeyConstraint(
            ["smtp_account_id"],
            ["smtp_accounts.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_contract_emails_organization_id"), "contract_emails", ["organization_id"], unique=False
    )
    op.create_table(
        "contract_events",
        sa.Column("contract_id", GUID(), nullable=False),
        sa.Column("signer_id", GUID(), nullable=True),
        sa.Column(
            "kind",
            sa.Enum(
                "created",
                "sent",
                "email_sent",
                "email_failed",
                "viewed",
                "downloaded",
                "signed",
                "declined",
                "completed",
                "certificate_generated",
                "expired",
                "voided",
                name="contracteventkind",
                native_enum=False,
                length=24,
            ),
            nullable=False,
        ),
        sa.Column("actor_user_id", GUID(), nullable=True),
        sa.Column("actor_email", sa.String(length=255), nullable=True),
        sa.Column("ip", sa.String(length=45), nullable=True),
        sa.Column("user_agent", sa.String(length=300), nullable=True),
        sa.Column("meta", sa.JSON(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["contract_id"],
            ["contracts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["signer_id"],
            ["contract_signers.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_contract_events_contract", "contract_events", ["contract_id", "created_at"], unique=False
    )
    op.create_index(
        op.f("ix_contract_events_organization_id"), "contract_events", ["organization_id"], unique=False
    )
    op.create_table(
        "contract_fields",
        sa.Column("contract_id", GUID(), nullable=False),
        sa.Column("signer_id", GUID(), nullable=True),
        sa.Column("page", sa.Integer(), nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "signature",
                "initials",
                "date",
                "text",
                "checkbox",
                name="fieldkind",
                native_enum=False,
                length=12,
            ),
            nullable=False,
        ),
        sa.Column("x", sa.Numeric(precision=9, scale=6), nullable=False),
        sa.Column("y", sa.Numeric(precision=9, scale=6), nullable=False),
        sa.Column("w", sa.Numeric(precision=9, scale=6), nullable=False),
        sa.Column("h", sa.Numeric(precision=9, scale=6), nullable=False),
        sa.Column("required", sa.Boolean(), nullable=False),
        sa.Column("label", sa.String(length=80), nullable=True),
        sa.Column("value", sa.Text(), nullable=True),
        sa.Column("font_size_pt", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["contract_id"],
            ["contracts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["signer_id"],
            ["contract_signers.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_contract_fields_contract", "contract_fields", ["contract_id", "page"], unique=False)
    op.create_index(
        op.f("ix_contract_fields_organization_id"), "contract_fields", ["organization_id"], unique=False
    )
    op.create_table(
        "expenses",
        sa.Column("expense_document_id", GUID(), nullable=True),
        sa.Column("internal_number", sa.String(length=40), nullable=True),
        sa.Column("contact_id", GUID(), nullable=True),
        sa.Column("merchant", sa.String(length=150), nullable=True),
        sa.Column("supplier_invoice_number", sa.String(length=60), nullable=True),
        sa.Column("issue_date", sa.Date(), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("fx_rate", sa.Numeric(precision=15, scale=6), nullable=False),
        sa.Column("subtotal", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("tax_total", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("total", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("category_id", GUID(), nullable=True),
        sa.Column("tax_id", GUID(), nullable=True),
        sa.Column("project_id", GUID(), nullable=True),
        sa.Column(
            "status",
            sa.Enum("pending", "paid", "disputed", name="expensestatus", native_enum=False, length=10),
            nullable=False,
        ),
        sa.Column("tags", sa.JSON(), nullable=True),
        sa.Column("payment_method", sa.String(length=60), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
        ),
        sa.ForeignKeyConstraint(
            ["contact_id"],
            ["contacts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["expense_document_id"],
            ["expense_documents.id"],
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
        ),
        sa.ForeignKeyConstraint(
            ["tax_id"],
            ["taxes.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "contact_id", "supplier_invoice_number", "total", name="uq_expenses_business_dedup"
        ),
        sa.UniqueConstraint("organization_id", "internal_number", name="uq_expenses_internal_number"),
    )
    op.create_index(op.f("ix_expenses_organization_id"), "expenses", ["organization_id"], unique=False)
    op.create_index(op.f("ix_expenses_project_id"), "expenses", ["project_id"], unique=False)
    op.create_table(
        "invoice_emails",
        sa.Column("invoice_id", GUID(), nullable=False),
        sa.Column("smtp_account_id", GUID(), nullable=True),
        sa.Column("template_id", GUID(), nullable=True),
        sa.Column("to_addr", sa.String(length=255), nullable=False),
        sa.Column("cc_addr", sa.String(length=255), nullable=True),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column(
            "status",
            sa.Enum("queued", "sent", "failed", name="invoiceemailstatus", native_enum=False, length=10),
            nullable=False,
        ),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("track_token", sa.String(length=64), nullable=True),
        sa.Column("open_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("opened_at", sa.DateTime(), nullable=True),
        sa.Column("last_opened_at", sa.DateTime(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
        ),
        sa.ForeignKeyConstraint(
            ["smtp_account_id"],
            ["smtp_accounts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["template_id"],
            ["email_templates.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("track_token"),
    )
    op.create_index(
        op.f("ix_invoice_emails_organization_id"), "invoice_emails", ["organization_id"], unique=False
    )
    op.create_table(
        "invoice_lines",
        sa.Column("invoice_id", GUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("qty", sa.Numeric(precision=15, scale=4), nullable=False),
        sa.Column("unit_price", sa.Numeric(precision=15, scale=4), nullable=False),
        sa.Column("discount_pct", sa.Numeric(precision=6, scale=3), nullable=False),
        sa.Column("tax_id", GUID(), nullable=True),
        sa.Column("service_id", GUID(), nullable=True),
        sa.Column("tax_rate_snapshot", sa.Numeric(precision=6, scale=3), nullable=False),
        sa.Column("line_subtotal", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("line_tax", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("line_total", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
        ),
        sa.ForeignKeyConstraint(
            ["service_id"],
            ["services.id"],
        ),
        sa.ForeignKeyConstraint(
            ["tax_id"],
            ["taxes.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_invoice_lines_organization_id"), "invoice_lines", ["organization_id"], unique=False
    )
    op.create_table(
        "project_milestones",
        sa.Column("project_id", GUID(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("amount", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("service_id", GUID(), nullable=True),
        sa.Column("tax_id", GUID(), nullable=True),
        sa.Column(
            "status",
            sa.Enum("pending", "invoiced", name="milestonestatus", native_enum=False, length=10),
            nullable=False,
        ),
        sa.Column("invoice_id", GUID(), nullable=True),
        sa.Column("invoiced_at", sa.DateTime(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
        ),
        sa.ForeignKeyConstraint(
            ["service_id"],
            ["services.id"],
        ),
        sa.ForeignKeyConstraint(
            ["tax_id"],
            ["taxes.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_project_milestones_organization_id"), "project_milestones", ["organization_id"], unique=False
    )
    op.create_table(
        "project_tasks",
        sa.Column("project_id", GUID(), nullable=False),
        sa.Column("stage_id", GUID(), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("assignee_employee_id", GUID(), nullable=True),
        sa.Column("estimate_hours", sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("billable", sa.Boolean(), nullable=False),
        sa.Column("hourly_rate", sa.Numeric(precision=15, scale=4), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["assignee_employee_id"],
            ["employees.id"],
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
        ),
        sa.ForeignKeyConstraint(
            ["stage_id"],
            ["project_stages.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_project_tasks_organization_id"), "project_tasks", ["organization_id"], unique=False
    )
    op.create_index("ix_project_tasks_stage", "project_tasks", ["project_id", "stage_id"], unique=False)
    op.create_table(
        "reconciliations",
        sa.Column("bank_transaction_id", GUID(), nullable=False),
        sa.Column(
            "target_type",
            sa.Enum(
                "invoice",
                "expense",
                "transfer",
                "writeoff",
                "ledger",
                name="recontargettype",
                native_enum=False,
                length=10,
            ),
            nullable=False,
        ),
        sa.Column("target_id", GUID(), nullable=True),
        sa.Column(
            "writeoff_kind",
            sa.Enum(
                "bank_fee",
                "fx_difference",
                "discount",
                "rounding",
                name="writeoffkind",
                native_enum=False,
                length=15,
            ),
            nullable=True,
        ),
        sa.Column("writeoff_category_id", GUID(), nullable=True),
        sa.Column("account_code", sa.String(length=10), nullable=True),
        sa.Column("contact_id", GUID(), nullable=True),
        sa.Column("amount_applied", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column(
            "matched_by",
            sa.Enum(
                "rule", "engine", "ai", "manual", "migration", name="matchedby", native_enum=False, length=10
            ),
            nullable=False,
        ),
        sa.Column("rule_id", GUID(), nullable=True),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("explanation", sa.String(length=255), nullable=True),
        sa.Column("created_by", GUID(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["bank_transaction_id"],
            ["bank_transactions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["contact_id"],
            ["contacts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["rule_id"],
            ["reconciliation_rules.id"],
        ),
        sa.ForeignKeyConstraint(
            ["writeoff_category_id"],
            ["categories.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_reconciliations_organization_id"), "reconciliations", ["organization_id"], unique=False
    )
    op.create_table(
        "recurring_runs",
        sa.Column("recurring_invoice_id", GUID(), nullable=False),
        sa.Column("run_date", sa.Date(), nullable=False),
        sa.Column("invoice_id", GUID(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "created", "issued", "sent", "failed", name="recurringrunstatus", native_enum=False, length=10
            ),
            nullable=False,
        ),
        sa.Column("amount_total", sa.Numeric(precision=15, scale=2), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
        ),
        sa.ForeignKeyConstraint(
            ["recurring_invoice_id"],
            ["recurring_invoices.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("recurring_invoice_id", "run_date", name="uq_recurring_run_date"),
    )
    op.create_index(
        op.f("ix_recurring_runs_organization_id"), "recurring_runs", ["organization_id"], unique=False
    )
    op.create_table(
        "expense_lines",
        sa.Column("expense_id", GUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("qty", sa.Numeric(precision=15, scale=4), nullable=True),
        sa.Column("unit_price", sa.Numeric(precision=15, scale=4), nullable=True),
        sa.Column("line_total", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["expense_id"],
            ["expenses.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_expense_lines_organization_id"), "expense_lines", ["organization_id"], unique=False
    )
    op.create_table(
        "time_entries",
        sa.Column("project_id", GUID(), nullable=False),
        sa.Column("task_id", GUID(), nullable=True),
        sa.Column("employee_id", GUID(), nullable=False),
        sa.Column("created_by", GUID(), nullable=True),
        sa.Column("entry_date", sa.Date(), nullable=False),
        sa.Column("minutes", sa.Integer(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("billable", sa.Boolean(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "running",
                "draft",
                "approved",
                "invoiced",
                name="timeentrystatus",
                native_enum=False,
                length=10,
            ),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("manual_hourly_rate", sa.Numeric(precision=15, scale=4), nullable=True),
        sa.Column("hourly_rate", sa.Numeric(precision=15, scale=4), nullable=True),
        sa.Column("hourly_cost", sa.Numeric(precision=15, scale=4), nullable=True),
        sa.Column("invoice_id", GUID(), nullable=True),
        sa.Column("invoiced_at", sa.DateTime(), nullable=True),
        sa.Column("organization_id", GUID(), nullable=False),
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["employee_id"],
            ["employees.id"],
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["project_tasks.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_time_entries_employee_date", "time_entries", ["employee_id", "entry_date"], unique=False
    )
    op.create_index("ix_time_entries_invoice", "time_entries", ["invoice_id"], unique=False)
    op.create_index(
        op.f("ix_time_entries_organization_id"), "time_entries", ["organization_id"], unique=False
    )
    op.create_index(
        "ix_time_entries_project_date", "time_entries", ["project_id", "entry_date"], unique=False
    )


def downgrade() -> None:
    raise RuntimeError("La linea base 0009 no se puede deshacer: restaura una copia de la BD.")
