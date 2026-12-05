# MCP server

Exposes CubeBooks' query surface and part of its write surface as an
[MCP](https://modelcontextprotocol.io) server, so an assistant (Claude Code, the
claude.ai connector, ChatGPT in developer mode, Cursor…) can operate the accounting in
natural language.

It is not a REST module: it is **a single JSON-RPC 2.0 endpoint** that dispatches to a
tool registry, and each tool calls the matching `app/modules/` handler **in-process**.

- Code: `backend/app/mcp/` — `__init__.py` (router), `protocol.py` (JSON-RPC layer),
  `registry.py` (catalog and validation), `principal.py` (credential → context),
  `scopes.py`, `shaping.py`, `confirm.py`, `tools/`.
- Authorization server: `backend/app/modules/oauth/`.
- Endpoint: `POST /api/mcp`. `GET` returns 405.
- Example canonical URI: `https://books.example.com/api/mcp` (replace the domain with your installation's).

## Why it lives inside the API

Authorization. Each tool declares the scope it needs and the minimum role, and the role
is re-read **live** from `organization_members` on every request. A separate service
would receive an opaque token and would need an introspection endpoint or direct
database access, plus it would have to reimplement the shape of 228 endpoints.

> ⚠️ **Calling the handler in-process skips FastAPI's dependency injection**, so the
> `Depends(require_role(...))` that guards the sibling endpoint is **NOT applied** on
> this path. The `min_role` declared in `@register` is the only role gate MCP has. That
> is why `register()` **rejects at import time** a tool that mutates data without
> declaring it: an omission would leave it at the `readonly` default and a read-only
> member could issue invoices, with nothing downstream detecting it. What does still
> apply is the tenancy listener, because it is an ORM listener and not a dependency.

Calling the handler in-process reuses body validation, ownership checks, semantic
auditing and the tenancy listener, with no HTTP hop and without duplicating contracts —
but not FastAPI's dependencies (see the warning above).

> **Pitfall when calling handlers directly:** it skips FastAPI's serialization layer, so
> `response_model` converts **nothing** — a handler declared `-> InvoiceOut` returns the
> SQLAlchemy `Invoice`. Anything that reads fields from a result goes through
> `registry.as_dict()`, and `scrub()` expands ORM instances before walking them;
> without that, `json.dumps(default=str)` turns them into their `repr` and the model
> receives a string instead of fields.

## Transport

Streamable HTTP in **stateless** mode: one POST with the JSON-RPC body, one JSON
response. No SSE, no sessions and no `Mcp-Session-Id`. Wrapping a REST API does not need
server-initiated messages, and stateful mode is where the official SDK registers a
session *before* validating the request — a leak this transport cannot have because
there is nothing to leak.

The protocol revision is negotiated: if the client asks for one we know
(2025-03-26 … 2026-07-28) it gets its own back; otherwise it gets ours.

Methods: `initialize`, `ping`, `tools/list`, `tools/call`. Notifications (messages
without an `id`) are accepted and dropped with a bodyless 202. Batches are supported.

**Tool failures are not JSON-RPC errors.** They come back as a normal result with
`isError: true` and the message in `content`, so the model reads it and corrects itself
instead of the client treating it as a transport failure.

## Authentication

Only the `Authorization: Bearer` header. It **deliberately does not accept the session
cookie**: an endpoint that runs accounting operations from a JSON body must not be
reachable from a browser carrying ambient credentials.

Two kinds of credential reach the same seam (`app/mcp/principal.py`):

| | OAuth token (`cbk_oat_…`) | Static development token |
|---|---|---|
| Where it comes from | The authorization flow | `CUBEBOOKS_MCP_DEV_TOKEN` |
| Expiry | 1 h, refreshable | none |
| In production | The only path | **Rejected** (`environment == "prod"`) |

The organization is **pinned in the credential**. Nothing here writes
`users.active_organization_id`: that column is the person's browser state, and an
assistant that moved it would change the view of whoever had the panel open.
`tests/test_mcp.py::test_credential_org_does_not_move_the_users_active_org` pins this
down.

## Permissions

Two limits, and neither widens the other:

1. The **scopes** the user approved on the consent screen.
2. The **role** of that membership, re-read live. `effective_scopes()` is the
   **intersection**, never the union: a `readonly` member cannot grant write access even
   if the token carries it.

A tool whose scope is missing is reported as **nonexistent**, so the catalog behind a
scope cannot be enumerated by guessing names.

Catalog: `documents:read/write`, `contacts:read/write`, `banking:read/write`,
`accounting:read/write`, `payroll:read`. A write scope implies its read half.

## Irreversible operations

Issuing an invoice consumes a fiscal series number that does not come back; sending it
leaves a PDF in a customer's inbox; a journal entry stays in the books. MCP has the
`destructiveHint` annotation, but it only *suggests* that the client ask, and whether it
asks is the client's decision.

Here the round trip is mandatory: a call without `confirmation_token` writes nothing and
returns a preview plus a 5-minute token, bound to the hash of the arguments and
single-use. A confirmation obtained for one invoice cannot be spent on another.

`confirm.py` **fails closed** if Redis does not respond, unlike the rate limiter, which
fails open: there the cost of an outage is one request that should have been limited;
here it would be an invoice issued without anyone approving it.

## Auditing

`/api/mcp` is exempt from the `audit_writes` middleware: every JSON-RPC message is a
POST and would write one row per message saying only "POST /api/mcp", with no actor or
action. Because the tools call the handlers in-process, each handler's semantic
`audit()` call still fires with the real entity and action.

In addition, every mutating tool writes an `entity="mcp_tool"` row with the name, the
arguments, whether it was confirmed and the `grant_id`. This is what makes "show me
everything the assistant did" answerable from the existing audit viewer.

## OAuth 2.1 authorization

CubeBooks is both resource server and authorization server. Discovery documents live at
the host root (the RFCs fix the path there, so they cannot hang under `/api` — the
`Caddyfile` has a rule for them):

- `GET /.well-known/oauth-protected-resource/api/mcp` (RFC 9728)
- `GET /.well-known/oauth-authorization-server` (RFC 8414), with the alias
  `/.well-known/openid-configuration`

The MCP 401 carries a `WWW-Authenticate` pointing at the first one: **that is the whole
discovery trigger**, which turns a token-less `claude mcp add` into a consent screen.

Endpoints under `/api/oauth/`: `register` (DCR, loopback or private-scheme redirects
only), `clients` (authenticated, the only path for an https redirect), `authorize`,
`authorization-request/{handle}` and its `decision`, `token` (`authorization_code` and
`refresh_token`), `revoke`, `connections`.

Invariants that hold the whole thing together (each with its test in
`tests/test_mcp_oauth.py`):

- `client_id` and `redirect_uri` are validated **first** and their failure is reported
  as JSON, never by redirecting: every later error is delivered by redirecting to that
  URI, so validating it late turns `/authorize` into an open redirector and then into
  one that carries a code.
- `redirect_uri` is compared **exactly and byte-for-byte** with `compare_digest`. No
  prefix, no host, no "starts with".
- PKCE `S256` is mandatory. `plain` is not accepted.
- The code is single-use through an atomic conditional UPDATE, and it is burned even if
  a later check fails.
- The decision is claimed with an atomic UPDATE: a "deny" racing an "approve" cannot be
  answered twice.
- Consent can only **narrow**. Ticking a permission the client did not request does not
  grant it.
- Reusing a rotated refresh token revokes **the entire grant** (RFC 9700).
- Revocation takes effect on the next request, because the grant is read every time.

Consent screen: `frontend/app/oauth/consent/page.tsx`. It is not a security boundary —
everything it appears to enforce is enforced again on the server.

In the panel, **Configuración → Asistentes IA** (Settings → AI Assistants)
(`components/app/mcp-settings.tsx`) explains what MCP is and how to connect it, and
lists the authorized applications with their revoke button. Revocation takes effect on
the next request.

> **A pitfall that already bit us:** `audit_log.entity_id` is `String(40)` and an OAuth
> `client_id` is 43 characters. Writing it there returns a 500 on MySQL and **passes
> green in the suite**, because the tests run on SQLite, which ignores VARCHAR lengths.
> `tests/test_mcp_oauth.py::test_audit_rows_fit_their_columns` walks the rows after the
> flow and checks them against each column's declared length.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `CUBEBOOKS_MCP_MODE` | `write` | `write` \| `readonly` \| `disabled`. Operator switch, not the permission model |
| `CUBEBOOKS_MCP_PUBLIC_URL` | localhost | Canonical URI (RFC 8707 audience). **Changing it invalidates all live tokens** |
| `CUBEBOOKS_OAUTH_ISSUER` | localhost | AS issuer; the RFCs fix its metadata at the root |
| `CUBEBOOKS_OAUTH_DCR_ENABLED` | `true` | Dynamic registration. Turning it off leaves only clients registered from an account |
| `CUBEBOOKS_MCP_DEV_TOKEN` | empty | Static development token. Inert in production |

## Connecting a client

```bash
claude mcp add --transport http cubebooks https://books.example.com/api/mcp
```

No header and nothing to generate: the client discovers the flow from the 401 and opens
the consent screen, where you choose the organization and permissions. Those
permissions, not the client, decide which tools appear.

In claude.ai it is Settings → Connectors → Add custom connector, with the same URL.
ChatGPT needs developer mode (Plus plan or higher).

## What is NOT exposed

`/api/admin/*` (cross-tenant), credentials and 2FA, invitations, organization deletion,
`POST /api/orgs/{id}/switch` (it would write the human's active organization),
`PUT /api/catalog/series` (moving `next_number` breaks fiscal sequence continuity), the
full PUTs for payroll, `PUT /api/settings/values/{key}` (includes encrypted
credentials), signing links and `/api/public/*`, and everything binary or multipart. The
IBAN never leaves: it is not serialized, and `REDACTED_KEYS` additionally strips it from
any payload as a safety net.

## Status

32 tools: 24 read, 4 reversible write and 4 irreversible with confirmation. Not yet
covered: reconciliation (`recon`), payroll, recurring invoices, quotes beyond reading,
and the expense tools (`expense_create`, `expense_document_approve`).
