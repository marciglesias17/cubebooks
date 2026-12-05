# API Reference

A browsable overview of the CubeBooks HTTP API. For the full schemas
(fields, types, required flags) use the **interactive Scalar reference**.

- **Base:** all endpoints live under **`/api`**.
- **Interactive reference (Scalar):** **`/api/docs`**
- **OpenAPI schema:** **`/api/openapi.json`**
- **Health check:** `GET /api/health` → `{"status": "ok"}`

Routers are registered in `backend/app/main.py`, all with the `/api` prefix.

---

## Authentication and roles model

- **JWT in a cookie.** Login sets an `access_token` cookie (JWT, ~15 min;
  refresh 14 days). Requests are authenticated with that cookie — the frontend
  keeps it *same-origin* through the `/api` *rewrite*. In production the cookie is
  `Secure`.
- **Multi-organization.** `get_current_user` resolves the user's membership in
  their active organization and sets the *tenant*: every query is auto-filtered by
  organization. The effective role is **the membership's role**.
- **Roles** (hierarchical, `require_role`): **`admin` > `accountant` > `readonly`**
  (the `accountant` is the external accountant: reads, categorizes, reconciles and exports).
- **Platform superadmin:** `is_superadmin` flag, independent of
  memberships; it protects the `/api/admin` module (`require_superadmin`).
- **Gate by organization type:** business modules (invoicing,
  payroll, accounting…) use `require_business_org`; `personal`
  organizations only have the expenses surface.

### Public endpoints (no session cookie)

- `GET /api/orgs/invitations/{token}` · `POST /api/orgs/invitations/{token}/accept`
- `POST /api/auth/forgot-password` · `GET`/`POST /api/auth/password-reset/{token}`
- `POST /api/auth/send-verification` · `POST /api/auth/verify-email/{token}`
- `GET /api/public/documents/{token}` · `GET /api/public/documents/{token}/pdf`
  (shared document public link)

---

## auth — `/api/auth`, `/api/users`

| Method | Path | |
| --- | --- | --- |
| POST | `/auth/login` | Login (sets the JWT cookie). With 2FA enabled it accepts `totp_code` or `recovery_code`. |
| POST | `/auth/refresh` | Renew the token. |
| POST | `/auth/logout` | Log out. |
| GET | `/auth/me` | Current user + organization + role. |
| GET | `/auth/totp/status` | 2FA status: enabled, and unused recovery codes. |
| POST | `/auth/totp/setup` | Generates the pending secret and returns a QR (SVG) + manual key. Does not alter the active factor. |
| POST | `/auth/totp/enable` | Confirms the pending secret with a code and returns the recovery codes (shown only once). |
| POST | `/auth/totp/disable` | Disables 2FA; requires the password and invalidates the recovery codes. |
| POST | `/auth/totp/recovery-codes` | Regenerates the recovery codes; requires the password. |
| POST | `/auth/change-password` | Change password while authenticated. |
| POST | `/auth/forgot-password` | Request a reset (public). |
| GET/POST | `/auth/password-reset/{token}` | Consume the reset (public). |
| POST | `/auth/send-verification` · `/auth/verify-email/{token}` | Email verification (public). |

---

## orgs — `/api/orgs`

Organizations, memberships and invitations.

| Method | Path | |
| --- | --- | --- |
| GET / POST | `/orgs` | List / create organization. |
| GET | `/orgs/current/members` | Members of the active organization. |
| PATCH / DELETE | `/orgs/current/members/{membership_id}` | Change role / remove member. |
| GET / POST | `/orgs/current/invitations` | List / create invitation. |
| DELETE | `/orgs/current/invitations/{invitation_id}` | Revoke invitation. |
| GET | `/orgs/invitations/{token}` | Public invitation data. |
| POST | `/orgs/invitations/{token}/accept` | Accept (public). |
| POST | `/orgs/{org_id}/switch` | Switch the active organization. |
| DELETE | `/orgs/{org_id}` | Delete organization. |

---

## admin — `/api/admin` (superadmin only)

*Cross-organization* management.

| Method | Path | |
| --- | --- | --- |
| GET / POST | `/admin/users` | List / create instance users. |
| PATCH | `/admin/users/{user_id}` | Edit user. |
| GET / POST | `/admin/organizations` | List / create organizations. |

---

## settings — `/api/settings`

Business configuration (everything is editable from the panel).

| Method | Path | |
| --- | --- | --- |
| GET | `/settings/registry` | Registry of available settings. |
| GET / PUT | `/settings/values/{key}` | Read / write a value (e.g. `company`, `ai`). |
| GET/POST/PUT | `/settings/smtp`, `/settings/smtp/{id}` | SMTP accounts (Fernet-encrypted credentials). |
| POST | `/settings/smtp/{id}/test` | Test the SMTP connection. |
| GET/POST/PUT | `/settings/imap`, `/settings/imap/{id}` | IMAP mailboxes. |
| POST | `/settings/imap/{id}/test` | Test the IMAP connection. |
| GET/POST/PUT | `/settings/pdf-templates` | PDF templates. |
| POST / GET | `/settings/pdf-templates/preview` · `/defaults` | Template preview / defaults. |
| GET/POST/PUT | `/settings/email-templates` | Email templates. |
| GET / PUT | `/settings/flags`, `/settings/flags/{key}` | Feature flags per module. |
| POST / GET | `/settings/company/logo` | Upload / serve the logo. |

---

## catalog — `/api/catalog`

| Method | Path | |
| --- | --- | --- |
| GET/POST/PUT | `/catalog/taxes` | Taxes (IGI…). |
| GET/POST/PUT | `/catalog/categories` | Categories (with a PGC account). |
| GET/POST/PUT | `/catalog/series` | Number series. |
| GET/POST/PUT | `/catalog/payment-methods` | Payment methods. |
| POST | `/catalog/payment-methods/{id}/archive` | Archive a method. |

---

## contacts — `/api/contacts`

| Method | Path | |
| --- | --- | --- |
| GET / POST | `/contacts` | List / create (customers and suppliers). |
| GET / PUT | `/contacts/{id}` | Detail / edit. |
| POST | `/contacts/{id}/archive` | Archive. |
| GET | `/contacts/{id}/summary` | Summary (invoicing/spending per contact). |

---

## services — `/api/services`

Catalog of services/products reusable in invoices and quotes.
`GET/POST /services`, `GET/PUT /services/{id}`, `POST /services/{id}/archive`.

---

## invoicing — `/api/invoices`

Sales invoices and credit notes. Lifecycle: draft → issue → PDF → send → void.

| Method | Path | |
| --- | --- | --- |
| GET / POST | `/invoices` | List (filters + totals) / create a draft. |
| GET / PUT | `/invoices/{id}` | Detail / edit a draft. |
| POST | `/invoices/import` | Import with preserved numbering (migration). |
| POST | `/invoices/{id}/issue` | Issue (sequential number, immutable, journal entry). |
| GET | `/invoices/{id}/pdf` | PDF (WeasyPrint). |
| POST | `/invoices/{id}/send` | Send by email. |
| POST | `/invoices/{id}/void` | Void. |

---

## quotes — `/api/quotes`

Quotes: same lines/totals/PDF machinery but they **are not posted to the books**.
Lifecycle: draft → issued → sent → accepted/rejected → convert.

| Method | Path | |
| --- | --- | --- |
| GET / POST | `/quotes` | List / create. |
| GET / PUT | `/quotes/{id}` | Detail / edit. |
| POST | `/quotes/{id}/issue` · `/send` | Issue / send. |
| POST | `/quotes/{id}/accept` · `/reject` | Accept / reject. |
| POST | `/quotes/{id}/convert` | Convert into an invoice (draft). |
| GET | `/quotes/{id}/pdf` | PDF. |

---

## expenses — `/api/expenses`

Purchases and the AI invoice scanner (human review inbox).

| Method | Path | |
| --- | --- | --- |
| POST | `/expenses/documents/upload` | Upload PDF(s) to the scanner (AI extraction in the background). |
| GET | `/expenses/documents` · `/documents/{id}` · `/documents/{id}/file` | Review queue / detail / file. |
| POST | `/expenses/documents/{id}/reextract` | Retry extraction. |
| POST | `/expenses/documents/{id}/approve` · `/reject` | Approve (creates the expense/supplier) / reject. |
| GET / POST | `/expenses` | List (filters + totals) / create manually. |
| PATCH | `/expenses/{id}` | Edit (status, etc.). |
| POST | `/expenses/import` | Import with preserved internal number (migration). |

---

## banking — `/api/banking` and `/api/banking/import`

| Method | Path | |
| --- | --- | --- |
| GET/POST/PUT | `/banking/accounts` | Bank accounts. |
| GET/POST/PUT | `/banking/profiles` | Per-bank CSV import profiles. |
| POST | `/banking/accounts/{id}/import/preview` | CSV preview. |
| POST | `/banking/accounts/{id}/import` | Import a bank statement (idempotent dedup). |
| GET | `/banking/accounts/{id}/batches` | Imported batches. |
| GET / PATCH / DELETE | `/banking/transactions`, `/transactions/{id}` | Bank transactions. |
| **Wizard** POST | `/banking/import/preview` · `/validate` · `/commit` | *File-first* import wizard. |

---

## recon — `/api/recon`

Reconciliation engine (deterministic cascade with *scoring*).

| Method | Path | |
| --- | --- | --- |
| POST | `/recon/run` | Run reconciliation. |
| POST | `/recon/accept-historical` | Accept the historical backlog. |
| POST | `/recon/transactions/{id}/match` · `/unmatch` | Manually reconcile / unreconcile. |
| GET | `/recon/transactions/{id}/links` · `/candidates` | Links / candidates of a bank transaction. |
| GET/POST/PUT | `/recon/rules`, `/recon/rules/{id}` | Reconciliation rules. |

---

## accounting — `/api/accounting`

| Method | Path | |
| --- | --- | --- |
| GET/POST/PUT | `/accounting/accounts` | Chart of accounts. |
| GET / POST | `/accounting/journal` | Journal (paginated) / manual journal entry. |
| GET | `/accounting/ledger` | General ledger by account. |
| GET | `/accounting/trial-balance` | Trial balance. |

---

## treasury — `/api/treasury`

`GET /treasury/summary` (balances), `GET /treasury/cashflow` (monthly),
`GET /treasury/payments` (receipts and payments: all bank transactions, one row per reconciliation link and one per transaction without a link; `status` filter = matched/suggested/unmatched/excluded).

---

## reports and analytics

- **`/api/reports`** — `dashboard`, `spending`, `tax-summary` (quarterly IGI),
  `pnl`, and CSV exports `export/invoices.csv` · `export/expenses.csv`.
- **`/api/analytics/finance`** — `pnl`, `balance`, `trial-balance`.
- **`/api/analytics/commercial`** — `sales`, `purchases`, `bank-flows`.

---

## exports — `/api/exports`

Downloads for the accountant, Holded-style layout:
`invoices.xlsx` · `invoices.csv` · `invoices.pdf` ·
`expenses.xlsx` · `expenses.csv` · `expenses.pdf`.

---

## payroll — `/api/payroll`

| Method | Path | |
| --- | --- | --- |
| GET/POST/PUT | `/payroll/employees`, `/employees/{id}` | Employees. |
| POST | `/payroll/employees/{id}/deactivate` | Deactivate (termination). |
| GET / POST | `/payroll/runs` | Monthly *runs*. |
| GET | `/payroll/runs/{id}` | Run detail + payslips. |
| PUT | `/payroll/runs/{id}/payslips/{payslip_id}` | Edit a payslip. |
| POST | `/payroll/runs/{id}/confirm` · `/unconfirm` · `/mark-paid` | Confirm (aggregate journal entry) / revert / mark as paid. |
| POST / GET | `/payroll/payslips/{id}/upload` · `/document` · `/pdf` | Upload / serve / generate payslip PDF. |

---

## recurring — `/api/recurring-invoices`

Recurring invoicing templates + history (the worker cron
materializes them). `GET/POST /recurring-invoices`, `GET/PUT /recurring-invoices/{id}`,
`POST …/pause` · `…/resume` · `…/run-now`, `GET …/runs`.

---

## ai — `/api/ai`

`GET /ai/jobs` (ledger of extraction *jobs*), `GET /ai/spend` (monthly Anthropic
cost and budget control).

---

## share — public document links

| Method | Path | |
| --- | --- | --- |
| POST / DELETE | `/api/invoices/{id}/share` | Create / revoke a public link (authenticated). |
| GET | `/api/public/documents/{token}` | View the shared document (public). |
| GET | `/api/public/documents/{token}/pdf` | PDF of the shared document (public). |

---

## search — `/api/search`

**`GET /api/search`** — omni-search (Cmd+K palette). Runs one bounded query
per entity type and returns unified results across the active organization's
**invoices, quotes, expenses, contacts, services and bank transactions**.
