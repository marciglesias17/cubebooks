# Architecture

This document describes the CubeBooks architecture from top to bottom: the stack and
why it was chosen, the container topology, the lifecycle of a request, authentication
and the backend's cross-cutting pieces (GUID primary key, `Base`/mixins, domain errors
and auditing).

Reference files: `backend/app/main.py`, `backend/app/core/{config,deps,security,errors,audit}.py`,
`backend/app/db/{base,session,tenancy}.py`, `frontend/next.config.ts`, `docker-compose.yml`, `Caddyfile`.

---

## 1. The stack and why

| Layer | Technology | Reason |
|-------|------------|--------|
| API | **FastAPI** (Python 3.15) | Typing with Pydantic, native `async`/`await`, automatic OpenAPI. |
| ORM | **SQLAlchemy 2.1 async** | `AsyncSession`, typed declarative mapping (`Mapped[...]`), and the hook point for multi-tenancy (see below). |
| Database | **MySQL 9.7** (prod), **SQLite** (dev/tests) | MySQL for production; SQLite in tests to start without infrastructure. The code is agnostic thanks to the `GUID` type. |
| Queue / cache | **arq + Redis** | Background task worker (AI extraction, mail/payroll/recurring cron) and settings cache invalidation via pub/sub. |
| Frontend | **Next.js 16 + shadcn/ui** | SSR/routing and components; acts as a same-origin proxy to `/api`. |
| Proxy | **Caddy 2** | TLS termination with automatic HTTPS and traffic splitting between `web` and `api`. |

The API exposes its OpenAPI documentation at `/api/openapi.json` and a **Scalar** UI at
`/api/docs` (Swagger/Redoc are disabled: `docs_url=None, redoc_url=None`).

---

## 2. Container topology

`docker-compose.yml` defines eight services. `api`, `worker` and `migrate` share the
**same backend image** (built once from `./backend`, or pulled from GHCR) and the same
environment block (YAML anchor `&backend-env`); `worker` starts with
`command: ["arq", "app.workers.main.WorkerSettings"]` and `migrate` is a one-shot
service (`python -m app.db.migrate`).

```
                          Internet (443/80)
                                │
                                ▼
                    ┌───────────────────────┐
                    │   proxy  (Caddy 2)     │  automatic TLS for $DOMAIN
                    │  handle /api/* → api   │
                    │  handle /*     → web   │
                    └─────────┬─────────┬────┘
                              │         │
                  /api/*      │         │  everything else
                              ▼         ▼
                    ┌──────────────┐  ┌──────────────┐
                    │  api         │  │  web         │
                    │  FastAPI     │  │  Next.js 16  │
                    │  (uvicorn)   │  │  standalone  │
                    │  :8000       │  │  :3000       │
                    └───┬─────┬────┘  └──────┬───────┘
                        │     │              │ rewrite /api → api:8000
                        │     │              │ (same origin; mainly in dev)
                        │     └──────────────┘
                        │
             ┌──────────┼───────────────┐
             ▼          ▼               ▼
      ┌────────────┐ ┌────────────┐ ┌────────────────┐
      │  db        │ │  redis     │ │  docs-data     │
      │  MySQL 9.7 │ │  8.12      │ │  (volume)      │
      │  :3306     │ │  :6379     │ │  PDFs/binaries │
      └─────┬──────┘ └─────┬──────┘ └────────────────┘
            │              │
            │              │  (task broker + settings pub/sub)
            ▼              ▼
      ┌──────────────────────────┐
      │  worker  (arq)           │  same image as api
      │  extract_expense_document│  + cron: mail / recurring / payroll
      └──────────────────────────┘

      ┌──────────────────────────┐
      │  backup  (mysql:9.7)     │  mysqldump | gzip every 24 h → ./backups
      │                          │  30-day retention (find -mtime +30 -delete)
      └──────────────────────────┘
```

Persistent volumes: `mysql-data`, `redis-data`, `docs-data` (binaries/PDFs, mounted on
`api` and `worker` at `/data/docs`) and `caddy-data` (certificates). The `backup`
service mounts the host's `./backups`.

Startup dependencies (`depends_on` + healthchecks): `migrate` waits for `db` to be
healthy and exits after bringing the schema up to date; `api` waits for `migrate` to
finish successfully (`service_completed_successfully`) and for `redis`; `worker`, `web`
and `proxy` wait for `api` to respond at `/api/health`.

---

## 3. Request lifecycle

```
Browser ──HTTPS──▶ Caddy ──┬─ /api/*  ──▶ FastAPI (api:8000)
                           └─ the rest ──▶ Next.js (web:3000)
```

1. **Caddy** terminates TLS for `$DOMAIN` and splits traffic: `handle /api/*` goes
   **directly** to `api:8000`; the rest goes to `web:3000` (`Caddyfile`).
2. **Next.js** also declares a *rewrite* `"/api/:path*" → "${API_URL}/api/:path*"`
   (`next.config.ts`, `API_URL=http://api:8000` in prod). This keeps the auth cookies
   **same-origin** in development (where there is no Caddy) and works as a safety net;
   in production Caddy already intercepts `/api/*` before it reaches Next. The
   *rewrite* raises the proxy timeout to 180 s (`experimental.proxyTimeout`) because
   large reconciliations and imports exceed the 30 s default.
3. **FastAPI** applies `CORSMiddleware` (`allow_origins=get_infra().cors_origins`,
   `allow_credentials=True`), registers the `DomainError` handler and includes all the
   routers under the `/api` prefix.
4. The `get_db` dependency (`app/db/session.py`) opens an `AsyncSession` from
   `async_sessionmaker(engine, expire_on_commit=False)`. The `engine` is created with
   `create_async_engine(database_url, pool_pre_ping=True)`.
5. The query travels to **MySQL** (`aiomysql` driver in prod, `aiosqlite` in dev/tests).
   Every `SELECT` on a model with `TenantMixin` automatically receives the filter
   `organization_id = <active org>` (see [multi-tenancy-and-orgs.md](multi-tenancy-and-orgs.md)).

**Startup** (`lifespan` in `main.py`): on start, `Base.metadata.create_all` runs only
with SQLite (dev and tests); on MySQL the schema is managed by the Alembic migrations
that the `migrate` service applies before the API starts. Then `run_seeds()` runs.

---

## 4. Authentication

Files: `backend/app/core/security.py`, `backend/app/core/deps.py`,
`backend/app/modules/auth/router.py`.

### Passwords and tokens

- **Hash**: Argon2 via `argon2.PasswordHasher` (`hash_password` / `verify_password`).
- **JWT**: signed with **HS256** using `CUBEBOOKS_SECRET_KEY`. There are two types,
  distinguished by a `kind` claim:
  - `access` — lifetime `access_token_minutes` (15 min by default).
  - `refresh` — lifetime `refresh_token_days` (14 days by default).
  - Payload: `sub` (user id), `role`, `kind`, `exp`, `iat`. `decode_token` validates
    that the `kind` matches the expected one.

### httpOnly cookies and the Safari fix

`_set_auth_cookies` (in `auth/router.py`) writes two `httponly`, `samesite="lax"`
cookies:

- `access_token` (root path).
- `refresh_token` with `path="/api/auth/refresh"` — only sent to the refresh endpoint.

The **`Secure` flag is derived from the scheme of `public_url`**, not from the
environment:

```python
secure = infra.public_url.startswith("https")
```

This is deliberate: **Safari drops `Secure` cookies over plain `http`** (even on
localhost), which silently broke login. Behind the HTTPS proxy, `public_url` is
`https://…` and the flag is enabled; in dev over `http` the flag is off and login works.

`logout` deletes both cookies (respecting the refresh `path`). `refresh` reissues the
cookies from a valid `refresh_token`.

### User and organization resolution

`get_current_user` (`core/deps.py`) is the main dependency:

1. `_load_authenticated_user` reads the `access_token` cookie, decodes the JWT and
   loads the `User` (401 if the token is missing, invalid, or the user is deactivated).
2. `_resolve_membership` looks up the `OrganizationMember` for the user's active
   organization; if it does not find it, it falls back to their **first** organization
   by age.
3. `_apply_membership` **heals** the active-organization pointer if it was stale
   (`user.active_organization_id = membership.organization_id`), sets the tenant
   ContextVar (`set_current_org(...)`) and exposes the effective role as
   `user.org_role`.
4. With no membership at all, it returns **403 "No organization membership"**.

Variants:

- `get_current_user_optional_org` — same, but tolerates users **without** a membership
  (returns `org_role=None` and does **not** set a tenant). Used by `/auth/me`, the
  creation of the first organization and the superadmin surface.
- `require_superadmin` — platform guard for `/admin`; it only checks
  `user.is_superadmin`, independent of any membership.

### Roles

Roles are **per organization** (they live on `OrganizationMember`, not on the user).
Hierarchy in `_ROLE_LEVEL`:

```
admin (2) > accountant (1) > readonly (0)
```

- `require_role(minimum)` — dependency factory that compares the effective role
  (`effective_role`: `user.org_role` or, failing that, `user.role`) with the minimum.
- `require_business_org` — module gate: returns **403** if the active organization is
  `personal`. Used by business-only routers (invoicing, payroll, accounting…). Personal
  organizations only get the expense-tracking surface.

`accountant` is the role of the external accountant (gestor): read +
categorize/reconcile/export.

---

## 5. GUID primary key (UUIDv7)

`backend/app/db/base.py` defines a dialect-agnostic **`GUID`** `TypeDecorator`:

- **MySQL** → `BINARY(16)` (16 bytes).
- **Everything else** (SQLite) → `CHAR(32)` (32-character hex).

IDs are generated as **UUIDv7** (`uuid6.uuid7`, exposed as `new_uuid()`). Being
**time-ordered**, they avoid the InnoDB index fragmentation that random UUIDs (v4) as
primary keys would cause. `process_bind_param`/`process_result_value` convert between
`uuid.UUID` and bytes/hex depending on the dialect.

### `Base` and mixins

- `Base` — a bare `DeclarativeBase`.
- `UUIDPrimaryKeyMixin` — `id: Mapped[uuid.UUID]` with `GUID()`, `primary_key`,
  `default=new_uuid`.
- `TimestampMixin` — `created_at` / `updated_at` (`DateTime`), with `default=utcnow` and
  `onupdate=utcnow`. `utcnow()` returns **naive** UTC (`tzinfo=None`) for consistency
  between MySQL and SQLite.
- `TenantMixin` (defined in `db/tenancy.py`) — adds `organization_id`; see the
  multi-tenancy document.

---

## 6. Error handling → problem+json

`backend/app/core/errors.py` defines a family of domain errors that the handler
translates into **RFC 7807**-style responses (`media_type="application/problem+json"`):

| Exception | HTTP | `title` |
|-----------|------|---------|
| `DomainError` (base) | 400 | Bad request |
| `NotFoundError` | 404 | Not found |
| `ConflictError` | 409 | Conflict |
| `PermissionDeniedError` | 403 | Forbidden |
| `InvalidStateError` | 422 | Invalid state |

The body is `{"type": "about:blank", "title": ..., "detail": ...}`. The handler is
registered in `main.py` with `app.add_exception_handler(DomainError, domain_error_handler)`.
(Auth guards still use `HTTPException` directly for 401/403.)

---

## 7. Auditing

`backend/app/core/audit.py` exposes a single helper `audit(db, *, user_id, entity,
entity_id, action, before=None, after=None)` that adds an `AuditLog` row with the
actor, the affected entity and JSON *before*/*after* snapshots. It is called on relevant
mutations (including configuration changes).

`AuditLog` is a **tenant-scoped** model: its `organization_id` is filled by default from
the tenant ContextVar on flush. That is why the platform panel writes its rows with an
**explicit** `organization_id=None` (`_platform_audit` in `admin/router.py`), so
instance-level events are not attributed to the superadmin's active organization. See
[multi-tenancy-and-orgs.md](multi-tenancy-and-orgs.md).

---

## 8. How the frontend proxies `/api`

Two mechanisms, both guaranteeing **same-origin cookies** (essential for
`httponly` + `samesite=lax`):

1. **Production** — Caddy: `handle /api/* { reverse_proxy api:8000 }`. The browser only
   sees `https://$DOMAIN`; Caddy separates API and web internally.
2. **Development / internal** — the Next.js *rewrite* sends `/api/:path*` to
   `API_URL` (`http://api:8000`). In `next dev` there is no Caddy, so this rewrite is
   what acts as the proxy.

In both cases the client never talks to the API on a different origin, so session
cookies travel without CORS or `SameSite` problems.
