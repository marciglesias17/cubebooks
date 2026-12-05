# Configuration

CubeBooks deliberately splits configuration into **two distinct layers**:

1. **INFRA — environment variables.** Only what is essential to boot: secrets,
   database URL, storage backend, `public_url`… It is read at startup
   and does not change at runtime. File: `backend/app/core/config.py` (`InfraSettings`).
2. **BUSINESS — database.** Everything editable from the panel: company data,
   AI settings, reconciliation, invoicing, payroll… It lives in the `settings` table
   (scoped by organization), with an in-process cache invalidated through Redis pub/sub.
   File: `backend/app/core/settings_service.py`.

Rule of thumb: **if you need it to boot or it is an infrastructure secret, it goes in
env. If the user/accountant would change it from the app, it goes in the database.**

Reference files: `backend/app/core/config.py`,
`backend/app/core/settings_service.py`, `backend/app/core/crypto.py`, `.env.example`,
`docker-compose.yml`.

---

## 1. INFRA configuration (environment variables)

`InfraSettings` (Pydantic `BaseSettings`) uses `env_prefix="CUBEBOOKS_"`,
`env_file=".env"` and `extra="ignore"`. That is, **each field is read from the
variable `CUBEBOOKS_<UPPERCASE_NAME>`**. It is cached with `@lru_cache` via `get_infra()`.

### Variables read by the app (`CUBEBOOKS_*`)

| Environment variable | Field | Default | Purpose |
|---------------------|-------|-------------|-----------|
| `CUBEBOOKS_DATABASE_URL` | `database_url` | `sqlite+aiosqlite:///./cubebooks.db` | Async SQLAlchemy URL. In prod: `mysql+aiomysql://…`. |
| `CUBEBOOKS_REDIS_URL` | `redis_url` | `redis://localhost:6379/0` | Redis: arq broker + settings invalidation pub/sub. |
| `CUBEBOOKS_SECRET_KEY` | `secret_key` | `dev-secret-change-me-dev-secret-change-me` | JWT signing key (HS256). **Mandatory in prod.** |
| `CUBEBOOKS_CONFIG_MASTER_KEY` | `config_master_key` | `""` | Fernet key used to encrypt business secrets in the DB. If empty in dev, it is **derived** from `secret_key`; **mandatory in prod**. |
| `CUBEBOOKS_DOCS_PATH` | `docs_path` | `./data/docs` | Local storage path for documents/binaries. |
| `CUBEBOOKS_STORAGE_BACKEND` | `storage_backend` | `local` | Storage backend: `local` or `s3` (any S3-compatible service). |
| `CUBEBOOKS_S3_BUCKET` | `s3_bucket` | `""` | S3 bucket (if `storage_backend=s3`). |
| `CUBEBOOKS_S3_ENDPOINT_URL` | `s3_endpoint_url` | `""` | S3 endpoint. Empty = AWS; set it for Wasabi/R2/MinIO. |
| `CUBEBOOKS_S3_REGION` | `s3_region` | `""` | S3 region. `"auto"` works for Cloudflare R2. |
| `CUBEBOOKS_S3_ACCESS_KEY_ID` | `s3_access_key_id` | `""` | S3 access key ID. |
| `CUBEBOOKS_S3_SECRET_ACCESS_KEY` | `s3_secret_access_key` | `""` | S3 secret access key. |
| `CUBEBOOKS_S3_PREFIX` | `s3_prefix` | `docs/` | Key prefix inside the bucket. |
| `CUBEBOOKS_ANTHROPIC_API_KEY` | `anthropic_api_key` | `""` | Anthropic API key (infra default; can be overridden from the DB settings). |
| `CUBEBOOKS_ENVIRONMENT` | `environment` | `dev` | `dev` or `prod`. In `prod`, `secret_key` and `config_master_key` become mandatory. |
| `CUBEBOOKS_CORS_ORIGINS` | `cors_origins` | `["http://localhost:3000"]` | Origins allowed by CORS (JSON list). |
| `CUBEBOOKS_PUBLIC_URL` | `public_url` | `http://localhost:3000` | Public URL of the frontend: invitation/email links **and** the source of the cookies' `Secure` flag (see note). |
| `CUBEBOOKS_TURNSTILE_SECRET` | `turnstile_secret` | `""` | Cloudflare Turnstile secret for login. |
| `CUBEBOOKS_TURNSTILE_SITEKEY` | `turnstile_sitekey` | `""` | Public key of the widget. The bot check is enforced only with both secret **and** key. |
| `CUBEBOOKS_ACCESS_TOKEN_MINUTES` | `access_token_minutes` | `15` | Lifetime of the access JWT (minutes). |
| `CUBEBOOKS_REFRESH_TOKEN_DAYS` | `refresh_token_days` | `14` | Lifetime of the refresh JWT (days). |

> **Note on `public_url` + Safari.** The `Secure` flag of the auth cookies is derived from
> `public_url.startswith("https")`, not from the environment. Safari drops `Secure` cookies
> over plain `http`, which used to break login. Behind the HTTPS proxy `public_url` is
> `https://…` and the flag is enabled. See [architecture.md](architecture.md) §4.

### Variables read outside `InfraSettings`

These three are read **directly with `os.environ`** in `backend/app/seeds.py` (they are not
fields of `InfraSettings`, and because of `extra="ignore"` it would ignore them anyway):

| Environment variable | Default | Purpose |
|---------------------|-------------|-----------|
| `CUBEBOOKS_ADMIN_EMAIL` | `admin@example.com` | Email of the bootstrap admin (first boot). |
| `CUBEBOOKS_ADMIN_PASSWORD` | *(generated)* | Password of the bootstrap admin; if missing, it is generated and **logged once**. |
| `CUBEBOOKS_DEFAULT_ORG` | `Mi Empresa` | Name of the default organization created at bootstrap. |

### `docker-compose` / `.env` variables (indirection)

`docker-compose.yml` takes **unprefixed** variables from the host's `.env` and maps them to
the container's `CUBEBOOKS_*`. When deploying you edit the `.env` (see `.env.example`),
not the `CUBEBOOKS_*` variables directly:

| Variable in `.env` | Maps to / use | Notes |
|--------------------|---------------|-------|
| `PUBLIC_URL` | `CUBEBOOKS_PUBLIC_URL`, `CUBEBOOKS_CORS_ORIGINS`, `CUBEBOOKS_OAUTH_ISSUER` and `CUBEBOOKS_MCP_PUBLIC_URL` (`$PUBLIC_URL/api/mcp`) | Single source for the external address: `https://domain` or `http://localhost:8080`. If unset, it falls back to `https://$DOMAIN`. Changing it invalidates the MCP tokens. |
| `DOMAIN` | Caddy's `SITE_ADDRESS` (by default) | Domain with automatic HTTPS. |
| `SITE_ADDRESS` | Caddy site address | Optional; `:80` for HTTP without a domain (local mode). |
| `HTTP_PORT`, `HTTPS_PORT` | Ports published by `proxy` | 80 and 443 by default. |
| `CUBEBOOKS_VERSION` | Tag of the GHCR images | `latest` by default. |
| `MYSQL_PASSWORD` | MySQL password + `CUBEBOOKS_DATABASE_URL` + backup | Mandatory. |
| `MYSQL_ROOT_PASSWORD` | MySQL root | Mandatory. |
| `SECRET_KEY` | `CUBEBOOKS_SECRET_KEY` | Mandatory. `openssl rand -hex 32`. |
| `CONFIG_MASTER_KEY` | `CUBEBOOKS_CONFIG_MASTER_KEY` | Mandatory. Fernet key. **See the warning at the end.** |
| `ANTHROPIC_API_KEY` | `CUBEBOOKS_ANTHROPIC_API_KEY` | Optional (AI invoice extraction). |
| `TURNSTILE_SECRET`, `TURNSTILE_SITEKEY` | `CUBEBOOKS_TURNSTILE_SECRET`, `CUBEBOOKS_TURNSTILE_SITEKEY` | Login bot check. Enforced only with both; with the secret but no key it is ignored and a warning is logged. The public key reaches the login page through `GET /api/auth/config`. |
| `STORAGE_BACKEND`, `S3_*` | `CUBEBOOKS_STORAGE_BACKEND`, `CUBEBOOKS_S3_*` | Only if S3 is used. |
| `DEFAULT_ORG` | `CUBEBOOKS_DEFAULT_ORG` | Optional. |
| `ADMIN_EMAIL` | `CUBEBOOKS_ADMIN_EMAIL` | First admin's credentials. |
| `ADMIN_PASSWORD` | `CUBEBOOKS_ADMIN_PASSWORD` | `setup.sh` generates it. |

`setup.sh` writes the `.env` with everything mandatory already filled in (see
[deployment.md](deployment.md)).

In addition, the `web` service receives `API_URL=http://api:8000`, which Next.js uses in its
`/api` *rewrite* (see [architecture.md](architecture.md) §8). `CUBEBOOKS_ENVIRONMENT`
is fixed to `prod` in the compose file and `CUBEBOOKS_DOCS_PATH` to `/data/docs`.

---

## 2. BUSINESS configuration (settings registry in the DB)

`backend/app/core/settings_service.py` implements a **typed key/value registry**.
Each key is declared in `SETTINGS_REGISTRY` with a Pydantic model and a **default
in code**, so the app boots with an empty `settings` table and each key is
materialized the first time it is saved.

### How it works

- **Storage**: `Setting` table with a **composite PK `(organization_id, key)`**. The
  value is JSON validated against the Pydantic model.
- **Per-organization scoping**: `get_setting(db, key)` / `put_setting(...)` take the
  organization from the tenant ContextVar (`require_current_org()`), so
  callers keep the simple `get_setting(db, key)` signature.
- **In-process cache**: `_cache` dictionary indexed by `(org, key)`.
- **Invalidation via Redis pub/sub**: `put_setting` publishes the modified key on the
  `cubebooks:settings:invalidate` channel. Every process (API and workers) runs
  `run_invalidation_listener`, which on receiving the message **drops its local cache** —
  so everyone sees the change at runtime. The broadcast is **best-effort**: if Redis is
  down it does not block the change (workers pick it up when their cache expires).
- **Panel**: `GET /settings/registry` exposes each key's JSON Schema so that the
  panel can render forms; `GET/PUT /settings/values/{key}` read/write
  (`admin` only). An invalid value produces a 422 through Pydantic validation.

### Registry keys and their fields

`SETTINGS_REGISTRY = {company, ai, reconciliation, invoicing, payroll}`.

#### `company` — `CompanySettings`

| Field | Default | Purpose |
|-------|-------------|-----------|
| `legal_name` | `"Mi Empresa"` | Legal name. |
| `tax_id` | `""` | NRT (Andorran tax registration number). |
| `address` | `""` | Registered address. |
| `country` | `"AD"` | Country. |
| `base_currency` | `"EUR"` | Base currency. |
| `logo_document_id` | `None` | Id of the `Document` holding the logo (uploaded via `POST /settings/company/logo`). |
| `invoice_footer` | `""` | Footer text on invoices. |
| `pdf_accent_color` | `"#1a3a6b"` | Accent color (headings/total) in the PDFs. |
| `languages` | `["es", "ca", "en"]` | Languages available for documents. |

#### `ai` — `AISettings`

| Field | Default | Purpose |
|-------|-------------|-----------|
| `model` | `"claude-opus-4-8"` | Anthropic model used for extraction. |
| `monthly_budget_eur` | `50.0` | Monthly AI budget (€); the worker checks the budget before extracting. |
| `confidence_review_threshold` | `0.85` | Below this confidence, the document is flagged for careful review (`low_confidence`). |
| `extra_instructions` | `""` | Extra instructions, appended **after** the cached system prefix. |

#### `reconciliation` — `ReconciliationSettings`

| Field | Default | Purpose |
|-------|-------------|-----------|
| `date_window_days` | `21` | Time window for matching a document and a bank transaction. |
| `amount_tolerance_abs` | `2.0` | Absolute amount tolerance (€). |
| `amount_tolerance_pct` | `1.0` | Relative amount tolerance (%). |
| `fuzzy_auto_threshold` | `92.0` | Minimum 0-100 score to **auto-match**. |
| `fuzzy_margin` | `8.0` | Minimum lead over the 2nd candidate to auto-match. |
| `suggest_threshold` | `70.0` | Minimum score to **suggest** (without auto-matching). |
| `detect_transfers` | `True` | Match opposite bank transactions between own accounts (internal transfers). |
| `group_matching` | `True` | One payment covering several documents. |
| `match_settled` | `False` | Offer already-paid documents (migrated backlogs) as suggestions. |
| `auto_match_settled` | `True` | Auto-link unambiguous historical matches (requires `match_settled`). |

#### `invoicing` — `InvoicingSettings`

| Field | Default | Purpose |
|-------|-------------|-----------|
| `default_payment_terms_days` | `30` | Default payment term (days). |
| `overdue_reminders_enabled` | `False` | Enable reminders for overdue invoices. |
| `reminder_after_days` | `7` | Days after the due date for the reminder. |

#### `payroll` — `PayrollSettings`

| Field | Default | Purpose |
|-------|-------------|-----------|
| `auto_generate` | `False` | Automatically create the month's payroll draft. |
| `day_of_month` | `25` | From this day on, the cron may generate it. |
| `auto_confirm` | `False` | Post the journal entry without prior review. |

> **Feature flags** (`FeatureFlag`, also PK `(organization_id, key)`) are a
> mechanism separate from the settings registry: per-organization on/off booleans
> (`email_ingestion`, `ai_extraction`, `recon_suggestions`, `reminders`), managed
> through `GET/PUT /settings/flags`.

---

## 3. Encrypted secrets in the database (Fernet)

`backend/app/core/crypto.py`. **Business secrets** (SMTP password, IMAP
secret, integration API keys) are stored encrypted in the DB with **Fernet**, using
`CUBEBOOKS_CONFIG_MASTER_KEY`:

- `encrypt_secret(plain)` / `decrypt_secret(token)` — encrypt/decrypt with the
  master key.
- **Dev derivation**: if `config_master_key` is empty and `environment != prod`, a key is
  derived from `secret_key` (`base64(sha256(secret_key))`) so the app can boot
  without any configuration. In `prod` with an empty key, it **raises** `RuntimeError`
  ("CONFIG_MASTER_KEY is mandatory in production").
- **Write-only towards the frontend**: responses never return the secret in clear text;
  they show the constant `MASKED = "••••••••"`. When editing SMTP/IMAP, the secret is only
  rewritten if a new one is sent; if the field arrives empty, the existing one is kept
  (see `settings/router.py`). There are connectivity *test* endpoints (SMTP/IMAP) that
  decrypt the secret on the server without exposing it.

### Critical warning: do not change `CONFIG_MASTER_KEY`

`CONFIG_MASTER_KEY` **must never change** once in use. Fernet encrypts with that key;
if you change it (or lose it), **all encrypted rows become unrecoverable**:
SMTP/IMAP passwords and integration keys can no longer be decrypted and must be
re-entered. Keep it backed up **separately** from the rest of the `.env`
(`.env.example` itself warns about this). Changing `SECRET_KEY` "invalidates sessions";
changing `CONFIG_MASTER_KEY` "breaks data".
