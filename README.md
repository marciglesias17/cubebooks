# CubeBooks

**Self-hosted** accounting, invoicing and treasury: a Holded replacement that runs on your own server. Built for small companies in Andorra but usable anywhere: a generic tax engine for **IGI** (the Andorran VAT), double-entry bookkeeping on the PGC (the Spanish/Andorran general chart of accounts), and **no Verifactu or AEAT** (the Spanish e-invoicing and tax agency integrations). It runs with a single command on Docker. The application UI is in Spanish, and everything business-related is configurable from the admin panel.

---

## What it does

- **Sales** — invoices, credit notes and quotes with their own number series (`INV/2026/00001`, `P-2026-0001`), one-click quote-to-invoice conversion, a service catalog, recurring invoices, editable PDF templates with logo and brand color, email delivery and **public links with a token** so the customer can view the invoice without logging in.
- **Purchases** — supplier invoice entry, an **AI invoice scanner** (upload the PDF and Anthropic extracts supplier, amounts, IGI and category), internal `PUR` numbering, a review inbox, and automatic ingestion from an IMAP mailbox.
- **Accounting** — real double-entry bookkeeping: chart of accounts, journal, general ledger, trial balance; automatic journal entries on issue/approve/reconcile; journal entries can be undone with reversal entries.
- **Treasury and banking** — multi-currency accounts, **CSV/XLS/XLSX bank statement import** with a visual column-mapping wizard, and a cascading **reconciliation engine** (reference → internal transfers → amount + counterparty → monthly series → groups → learned aliases → fuzzy) that matches bank transactions to their invoices and expenses.
- **HR** — employees, a monthly payroll generator (CASS social security and IRPF income tax), recurring payslips, payslip PDFs and an aggregated journal entry.
- **Analytics** — Holded-style profit and loss (P&L) by PGC groups (yearly/quarterly/monthly), balance sheet, trial balance, sales by customer, purchases by supplier/category, bank inflows and outflows.
- **Multi-organization** — several fully isolated companies (tenancy at the ORM level), per-organization roles, email invitations, a **personal** mode for your own expenses, and a platform **administration panel** (superadmin) to create users and organizations. No public sign-up.
- **Extras** — global search (⌘K) across the whole panel, a mobile version installable as an app (PWA), export to Excel/CSV/PDF, and document storage on local disk or **S3-compatible** services (AWS/Wasabi/R2).

## Stack

| Layer | Technology |
|-------|-----------|
| Backend | Python 3.15 · FastAPI · SQLAlchemy 2.1 async · MySQL 9.7 (SQLite in tests) |
| Background jobs | arq + Redis (AI extraction, recurring invoices/payroll cron, IMAP polling) |
| PDF | WeasyPrint (Jinja2 templates editable in the DB) |
| AI | Anthropic (invoice extraction with structured output) |
| Frontend | Next.js 16 (App Router) · shadcn/ui · Tailwind v4 |
| Infra | Docker Compose · Caddy (automatic Let's Encrypt SSL) |

Design principles: **UUIDv7 primary keys** on every table; **code comments in English** (even though the UI is in Spanish); **amounts as `Decimal`**; business configuration in the database (secrets encrypted with Fernet), infrastructure in environment variables.

## Quick start

You need Docker with Compose v2 (Docker Desktop on macOS and Windows, or Docker Engine on Linux).

```bash
git clone https://github.com/marciglesias17/cubebooks.git
cd cubebooks
./setup.sh --up
```

A `.zip` downloaded from GitHub works too: unzip it, enter the folder and run `./setup.sh --up`.

`setup.sh` asks whether you have a domain, generates random passwords and keys, writes the `.env` (permissions 600), starts the stack and waits for the web app to respond. When it finishes it prints the URL, the administrator email and password, and the `CONFIG_MASTER_KEY` so you can store it separately. To skip the questions: `./setup.sh --yes --up` (local install) or `./setup.sh --domain books.example.com --email you@example.com --up`.

### Local or with a domain

- **Local** (default): no domain, at `http://localhost:8080` (change the port with `--port`). Plain HTTP, ideal for trying it out on a laptop.
- **With a domain**: on a server with Docker, using `--domain books.example.com`. Caddy obtains and renews the HTTPS certificate on its own. The domain's DNS must point directly at the server (if you use Cloudflare, without the proxy, grey cloud) and ports 80 and 443 must be open.

`setup.sh` does not overwrite an existing `.env`; with `--force` it saves the old one as `.env.bak-<date>` before generating a new one. Without `--up` it only writes the `.env`, and you start the stack yourself with `docker compose up -d`.

### Images

`docker compose up -d` pulls the images published at `ghcr.io/marciglesias17` (amd64 and arm64). If they are unavailable or there is no network access to GHCR, it builds them locally without you doing anything different (the first time takes a few minutes). `./setup.sh --build --up` forces a local build. `CUBEBOOKS_VERSION` in the `.env` pins the version (`latest` by default).

### Demo data

To see the application with a fictional company and complete data:

```bash
./setup.sh --demo        # at install time (implies --up)
docker compose exec api python scripts/seed_demo.py   # on an already running installation
```

## Operations

- **Update:** `git pull && docker compose pull && docker compose up -d`. The `migrate` service applies database migrations automatically, before starting `api` and `worker`. If you build the images yourself, use `docker compose up -d --build` instead of `pull`.
- **Change the schema** (development): see [docs/development.md](docs/development.md#changing-the-db-schema).
- **Backups:** the `backup` service saves a MySQL dump and a tar of the documents to `./backups` every day, and deletes those older than 30 days. Copy that folder off the server.
- **`CONFIG_MASTER_KEY`:** encrypts the credentials (SMTP/IMAP) stored in the database. Keep it separate from the backups; if you lose it or it changes, that data becomes unrecoverable. Do not regenerate it on an installation that already has data.
- **Import from Holded:** see [docs/migration-from-holded.md](docs/migration-from-holded.md).

## Requirements

- Docker with Compose v2.
- Linux, macOS or Windows with Docker Desktop, on amd64 or arm64 (Apple Silicon included).
- Approximate RAM: 2 GB minimum, 4 GB recommended (MySQL, Redis, API, worker and Next.js).
- Optional: an Anthropic API key (AI invoice scanner) and an SMTP/IMAP server (sending and receiving invoices), both configurable later from the panel.

## Documentation

Detailed technical documentation lives in [`docs/`](docs/):

| Document | Contents |
|----------|----------|
| [architecture.md](docs/architecture.md) | Architecture, container topology, request lifecycle, auth. |
| [multi-tenancy-and-orgs.md](docs/multi-tenancy-and-orgs.md) | Multi-company isolation, roles, invitations, admin, personal mode. |
| [configuration.md](docs/configuration.md) | Environment variables and panel settings. |
| [invoicing.md](docs/invoicing.md) | Invoices, credit notes, quotes, services, recurring invoices, PDF, public links. |
| [accounting-and-analytics.md](docs/accounting-and-analytics.md) | Double-entry bookkeeping, automatic journal entries, reports. |
| [expenses-and-scanner.md](docs/expenses-and-scanner.md) | Purchases, AI scanner, IMAP ingestion. |
| [banking-and-reconciliation.md](docs/banking-and-reconciliation.md) | Banking, import, reconciliation engine. |
| [payroll.md](docs/payroll.md) | Payroll. |
| [development.md](docs/development.md) | Local development, tests, conventions. |
| [deployment.md](docs/deployment.md) | Deployment, Caddy/TLS, images, migrations, updates, backups, S3. |
| [migration-from-holded.md](docs/migration-from-holded.md) | Migrating from Holded. |
| [api-reference.md](docs/api-reference.md) | API reference (Scalar at `/api/docs`). |

Live interactive API reference: **`/api/docs`** (Scalar).

## License

[GNU AGPL-3.0](LICENSE): you may use, study and modify CubeBooks freely; if you offer a modified version as a network service, you must publish its source code under the same license.

© 2026 Marc Iglesias
