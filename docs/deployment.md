# Deployment

CubeBooks can be deployed on any server with Docker and Docker Compose. In
this guide the instance is served at **https://books.example.com**; replace the
domain with your own. This document covers the topology, configuration, data
migration, the daily backup, document storage, schema
migrations and how to upgrade.

---

## Quick install

```bash
git clone https://github.com/marciglesias17/cubebooks.git
cd cubebooks
./setup.sh --domain books.example.com --email you@example.com --up
```

`setup.sh` generates the `.env` with random secrets (`MYSQL_PASSWORD`,
`MYSQL_ROOT_PASSWORD`, `SECRET_KEY`, `CONFIG_MASTER_KEY`, `ADMIN_PASSWORD`),
sets its permissions to 600, prints the administrator credentials and, with
`--up`, starts the stack and waits for the web app to respond. Without `--domain` it installs in
local mode (`http://localhost:8080`, no TLS). It does not overwrite an existing `.env`;
`--force` first saves the old one as `.env.bak-<date>`. Options:
`--domain`, `--email`, `--port`, `--yes`, `--up`, `--build`, `--demo`, `--force`.

With a domain, point its DNS directly at the server and keep ports
80 and 443 open: Caddy issues the certificate on first start.

---

## Container topology (`docker-compose.yml`)

| Service | Image / build | Role |
| --- | --- | --- |
| `db` | `mysql:9.7` | Database. `mysql-data` volume. `mysqladmin ping` healthcheck. |
| `redis` | `redis:8.12-alpine` | arq job queue. `redis-data` volume. |
| `migrate` | backend image | One-shot: `python -m app.db.migrate` brings the schema up to date and exits. `api` and `worker` wait for it to finish successfully (`service_completed_successfully`). |
| `api` | `ghcr.io/marciglesias17/cubebooks-backend` (`build: ./backend`) | FastAPI with `uvicorn` on `:8000`. Healthcheck against `/api/health`. |
| `worker` | the same backend image | Command `arq app.workers.main.WorkerSettings` (AI extraction + IMAP/recurring/payroll crons). |
| `web` | `ghcr.io/marciglesias17/cubebooks-web` (`build: ./frontend`) | Next.js *standalone* on `:3000`. `API_URL=http://api:8000`. |
| `proxy` | `caddy:2.11` | Reverse proxy + automatic TLS. Publishes `HTTP_PORT`/`HTTPS_PORT` (80/443). `caddy-data` volume. |
| `backup` | `mysql:9.7` | Daily `mysqldump` and documents tarball in `./backups`. |

Named volumes: `mysql-data`, `redis-data`, `docs-data`, `caddy-data`.

### Images: pull or build

`api`, `worker` and `migrate` use **the same** backend image, and `web` has its own.
`api` and `web` carry both `image:` and `build:`, so `docker compose up -d`:

1. If the image already exists locally, uses it (no pull, no build).
2. Otherwise, tries to pull it from GHCR (amd64 and arm64).
3. If it does not exist there or there is no network, builds it from `./backend` or `./frontend`.

`worker` and `migrate` have `pull_policy: never`: they use the image that `api` has
pulled or built. The backend image is built only once.
`CUBEBOOKS_VERSION` (default `latest`) selects the tag; `docker compose
build` forces a local build and `docker compose up -d --build` builds and
starts. The images are published by the `.github/workflows/images.yml` workflow on
every push to `main` (`edge`, `sha-<short>`) and on every `vX.Y.Z` tag (`X.Y.Z`,
`X.Y`, `latest`).

### Proxy and automatic TLS (Caddy + Let's Encrypt)

`Caddyfile`:

```caddy
{$SITE_ADDRESS} {
	encode gzip
	# OAuth discovery at the root (/.well-known/...) -> api
	handle /api/* {
		reverse_proxy api:8000
	}
	handle {
		reverse_proxy web:3000
	}
}
```

`SITE_ADDRESS` defaults to `${DOMAIN}`: Caddy obtains the certificate via ACME
(Let's Encrypt) and persists it in `caddy-data`. In local mode it is `:80` (plain
HTTP, no TLS).

> ⚠️ **The DNS A record must point DIRECTLY at the server.** If you put Cloudflare
> in front with proxying enabled (**orange cloud**), the ACME HTTP-01 challenge is
> intercepted by Cloudflare and Caddy cannot issue the certificate. Keep the
> record **DNS-only (grey cloud)** — at least during issuance/renewal.

---

## The `.env` file

It is written by `setup.sh`; you can also copy `.env.example` and fill it in. Keys:

| Variable | Notes |
| --- | --- |
| `PUBLIC_URL` | Public URL, `https://books.example.com` or `http://localhost:8080`. Single source for links, CORS, OAuth issuer and MCP URL. **Do not change it while MCP clients are connected**: it is embedded in their tokens. |
| `DOMAIN` | Domain Caddy serves over HTTPS. |
| `SITE_ADDRESS` | Optional. Defaults to `DOMAIN`; `:80` for HTTP without a domain. |
| `HTTP_PORT` / `HTTPS_PORT` | Host ports published by Caddy (80/443 by default). |
| `CUBEBOOKS_VERSION` | Image tag (`latest` or a version, e.g. `1.2.0`). |
| `MYSQL_PASSWORD` / `MYSQL_ROOT_PASSWORD` | MySQL credentials. |
| `SECRET_KEY` | JWT signing key. `openssl rand -hex 32`. |
| `CONFIG_MASTER_KEY` | **Fernet key — MUST BE KEPT STABLE.** Encrypts the SMTP/IMAP credentials stored in the database. |
| `ANTHROPIC_API_KEY` | AI invoice extraction (optional). |
| `TURNSTILE_SITEKEY` / `TURNSTILE_SECRET` | Login bot check with Cloudflare Turnstile. Enforced only if both are set. |
| `ADMIN_EMAIL` / `ADMIN_PASSWORD` | First-start admin (only if the database has no users). |
| `DEFAULT_ORG` | Name of the default organization. |
| `STORAGE_BACKEND` + `S3_*` | Document storage (see below). Optional. |

Compose also sets `CUBEBOOKS_ENVIRONMENT=prod` and `CUBEBOOKS_DOCS_PATH=/data/docs`.
Cookies are marked `Secure` only if `PUBLIC_URL` starts with `https`.

> ⚠️ **Back up `CONFIG_MASTER_KEY` separately** (password manager + offline
> copy). Without it, the encrypted credentials in the database are unrecoverable and
> you would have to re-enter every mailbox/SMTP account. Never regenerate it on an
> instance that has data.

---

## Manual start

This is equivalent to what `setup.sh --up` does:

1. Get the code (clone or `.zip`) and enter the directory.
2. Copy `.env.example` to `.env` and fill it in.
3. `docker compose up -d`. `migrate` creates or updates the schema and then
   `api`, `worker`, `web` and `proxy` start.

A `docker-compose.override.yml` (ignored by git) is only for local
development; leave it out on a server, so that only the `proxy` ports are
published and not `web` (3000) or `api` (8000).

---

## Database migration

To move the data to another server, take a `mysqldump` of the source and restore it
into the destination MySQL, **keeping `CONFIG_MASTER_KEY` identical** on source
and destination: Fernet-encrypted fields (SMTP/IMAP credentials) can only be
decrypted with the same key, so copying the dump without keeping the key
would leave those rows unreadable.

```bash
# On the source
mysqldump -u cubebooks -p cubebooks | gzip > cubebooks.sql.gz
# On the destination (same CONFIG_MASTER_KEY in its .env)
gunzip < cubebooks.sql.gz | docker compose exec -T db mysql -u cubebooks -p cubebooks
```

Historical documents rebuild their own journal/general ledger entries when re-imported.
To bring data over from Holded, see [migration-from-holded.md](migration-from-holded.md).

---

## Document storage (`app/core/storage.py`)

Storage is **content-addressed** (by SHA-256) with a pluggable backend,
selected by `CUBEBOOKS_STORAGE_BACKEND` (`local` by default, or `s3`). The
database **stores metadata only**; the persisted `storage_path` is always the
**backend-agnostic relative path** (never a bucket URL), so switching backends
later only requires copying the objects: existing rows keep resolving.

- **`local`** (default): files under `{docs_path}/{yyyy}/{mm}/{sha256}{ext}`.
  In prod, `docs_path=/data/docs`, mounted on the `docs-data` volume **in both
  `api` and `worker`**.
- **`s3`**: objects under `s3://{bucket}/{s3_prefix}{sha256[:2]}/{sha256}{ext}` in
  any S3-compatible store (**AWS, Wasabi, Cloudflare R2, MinIO**). The
  `boto3` client is imported and instantiated **lazily** (singleton): installs
  in `local` mode never pay for the import. It uses *path-style addressing*
  for maximum compatibility. Content is immutable: re-uploading is a no-op.

Variables (`.env`, see `.env.example`): `STORAGE_BACKEND=s3`, `S3_BUCKET`,
`S3_ENDPOINT_URL` (empty = AWS; for R2 `https://<account>.r2.cloudflarestorage.com`),
`S3_REGION` (`auto` works for R2), `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`,
`S3_PREFIX` (default `docs/`). If the backend is `s3` and credentials are missing, the
first use raises an explicit `RuntimeError` listing the missing variables.

---

## Daily backup (`backup`)

The `backup` service (`mysql:9.7` image) runs a loop:

```
mysqldump -h db -u cubebooks -p"$MYSQL_PASSWORD" --single-transaction \
    --no-tablespaces --set-gtid-purged=OFF --skip-masking-policies cubebooks \
    | gzip > /backups/cubebooks-$(date +%Y%m%d-%H%M).sql.gz
find /backups -name '*.sql.gz' -mtime +30 -delete    # 30-day retention
sleep 86400                                            # every 24 h
```

Besides the SQL dump, each iteration saves a `docs-<date>.tar.gz` with the
documents (`docs-data` volume); both are deleted after 30 days. Everything lands in
`./backups` on the host (bind mount): copy that folder off the server, together
with `CONFIG_MASTER_KEY`.

---

## Upgrading

```bash
cd cubebooks
git pull
docker compose pull          # pulls the new images
docker compose up -d         # migrate applies the schema and recreates what changed
```

If you build the images yourself (none are published or you use your own branch), replace
the `pull` with `docker compose up -d --build`. To pin a version, set
`CUBEBOOKS_VERSION=1.2.0` in `.env`. The database history is preserved: the
data lives in the named volumes.

### Installs on MySQL 8.4 (moving to 9.7)

The compose file moved from `mysql:8.4` to `mysql:9.7`, the current LTS version. On
`up -d`, MySQL upgrades the data directory by itself (data dictionary and system
tables, about 15 s with a small database); the application user
already uses `caching_sha2_password`, so no user changes are needed. Before
upgrading, copy `./backups` off the server and take a fresh dump: **MySQL
does not allow downgrading** from 9.7 to 8.4 on the same volume. With 9.7, GTIDs
are enabled by default; that is why the `backup` dump uses
`--set-gtid-purged=OFF`.

---

## Schema migrations (Alembic)

Migrations are applied automatically. The `migrate` service runs
`python -m app.db.migrate` on every `docker compose up`, and `api` and `worker` do not
start until it finishes successfully. The command is idempotent, waits for the database
(up to 90 s) and uses a MySQL lock so that two simultaneous starts do not
collide:

- Empty database, or one with `alembic_version`: `alembic upgrade head`.
- Database with tables but no `alembic_version` (created by old versions):
  creates the missing tables and stamps it at `head`; if columns are missing, it exits with an
  error and lists them.
- At the end it warns (WARNING, without failing) about real differences between the database and the
  models.

The API no longer creates tables in MySQL: the schema comes only from the migrations. To
add a migration during development, see
[development.md](development.md#changing-the-db-schema). To see the current
revision: `docker compose run --rm --no-deps migrate alembic current`.

---

### AI-assisted accounting reconciliation

AI suggestions for transactions without a document are **opt-in**:
`AISettings.recon_suggest_enabled` is `False` by default. They are enabled per
organization from **Ajustes** (Settings); they run against a budget (`monthly_budget_eur`) and are
recorded as `AIJob`. Reconciliation always **proposes, a human confirms**;
nothing is posted on its own. Account **551 "Socios y administradores, c/c"** (partners and administrators, current account) is
auto-seeded on startup in every organization.
