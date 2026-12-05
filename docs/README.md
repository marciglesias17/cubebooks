# CubeBooks Documentation

CubeBooks is a self-hosted Holded replacement (accounting + invoicing) for an
Andorran company: **IGI** (Andorran general indirect tax, the Andorran VAT), no Verifactu. The backend is
**Python 3.15 + FastAPI + SQLAlchemy 2.1 async + MySQL 9.7** (SQLite in tests) with
an **arq/Redis** worker; the frontend is **Next.js 16 + shadcn/ui**.

## Start here

If this is your first contact with the code, read in this order:

1. [architecture.md](architecture.md) — the complete mental map: stack, containers,
   request lifecycle, authentication and the backend's cross-cutting pieces.
2. [multi-tenancy-and-orgs.md](multi-tenancy-and-orgs.md) — how multi-tenancy works
   at the ORM level. **You must understand it before touching any query**, because
   filtering by organization is automatic and invisible.
3. [configuration.md](configuration.md) — what is configured through environment
   variables (infrastructure) and what through the panel (business), with every key documented.

From there, each functional module has its own document (see below).

## Index

| Document | Description |
|----------|-------------|
| [README.md](README.md) | This index and entry point to the `docs/` folder. |
| [architecture.md](architecture.md) | Stack, container topology, request lifecycle, auth (Argon2 + JWT in cookies), GUID/UUIDv7 primary key, error handling and auditing. |
| [multi-tenancy-and-orgs.md](multi-tenancy-and-orgs.md) | ORM-level tenancy (`TenantMixin` + listener), business/personal organizations, per-organization roles, invitations, deletion/purge, superadmin panel and personal mode. |
| [configuration.md](configuration.md) | Two-layer configuration model: infrastructure in environment variables (`CUBEBOOKS_*`) vs business in the database (settings registry), Fernet encryption and Redis pub/sub cache. |
| [invoicing.md](invoicing.md) | Invoicing: number series, invoices and credit notes, IGI, PDF templates, email delivery and shared links. |
| [accounting-and-analytics.md](accounting-and-analytics.md) | Accounting (PGC, the Spanish/Andorran general chart of accounts, journal entries), treasury, and financial and commercial reports. |
| [expenses-and-scanner.md](expenses-and-scanner.md) | Expenses, document inbox, email (IMAP) ingestion and AI invoice extraction (Anthropic). |
| [banking-and-reconciliation.md](banking-and-reconciliation.md) | Bank accounts and transactions, CSV import profiles, wizard and reconciliation engine. |
| [payroll.md](payroll.md) | Payroll: employees, monthly batches, CASS/IRPF and automatic generation. |
| [development.md](development.md) | Local setup, tests, code conventions and workflow. |
| [mcp.md](mcp.md) | MCP server: tools for AI assistants, permissions and the OAuth 2.1 server that authorizes them. |
| [deployment.md](deployment.md) | Deployment with Docker Compose, Caddy, backups, schema migrations and operations. |
| [migration-from-holded.md](migration-from-holded.md) | Importing historical data from Holded with the `import_holded.py` script (files by pattern, configurable category map, `--dry-run`). |
| [api-reference.md](api-reference.md) | HTTP API reference (OpenAPI at `/api/docs`, served with Scalar). |
