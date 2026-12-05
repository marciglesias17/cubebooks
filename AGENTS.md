# AGENTS.md

Guidance for coding agents working on CubeBooks. The full documentation for
humans is in [`docs/`](docs/) (start with [`docs/development.md`](docs/development.md)
and [`docs/architecture.md`](docs/architecture.md)); this file is the short
operational version. The frontend has its own notes in
[`frontend/AGENTS.md`](frontend/AGENTS.md).

## What this is

Self-hosted accounting, invoicing and treasury for small companies (IGI tax,
double-entry bookkeeping on the PGC chart of accounts, multi-organization).

- **Backend** (`backend/`): Python 3.15, FastAPI, SQLAlchemy 2.1 async, Alembic,
  arq + Redis for background jobs. MySQL 9.7 in Docker, SQLite in dev and tests.
- **Frontend** (`frontend/`): Next.js 16, React 19, shadcn/ui, Tailwind 4.
- **Runtime**: Docker Compose (`docker-compose.yml`) behind Caddy. `setup.sh`
  writes a `.env` with random secrets.

```
backend/app/
  core/       config (CUBEBOOKS_* env), deps (auth + tenant context), security, crypto (Fernet)
  db/         base (GUID, mixins), tenancy (TenantMixin + listener), models/, migrate.py
  modules/    one package per domain: router.py + service code (invoicing, banking, recon, ...)
  mcp/        MCP server
  workers/    arq jobs and crons (IMAP polling, recurring invoices, payroll)
backend/alembic/versions/   schema migrations
backend/scripts/            new_migration.sh, import_holded.py, seed_demo.py
frontend/app/(app)/         authenticated routes, one folder per section
docs/                       user and developer documentation
```

## Commands

Backend, from `backend/`:

```bash
uv sync
uv run ruff check .
uv run pytest -q                      # ~600 tests, about a minute; SQLite, no Redis or MySQL needed
uv run pytest -q tests/test_quotes.py # a single file
```

Frontend, from `frontend/`:

```bash
npm ci
npx tsc --noEmit
npm run lint
npm run build
```

Full stack: `./setup.sh --yes --up` (http://localhost:8080), then
`docker compose up -d --build` to run your local changes.

CI (`.github/workflows/ci.yml`) runs ruff + pytest and tsc + eslint. All four
must pass before a change is done.

## Conventions

- **Language:** the UI copy is Spanish. Code, comments, docstrings, docs and
  commit messages are English. API error strings are mostly English; match the
  module you are editing.
- **Primary keys:** UUIDv7 on every table, through the `GUID` type and the
  `UUIDPrimaryKeyMixin` / `TimestampMixin` mixins in `app/db/base.py`. Never
  autoincrement.
- **Money:** `Decimal` end to end, serialized as a string with two decimals.
  Never `float`.
- **Enums:** `StrEnum`.
- **New endpoints:** follow the neighbouring module. `app/modules/invoicing/router.py`
  is the reference for routes, guards and naming.
- **Ruff:** line length 110, rules `E,F,I,UP,B,ASYNC` (`B008` ignored for
  FastAPI `Depends()`).

## Multi-tenancy

Organization isolation is enforced in the ORM, not in each query:

- Business models inherit `TenantMixin` (`app/db/tenancy.py`). A
  `do_orm_execute` listener adds `WHERE organization_id = <active org>` to every
  SELECT on them, and inserts take the organization from a `ContextVar`.
- `get_current_user` resolves the membership and sets the tenant, so every
  authenticated endpoint already runs inside the active organization.
- Code outside a request (workers, scripts, seeds) must wrap its work in
  `tenant_context(org_id)`. `untenanted()` is only for bootstrap and cross-org
  sweeps; every use is a security review point.
- `Organization`, `OrganizationMember` and `User` are global, not tenant-scoped.
- The active organization is stored on the user row
  (`users.active_organization_id`). A script that switches organizations as a
  real user also switches what that user sees in the browser. Use a dedicated
  user, or switch back when done.

## Schema changes

MySQL is managed only by Alembic. The `migrate` service (`python -m app.db.migrate`)
applies pending migrations before `api` and `worker` start. `create_all` only
runs on SQLite.

1. Change the model in `backend/app/db/models/`.
2. `backend/scripts/new_migration.sh "what changes"` generates the migration
   without Docker or a real database.
3. Review it: defaults for existing rows, renames that Alembic sees as
   drop + create, data backfills.
4. `uv run pytest -q tests/test_migrations.py` fails if models and migrations
   disagree.
5. Commit the model and the migration together.

`0009_baseline.py` is the frozen baseline. Never edit it or any migration that
has already been released; add a new one.

## Tests

`tests/conftest.py` sets up one SQLite database and one `TestClient` for the
whole session (admin `admin@example.com` / `test-password-123`, arq queue
stubbed). Because the database is shared:

- Each test module that creates documents uses its own distant fiscal years
  (2030, 2032, 2044, ...). Pick an unused year for new modules.
- The `PUR` purchase series never resets, so modules that assert absolute
  purchase numbers park its counter in a reserved range and restore it.
- Leave the client logged in as the bootstrap admin in its original organization.

## Deployment notes

- `api`, `worker` and `migrate` run the same backend image; `web` is a separate
  image. Rebuild both after backend and frontend changes.
- `CONFIG_MASTER_KEY` encrypts the SMTP/IMAP credentials stored in the database.
  It must never change or get lost.
- Cookies are `Secure` when `PUBLIC_URL` is `https`.
- Caddy's automatic TLS needs the domain to point straight at the server (no
  proxying CDN in front).
- The Next.js `/api` rewrite has a 180 s timeout because large reconciliations
  and imports take longer than the default.

## Commits

- Write plain, human-style commit messages in English.
- Do not add AI attribution trailers such as `Co-Authored-By`.
- Never commit `.env` files, secrets, real customer data or local agent files.
