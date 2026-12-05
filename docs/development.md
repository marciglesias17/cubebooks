# Local development

A guide to running CubeBooks locally, running the tests and understanding the
code conventions. CubeBooks is a self-hosted Holded replacement for an Andorran
company: a generic tax engine (IGI, the Andorran general indirect tax), **no Verifactu**, and
every business setting configurable from the admin panel.

## Stack

- **Backend:** Python 3.15 · FastAPI · SQLAlchemy 2.1 async · MySQL 9.7 in
  production (SQLite in dev/tests) · arq + Redis (jobs) · WeasyPrint (PDF) ·
  Anthropic (invoice extraction). Managed with **`uv`** inside `backend/`.
- **Frontend:** Next.js 16 · React 19 · shadcn/ui · Tailwind 4 · Recharts.
- **Primary keys:** UUID v7 on every table.

---

## Getting started

There are two ways to work locally: with Docker (identical to production except
for the proxy) or natively with `uv` + `npm`.

### Option A — Docker Compose (recommended)

```bash
./setup.sh --yes --up     # .env with random secrets; http://localhost:8080
```

This serves the full stack behind Caddy at `http://localhost:8080` (plain HTTP).
To work with your own changes, build locally: `docker compose up -d --build`
(without `--build`, `up` uses the published image if there is no local one).

To reach `web` (3000) and `api` (8000) directly, create a
`docker-compose.override.yml` (it is in `.gitignore`, local only), which Compose
merges automatically with `docker-compose.yml`:

```yaml
# docker-compose.override.yml
services:
  web:
    ports:
      - "3000:3000"
  api:
    ports:
      - "8000:8000"
```

Do not commit it or use it on a server: there, only the `proxy` ports should be
published (see `docs/deployment.md`).

### Option B — native

```bash
# Backend (SQLite + automatic seeds on first start)
cd backend
uv sync
uv run uvicorn app.main:app --reload            # http://localhost:8000

# arq worker (needs Redis: docker run -p 6379:6379 redis:8.12-alpine)
uv run arq app.workers.main.WorkerSettings

# Frontend
cd ../frontend
npm install
npm run dev                                      # http://localhost:3000
```

The frontend proxies `/api/*` to the backend through a *rewrite* in
`next.config.ts` (`API_URL`, `http://localhost:8000` by default), so the auth
cookies stay *same-origin* in both dev and prod. `proxyTimeout` is raised to
180 s because large reconciliations and imports exceed the default 30 s limit.

### Per-environment configuration

**Infrastructure** configuration lives in environment variables prefixed with
`CUBEBOOKS_` (class `InfraSettings` in `backend/app/core/config.py`, reads `.env`).
Only what is strictly needed to boot: `database_url` (default
`sqlite+aiosqlite:///./cubebooks.db`), `redis_url`, `secret_key`,
`config_master_key`, `docs_path`, storage backend and Anthropic key.
Everything **business-related** (taxes, number series, templates, mailboxes,
reconciliation rules, flags…) lives in the database and is managed from the
admin panel (`SettingsService`).

### First start and seeds

In the FastAPI *lifespan* (`app/main.py`), `Base.metadata.create_all` +
`run_seeds()` run. The seeds (`app/seeds.py`) are idempotent and create:

- **Admin user** — the email/password are printed once in the log
  (`seed.admin_created`) if you do not set `CUBEBOOKS_ADMIN_EMAIL` /
  `CUBEBOOKS_ADMIN_PASSWORD`. That user is the platform `superadmin`.
- **Default organization** (`CUBEBOOKS_DEFAULT_ORG`, «Mi Empresa») and the
  memberships of existing users.
- Per organization (depending on its `kind`, `business` or `personal`): **IGI**
  rates (4.5 % standard, 1 %, 2.5 %, 9.5 %, exempt), base categories, **number
  series** (invoice `%YYYY%-%NNNN%`, credit note `R-`, purchase `PUR%NNNNN%`,
  quote `P-`), payment methods, CSV import profiles
  (MoraBanc, Wise, Revolut Business, N26, generic), a compact PGC chart of
  accounts (Spanish/Andorran general chart of accounts) and feature flags.

---

## Changing the DB schema

The MySQL schema is governed by Alembic migrations (`backend/alembic/versions/`); the API no longer creates tables in MySQL. When starting with Docker, `python -m app.db.migrate` applies whatever is pending (new or existing DB) before the API and the worker.

1. Add the table or column to the model (`backend/app/db/models/`).
2. Generate the migration, with no Docker or real DB: `backend/scripts/new_migration.sh "what changes"`.
3. Review the new file in `backend/alembic/versions/` (default values for rows that already exist, renames that Alembic sees as drop + create, data to backfill).
4. `uv run pytest -q tests/test_migrations.py`: fails if the models and the migrations do not match.
5. Commit the model and the migration together. It is applied automatically on deploy.

`0009_baseline.py` is the baseline (the production schema at the time the previous chain was frozen); new migrations start from it (0010, 0011...).

---

## Test suite

```bash
cd backend
uv run pytest
```

There are **more than 570 tests** (`test_*` functions) covering the whole API end to end.

### How it is set up (`tests/conftest.py`)

- **SQLite in a temporary directory:** when `conftest` is imported it sets
  `CUBEBOOKS_DATABASE_URL=sqlite+aiosqlite:///{tmpdir}/test.db` and
  `CUBEBOOKS_DOCS_PATH={tmpdir}/docs` using `tempfile.mkdtemp(...)`. It does not
  touch MySQL or your dev database.
- **Deterministic credentials:** `CUBEBOOKS_ADMIN_EMAIL=admin@example.com`,
  `CUBEBOOKS_ADMIN_PASSWORD=test-password-123`.
- **Shared `TestClient` (`scope="session"`):** a single client and **a single
  database for the whole test session**. The fixture also sets
  `set_current_org(...)` to the *bootstrap* organization for tests that use
  `async_session` directly (service/task tests).
- **Stubbed arq queue:** `_StubQueue` collects enqueued jobs in a list instead
  of talking to Redis, so the tests run **without Redis**.
- **`admin` fixture:** does `POST /api/auth/login` with those credentials and
  returns the user JSON (the cookies stay in the client).

### Fiscal-year isolation convention

Because the SQLite database is **shared for the whole session**, two test modules
that create documents in the same period would clobber each other in journal,
analytics or totals assertions. The convention is that **each test module works
in distant fiscal years that no other module touches**:

- `test_filters.py` → **2030**
- `test_quotes.py` → **2032**
- `test_exports.py` → **2037/2038**
- `test_import_endpoints.py` → **2044**

This keeps journal entries and `sum_total` values filtered by date range isolated.
When adding a new test that generates documents, pick your own, unused year.

### The trick of «parking» the PUR series

The default purchases series (`PUR`, format `%NNNNN%`) **does not reset per
year** and is global to the organization, so its counter advances with every expense
any test creates. Modules that need to assert **absolute PUR numbers**
park the counter in their own high range while they create their expenses
and then restore it, by editing the series via
`PUT /api/catalog/series/{id}` with a reserved `next_number`:

- `test_exports.py` → parks at **70001**
- `test_analytics_commercial.py` → **80001** (restores right afterwards)
- `test_import_endpoints.py` → claims **PUR90001**
- `test_filters.py` is the only one that asserts the absolute sequence from
  `PUR00001` (which is why the others leave that low range to it)

### Test files

`test_smoke.py` (end-to-end flow), `test_account_flows.py`, `test_accounting.py`,
`test_admin_panel.py`, `test_analytics_commercial.py`, `test_analytics_finance.py`,
`test_exports.py`, `test_filters.py`, `test_import_endpoints.py`,
`test_import_wizard.py`, `test_org_delete.py`, `test_orgs.py`,
`test_payment_methods.py`, `test_payroll.py`, `test_payroll_auto.py`,
`test_personal_flow.py`, `test_personal_orgs.py`, `test_quotes.py`,
`test_recon_candidates.py`, `test_recon_historical_auto.py`, `test_recon_v2.py`,
`test_recurring.py`, `test_search.py`, `test_services.py`, `test_share_links.py`,
`test_storage_s3.py` (uses `moto` to mock S3), `test_tenancy_isolation.py`,
`test_treasury.py`, `test_worker_tenancy.py`.

---

## Code conventions

- **Comments and docstrings in English**, even though the UI and user-facing
  messages are in Spanish. Business/UI literals may be localized.
- **UUID v7 primary keys** (`uuid6.uuid7`) via the `GUID` `TypeDecorator`
  (`app/db/base.py`): stored as `BINARY(16)` in MySQL and as `CHAR(32)` hex
  in SQLite, and being *time-ordered* they avoid InnoDB index fragmentation.
  Use the `UUIDPrimaryKeyMixin` and `TimestampMixin` mixins.
- **Money as `Decimal` end to end**, serialized as a *string* in the API JSON
  (never `float`).
- **Multi-tenancy via ContextVar** (`app/db/tenancy.py`): `get_current_user`
  resolves the membership and sets the tenant, so every ORM query is
  auto-filtered by organization. To operate outside a tenant there are
  `tenant_context(org_id)` and `untenanted()`.
- **Hierarchical roles** `admin > accountant > readonly` (the `accountant` is the
  accountant: reads, categorizes, reconciles and exports). The effective role is the
  one from the **membership** in the active organization; `is_superadmin` is a
  separate global flag for the `/admin` panel.
- **Ruff** with `line-length = 110`, `target-version = "py315"`, rules
  `E,F,I,UP,B,ASYNC`, and it ignores `B008` (because of `Depends()` in FastAPI defaults).
- **The MySQL schema is created by Alembic migrations**, applied by the
  `migrate` service; the *lifespan* `create_all` only runs with SQLite (dev and
  tests). See «Changing the DB schema» above and `docs/deployment.md`.

---

## Demo seeder (`scripts/seed_demo.py`)

Populates the whole platform **through the public API** with a clearly fictional,
US-flavored dataset (movie/comic-style names:
Globex, Initech, Stark, Umbrella, Pied Piper…), designed so that screenshots
are safe to share. Demo company: «Acme Software Inc.».

```bash
# With the Docker stack up, from the compose folder
docker compose exec api python scripts/seed_demo.py

# From a checkout, against another URL/credentials
cd backend
CUBEBOOKS_URL=http://localhost:3000 \
CUBEBOOKS_EMAIL=admin@example.com CUBEBOOKS_PASSWORD=... \
    uv run python scripts/seed_demo.py
```

- **`INFRA-01` sentinel:** it refuses to run twice against the same
  organization by checking whether the service with code `INFRA-01` already exists. To
  regenerate from scratch: `docker compose down -v && docker compose up -d`.
- Dates are relative to today: invoices, purchases and transactions over the
  last five months up to the current one, so the dashboard is not empty. The
  recurring templates start in the future, so restarting the worker does not
  generate backdated invoices.
- It creates: 5 customers + 5 suppliers, 6 services, 10 issued invoices + one
  draft + one credit note, 4 quotes (one in each state of the lifecycle), 9 purchases,
  2 bank accounts (Mercury and Chase) with bank statements imported in the Wise
  CSV format + reconciliation, one invoice PDF in the scanner (the AI extracts it
  if `ANTHROPIC_API_KEY` is set), 3 employees with the two previous payslips
  posted and the current month's in draft, and 2 recurring templates.

---

## Next.js 16 notes

> **«This is NOT the Next.js you know.»** This version ships *breaking changes*:
> APIs, conventions and file structure may differ from what you know.
> **Read the relevant guide in `node_modules/next/dist/docs/` before
> writing code** and heed the *deprecation* warnings.

Practical gotchas that already affect the project:

- Page **`params` are Promises**: you must resolve them (e.g. with
  `use()` in client components) in the dynamic `[id]` / `[token]` routes.
- `next.config.ts` uses `output: "standalone"` (minimal Docker image) and the
  `/api/:path*` *rewrite* is baked in at build time (the frontend image
  sets `API_URL` as `ARG`/`ENV`, see `frontend/Dockerfile`).

---

## Backend module map (`backend/app/modules/*`)

| Module | Responsibility |
| --- | --- |
| `auth` | Login/refresh/logout with JWT in a cookie, `/me`, TOTP (2FA), password change/forgot/reset and email verification. Also `users_router`. |
| `orgs` | Organizations, memberships (per-organization role), invitations (including public token-based endpoints for `/invite/*`), organization switching and deletion. |
| `admin` | *Cross-organization* management of users and organizations. `superadmin` only. |
| `settings` | Business configuration: settings registry/values, SMTP/IMAP accounts (Fernet-encrypted credentials), PDF and email templates, feature flags, company logo. |
| `catalog` | Taxes, categories, number series and payment methods — all editable from the panel. |
| `contacts` | Customers and suppliers: create/edit, archive, per-contact summary. |
| `services` | Catalog of services/products: reusable lines for invoices and quotes. |
| `invoicing` | Sales invoices and credit notes: draft → issue (sequential, immutable numbering) → PDF → send → void; import preserving numbering. |
| `quotes` | Quotes: they reuse the invoicing machinery (lines, totals, PDF) but **never** post to the books. Lifecycle draft → issued → sent → accepted/rejected → convert. |
| `expenses` | Purchases and AI invoice scanner: upload PDF/email → Anthropic extraction → review inbox → approve/reject; manual entry and import. |
| `banking` | Bank accounts, import profiles, CSV bank statement import (preview + commit), batches and transactions. |
| `banking/wizard` | *File-first* import wizard (preview / validate / commit). |
| `recon` | Reconciliation engine (deterministic cascade with *scoring*): `run`, accept historical matches, manual *match*/*unmatch*, candidates, rules. |
| `accounting` | Chart of accounts, journal, per-account general ledger and trial balance. `Decimal` amounts. |
| `treasury` | Account balance summary, monthly cashflow and payments view built from the reconciliation links. |
| `reports` | Dashboard and reports for the accountant: spending summary, tax summary (quarterly IGI), P&L and CSV exports. |
| `reports/finance` | Financial analytics: P&L, balance sheet and trial balance (`/analytics/finance`). |
| `reports/commercial` | Commercial analytics: sales, purchases and bank flows (`/analytics/commercial`). |
| `payroll` | Employees, payroll *runs* with individual payslips, aggregate journal entry on confirmation and payslip PDFs. |
| `recurring` | Recurring invoice templates + run history (materialization is triggered by the worker cron). |
| `exports` | XLSX/CSV/PDF exports of invoices and expenses (Holded-style layout). |
| `ai` | AI *jobs* ledger: visibility and monthly cost control of Anthropic spend. |
| `search` | Unified omni-search across the main entities of the active organization. |

The **arq worker** (`app/workers/main.py`) runs expense document extraction
(`extract_expense_document`) and three crons: IMAP mailbox *polling* (every
2 min), recurring invoice materialization (minute 5) and automatic monthly
payroll (06:10).

---

## Frontend routes (`frontend/app`)

All routes of the authenticated app hang off the `(app)` group (layout with
sidebar and organization selector):

- `/` — Home (dashboard)
- `/invoices`, `/invoices/new`, `/invoices/[id]`
- `/invoices/recurring`, `/invoices/recurring/new`, `/invoices/recurring/[id]`
- `/quotes`, `/quotes/new`, `/quotes/[id]`
- `/purchases`, `/purchases/new`, `/purchases/scanner` · `/expenses`
- `/contacts`, `/contacts/[id]`
- `/services`, `/services/new`, `/services/[id]`
- `/banking`, `/banking/import`
- `/recon`
- `/treasury`, `/treasury/cashflow`, `/treasury/payments`
- `/accounting/chart`, `/accounting/journal`, `/accounting/ledger`
- `/analytics` + `/analytics/{sales,purchases,bank-flows,pnl,balance,trial-balance}`
- `/reports/spending`
- `/payroll`, `/payroll/[id]`, `/payroll/employees(/new,/[id])`
- `/settings`, `/taxes`, `/admin`

Public routes (outside the `(app)` group): `/login`, `/forgot-password`,
`/reset-password/[token]`, `/verify-email/[token]`, `/invite/[token]`,
`/share/[token]`.
