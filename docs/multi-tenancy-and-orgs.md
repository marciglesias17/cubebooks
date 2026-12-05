# Multi-tenancy and organizations

CubeBooks is multi-organization: a single instance hosts several organizations
isolated from one another, and a user can belong to several of them with a different
role in each. This document explains **how** isolation is guaranteed (at the ORM level,
not in the routers), the organization model, roles, invitations, deletion, the
superadmin panel and personal mode.

Reference files: `backend/app/db/tenancy.py`, `backend/app/db/models/orgs.py`,
`backend/app/modules/orgs/router.py`, `backend/app/modules/admin/router.py`,
`backend/app/core/deps.py`, `backend/app/seeds.py`, `backend/app/modules/orgs/purge.py`.

---

## 1. ORM-level tenancy: "impossible to forget"

Isolation does **not** live in the routers. It lives in the ORM layer (`db/tenancy.py`),
which is why it is impossible for an endpoint to forget to filter by organization.

### The pieces

- **`TenantMixin`** — every model holding organization data inherits it. It adds one
  column:

  ```python
  organization_id: Mapped[uuid.UUID] = mapped_column(
      GUID(), default=lambda: require_current_org(), index=True, nullable=False
  )
  ```

  The `default` is the key: **on INSERT**, `organization_id` is filled in automatically
  with the active organization from the context. Business code never assigns it by hand.

- **A `ContextVar`** — `_current_org` holds the active organization of the current
  request or task. It is read/written with `current_org()`, `set_current_org()`,
  `require_current_org()` (raises if there is none) and the context manager
  `tenant_context(org_id)`.

- **The `do_orm_execute` listener** — `register_tenant_listener()` hooks a global
  SQLAlchemy listener that, on **every ORM SELECT**, injects the organization filter
  using `with_loader_criteria`:

  ```python
  @event.listens_for(Session, "do_orm_execute")
  def _add_tenant_criteria(execute_state):
      if not execute_state.is_select or _bypass.get():
          return
      org = _current_org.get()
      if org is None:
          return
      execute_state.statement = execute_state.statement.options(
          with_loader_criteria(
              TenantMixin,
              lambda cls: cls.organization_id == org,
              include_aliases=True,
          )
      )
  ```

  The result: any `select(Invoice)`, `select(Contact)`, join, subquery or related load
  that touches a tenant model automatically receives
  `WHERE organization_id = :current`. Routers write "normal" queries and are isolated
  effortlessly.

### Who sets the context

- **API** — `get_current_user` (`core/deps.py`) resolves the user's membership and
  calls `set_current_org(...)` on every request. From then on the whole query tree is
  scoped.
- **Worker** — iterates organizations **explicitly** with `tenant_context(org_id)`.
  E.g. `extract_expense_document` locates the document outside any context (see below)
  and then enters `tenant_context(doc.organization_id)` so that reads (settings,
  categories) and writes (AI job) stay within that organization.

### The escape hatch: `untenanted()`

Bootstrap code or cross-org sweeps need to **skip** the filter. That is what
`untenanted()` is for; it activates a `_bypass` `ContextVar`:

```python
with untenanted():
    doc = await db.get(ExpenseDocument, uuid.UUID(doc_id))  # looks in any org
```

The name is **deliberately alarming**: every use is a security review checkpoint. It is
used, for example, so the worker can locate a document by id when the job argument
carries no organization.

### Why in the ORM (and not in the routers)

Putting the filter in every router query is fragile: **a single query without the
`WHERE` leaks data from another organization**. Because it lives in the listener, the
default is "safe by construction": isolation is always on unless someone explicitly
turns it off with `untenanted()`, and those uses are countable and auditable.

### Important limitation

The listener only filters **ORM SELECTs**. Bulk `UPDATE`/`DELETE` statements are **not**
filtered automatically: they need explicit scoping by `organization_id`. The
organization purge (`orgs/purge.py`) does exactly that: each
`delete(model).where(model.organization_id == org_id)`.

---

## 2. Organization model

`backend/app/db/models/orgs.py`.

### `Organization`

- `name`, `country` (`"AD"` by default), `created_by` (optional FK to `users`).
- **`kind: OrganizationKind`** — `business` (default) or `personal`:
  - `business` — the full suite: invoicing, accounting, payroll.
  - `personal` — expense tracking only: no formal invoicing and no accounting books.

Module *gating* relies on this `kind` through `require_business_org` (403 for personal
organizations; see [architecture.md](architecture.md) §4).

### `OrganizationMember` — the role lives in the membership

```python
__table_args__ = (UniqueConstraint("organization_id", "user_id", name="uq_org_member"),)
```

The **role is per organization**: the same user can be `admin` in one and `readonly` in
another. `User.role` is only the default role granted at bootstrap; the **effective**
role on each request is that of the membership in the active organization (exposed as
`user.org_role`, see `effective_role` in `core/deps.py`).

### The *gotcha*: the active organization lives on the user row

`User.active_organization_id` (in `db/models/users.py`) stores **which** organization is
active for the session. It is a `GUID` with **no FK** (to avoid circular DDL with
`organizations.created_by`). Consequences:

- It is a pointer that can become **stale** (e.g. if you are removed from that
  organization or it is deleted). `get_current_user` **heals** it on every request: if
  the active membership does not exist, it falls back to the first membership and
  rewrites the pointer (`_apply_membership`).
- Switching organization is simply `POST /orgs/{org_id}/switch`, which updates this
  column after validating that the membership exists.
- A user **without** a valid active organization does not break anything: the
  `get_current_user_optional_org` dependency returns a null `active_organization_id` and
  no tenant context, so the UI shows onboarding instead of a hard 403.

---

## 3. Invitations

`Invitation` (`models/orgs.py`) + endpoints in `orgs/router.py`.

- An organization admin creates an invitation (`POST /orgs/current/invitations`) with an
  `email` and a `role`. A `token` is generated (`secrets.token_urlsafe(32)`), with a
  **14-day** expiry (`INVITATION_EXPIRY_DAYS`) and `pending` status.
- The email is sent on a **best-effort** basis (`send_invitation_email`): a failure (no
  SMTP, network, auth) does not block creation. The response includes the `invite_url`
  (`{public_url}/invite/{token}`) in case it has to be shared by hand.
- **Public** endpoints (no auth), consumed by the frontend's `/invite/[token]` page:
  - `GET /orgs/invitations/{token}` — invitation info: organization name, email,
    whether `needs_registration` (no account exists with that email), status and
    whether it is `expired`.
  - `POST /orgs/invitations/{token}/accept` — acceptance flow:
    - If the email has **no** account → registration: requires `name` + `password`
      (minimum 8 characters, `MIN_PASSWORD_LENGTH`) and creates the `User` with global
      role `readonly` (the real role is the one on the membership).
    - If an account **already** exists → it only checks that the user is not already a
      member (`ConflictError`).
    - Creates the `OrganizationMember` with the invitation's `role`, sets the user's
      active organization and marks the invitation `accepted`. The `AuditLog` is written
      inside `tenant_context(invitation.organization_id)` so it is attributed to the
      inviting organization.
- An admin can revoke pending invitations (`DELETE /orgs/current/invitations/{id}`).

### Guard: never without an admin

`_ensure_other_admin` ensures an organization is **never** left without an admin:
demoting or removing the last admin raises `InvalidStateError`. It applies to member
`PATCH`/`DELETE`.

---

## 4. Organization deletion and purge

`DELETE /orgs/{org_id}` (`orgs/router.py`) + `purge_organization` (`orgs/purge.py`).

Requirements: be an **admin** of that organization **and** keep at least one other
membership (you cannot delete your only organization — 422 "crea otra antes", i.e.
"create another one first"), so you are not locked out.

`purge_organization` deletes **all** tenant-scoped rows of the organization:

1. It first breaks the **self-referencing** FKs with `UPDATE ... SET ... = NULL`
   (invoice rectifications / `source_quote_id`, journal entry reversals), so the bulk
   `DELETE`s do not trip over row ordering.
2. It walks `PURGE_ORDER` (children before parents), running
   `delete(model).where(model.organization_id == org_id)` for each model. **Note**: this
   is explicit scoping, because the listener only filters SELECTs.
3. It sets `active_organization_id` to `NULL` for users who pointed at that organization
   (they heal on their next request) and deletes invitations, memberships and the
   `Organization` itself.

Detail: stored **binaries** are content-addressed and may be shared across
organizations, so **blob files stay on disk**; only the metadata rows (`Document`) are
removed.

---

## 5. Platform panel (superadmin)

`backend/app/modules/admin/router.py`, prefix `/admin`, protected by
`Depends(require_superadmin)` on the whole router.

Key design points:

- **`User.is_superadmin`** — a **platform** flag (not a membership). It is granted to
  the bootstrap admin in the seeds. It gives access to `/admin`, which cuts across all
  organizations; membership roles are irrelevant here.
- **There is no public sign-up.** Accounts are created only from this panel (org-less)
  or by an organization's invitation. This is an explicit decision, documented in the
  module itself.
- **Creating users without an organization** — `POST /admin/users`. If no password is
  given, a **single-use** one is generated (`secrets.token_urlsafe(9)` → 12 chars) and
  returned **once** in `generated_password`, to be delivered out of band. The user then
  creates an organization or is assigned one.
- **Creating an organization for a user** — `POST /admin/organizations` with
  `owner_user_id`: creates the organization, makes the owner an admin and seeds its
  defaults inside `tenant_context(org.id)`.
- **Onboarding gate**: since there can be users without a membership, `/auth/me` works
  for them (it uses `get_current_user_optional_org`, returns `organizations=[]` and null
  `active_*`) so the frontend shows onboarding instead of a 403.
- **Instance audit**: `_platform_audit` writes `AuditLog` with an **explicit**
  `organization_id=None`, so platform actions are not attributed to the superadmin's
  active organization (otherwise the column default would take it from the tenant
  context).

Safeguards: a superadmin cannot **deactivate** themselves or **remove their own
superadmin role** (`update_platform_user`).

---

## 6. Personal mode

`personal` organizations offer expense tracking without formal accounting.

- **Gating**: `require_business_org` returns 403 on personal organizations for all
  business modules (invoicing, payroll, accounting…). Expenses are approved **without
  generating a journal entry** in personal organizations (`expenses/router.py`).
- **Expense categories**: the seeds create `PERSONAL_CATEGORIES` (Vivienda,
  Supermercado, Restaurantes, Transporte, Suscripciones… + Nómina / Otros ingresos)
  and card-first payment methods (Tarjeta by default, Transferencia, Efectivo, Bizum),
  with **no** taxes, number series or chart of accounts (`_seed_personal` in
  `seeds.py`).
- **Bank transaction categorization**: personal expenses are recorded with a simple
  merchant name; transactions are tagged by category.
- **Spending report** (`GET /reports/spending`) — the centerpiece of personal mode
  (although it works for any `kind`): spending by category (grouped debits, positive
  totals, filterable by date), inflows/outflows per month for the last 12 months, and
  **subscription** detection (recurring debits: same counterparty and amount in ≥2
  distinct months).

---

## 7. Seeds: bootstrap + per organization

`backend/app/seeds.py`. `run_seeds()` is **idempotent** (it runs on every startup) and
is split into two phases:

### Bootstrap (once, cross-org)

- **Platform admin**: if there are no users, it creates the admin (email from
  `CUBEBOOKS_ADMIN_EMAIL`, password from `CUBEBOOKS_ADMIN_PASSWORD` or generated and
  **logged once**), with `is_superadmin=True`. On already-deployed instances, it
  restores the superadmin flag on the bootstrap admin's row if it was missing.
- **Default organization** + **memberships** for users that predate multi-org: if there
  are no organizations, it creates `CUBEBOOKS_DEFAULT_ORG` ("Mi Empresa"); it gives a
  membership (with `role = user.role`) to every user who lacks one and sets their
  `active_organization_id`.

### Per organization (`seed_organization`, branched by `kind`)

It is called for each organization inside `tenant_context(org.id)` (so INSERTs pick up
their `organization_id` and the idempotency counters are scoped), and also when a new
organization is created from the panel or `orgs.create_org`.

- **`business`** — Andorran **IGI** rates (`IGI_RATES`), base categories, number series
  (invoice, credit note `R-`, purchase `PUR`, quote `P-`), payment methods, built-in CSV
  import profiles (Wise, Revolut, N26, generic), a chart of accounts in the style of the PGC (Spanish/Andorran general chart of accounts)
  (`CHART_OF_ACCOUNTS`, idempotent by code) and feature flags (`email_ingestion`,
  `ai_extraction`, `recon_suggestions`, `reminders`).
- **`personal`** — `_seed_personal`: expense categories, card-first payment methods,
  import profiles and feature flags; **no** taxes, number series or chart of accounts.

> Rates and other defaults are editable from the panel: the seeds only guarantee a
> useful start; they do not lock anything in.
