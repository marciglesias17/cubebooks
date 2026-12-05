# Invoicing

Documentation for the CubeBooks sales invoicing module: invoices, credit notes,
quotes, the service catalog, number series, recurring invoices, PDF generation,
email delivery and public links.

Reference files:

- `backend/app/db/models/invoicing.py` — `Invoice`, `InvoiceLine`, `InvoiceEmail` models
- `backend/app/db/models/catalog.py` — `Tax`, `Category`, `NumberSeries`
- `backend/app/db/models/services.py` — `Service`
- `backend/app/db/models/recurring.py` — `RecurringInvoice`, `RecurringRun`
- `backend/app/modules/invoicing/service.py` — line/total calculation, numbering, issuing
- `backend/app/modules/invoicing/router.py` — `/invoices` endpoints
- `backend/app/modules/invoicing/pdf.py` — WeasyPrint rendering
- `backend/app/modules/invoicing/emailer.py` — SMTP delivery
- `backend/app/modules/invoicing/share.py` — public links
- `backend/app/modules/quotes/router.py` — `/quotes` endpoints
- `backend/app/modules/services/router.py` — `/services` endpoints
- `backend/app/modules/recurring/{router,service,tasks}.py` — recurring invoicing

---

## 1. The shared `Invoice` model

A single `Invoice` model (table `invoices`) represents **three types of sales
document**, distinguished by the `InvoiceKind` enum:

```python
class InvoiceKind(str, enum.Enum):
    invoice = "invoice"
    credit_note = "credit_note"   # credit note
    quote = "quote"               # quote: never posts to accounting
```

- **`invoice`** — regular invoice.
- **`credit_note`** — credit note / corrective invoice. It references the
  corrected invoice through `rectifies_invoice_id`. The policy is that issued
  documents are **immutable**: corrections are made with credit notes, never
  with `UPDATE` (docstring of `invoicing.py`).
- **`quote`** — quote. It reuses all the machinery (lines, totals, numbering,
  PDF) but **never generates a journal entry**.

Notable model fields:

| Field | Notes |
|-------|-------|
| `kind` | `InvoiceKind`, defaults to `invoice`. |
| `series_id` | FK to `number_series`; required to issue. |
| `number` / `full_number` | sequential number and rendered number; assigned on issue. |
| `contact_id` | customer (required). |
| `rectifies_invoice_id` | corrected invoice (credit notes). |
| `source_quote_id` | originating quote if the invoice came from a conversion. |
| `issue_date` / `due_date` | issue date / due date (or validity date for quotes). |
| `currency` (`EUR`), `fx_rate` | currency and exchange rate. |
| `subtotal`, `tax_total`, `total` | cached totals (`Numeric(15,2)`). |
| `status` | `InvoiceStatus` (see lifecycle). |
| `pdf_document_id` / `pdf_template_version` | stored immutable PDF and the template version used. |
| `share_token` | public link token (unique, nullable). |
| `tags` (JSON), `payment_method`, `notes` | metadata. |
| `issued_at`, `sent_at` | issue and send timestamps. |

Uniqueness: `UniqueConstraint("organization_id", "full_number")` — `full_number`
is unique **per organization** (multi-tenant).

`InvoiceLine` (table `invoice_lines`) stores per line `qty`, `unit_price`,
`discount_pct`, `tax_id`, an optional `service_id` and cached **snapshots**:
`tax_rate_snapshot`, `line_subtotal`, `line_tax`, `line_total`. Lines are
loaded ordered by `position` with `cascade="all, delete-orphan"`.

---

## 2. Status lifecycle (`InvoiceStatus`)

```python
class InvoiceStatus(str, enum.Enum):
    draft = "draft"
    issued = "issued"
    sent = "sent"
    partially_paid = "partially_paid"
    paid = "paid"
    overdue = "overdue"
    voided = "voided"
    # quotes only
    accepted = "accepted"
    rejected = "rejected"
    invoiced = "invoiced"   # converted into an invoice
```

**Invoices / credit notes:** `draft → issued → sent → (partially_paid | paid)`,
with `voided` as the terminal state for cancellations. `overdue` is largely a
**derived** status: `partially_paid` and `paid` are set by bank reconciliation
(the recon module); `sent` is set by the send endpoint.

`_effective_status(invoice)` (in `router.py`) computes the effective status in
the list view: if a document is `issued`/`sent`/`partially_paid` and its
`due_date` has already passed (`< date.today()`), it is shown as `overdue`
without persisting the change. The `effective_status` field of
`InvoiceListItemOut` exposes this value.

**Quotes:** `draft → issued → sent → (accepted | rejected)` and, once
converted, `invoiced`. See section 8.

Immutability: `service.assert_editable(invoice)` raises `InvalidStateError`
("Issued documents are immutable; create a credit note instead") if the status
is not `draft`. It is used in `update_invoice` and `update_quote`.

---

## 3. Line and total calculation

In `backend/app/modules/invoicing/service.py`:

### `compute_line(db, line)`

Fills in the tax rate snapshot and the cached amounts of a line:

1. **Prefill from the catalog (`service_id`)**: if the line references a
   `Service`, it inherits name, price and `tax_id` as *defaults*. Values set
   explicitly on the line **always win**:
   - empty `description` → `service.name` (+ `\n` + `service.description` if present).
   - empty or `0` `unit_price` → `service.unit_price`.
   - `tax_id` `None` → `service.tax_id`.
2. **Rate snapshot**: reads `Tax.rate` and stores it in `tax_rate_snapshot`. This
   way, later changes to the tax rate **never rewrite history**.
3. **Amounts** (`ROUND_HALF_UP` rounding to 2 decimals via `_round`):
   - `gross = qty * unit_price`
   - `discounted = gross * (1 - discount_pct/100)`
   - `line_subtotal = round(discounted)`
   - `line_tax = round(discounted * rate/100)`
   - `line_total = round(line_subtotal + line_tax)`

### `compute_totals(invoice)`

Sums the lines: `subtotal`, `tax_total` and `total = subtotal + tax_total`
(all rounded to 2 decimals).

In the router, `_apply_lines(db, invoice, lines)` clears the existing lines,
recreates each `InvoiceLine` from the input `LineIn`, calls `compute_line` for
each one and finally `compute_totals`.

`LineIn` allows omitting `description`/`unit_price`/`tax_id` when a
`service_id` is passed (they are filled in from the catalog).

---

## 4. Number series (`NumberSeries`)

Model in `catalog.py`. Sequential numbering per series with placeholders:

- `format` (default `%YYYY%-%NNNN%`) supports `%YYYY%`, `%YY%` and `%N…N%`
  (the zero-padding width = number of `N` characters).
- `prefix`, `next_number`, `year_reset` (bool), `current_year`, `is_default`.
- `doc_type` is a `SeriesDocType`: `invoice`, `credit_note`, `quote`, `purchase`
  (the latter is the internal number of received purchases — see
  `expenses-and-scanner.md`).

### `render_number(series, number, on_date)`

Substitutes `%YYYY%`/`%YY%`, then replaces the `%N…N%` block with the number
formatted to the indicated width, and prepends the `prefix`. Example:
`'%YYYY%-A-%NNNN%'` with number 42 in 2026 → `2026-A-0042`.

### `next_number(db, series_id, on_date)`

**Atomically** reserves the next number with `SELECT ... FOR UPDATE`
(`with_for_update()`) on the series row. If `year_reset` is enabled and the
series' `current_year` does not match `on_date.year`, it resets
`next_number = 1` and updates `current_year`. Returns `(number, full_number)`.

Defaults are seeded in `seeds.py` (`seed_organization`):

| doc_type | prefix | format | year_reset |
|----------|--------|--------|------------|
| `invoice` | (none) | `%YYYY%-%NNNN%` | yes |
| `credit_note` | `R-` | `%YYYY%-%NNNN%` | yes |
| `quote` | `P-` | `%YYYY%-%NNNN%` | yes |
| `purchase` | `PUR` | `%NNNNN%` | no |

---

## 5. Issuing (`issue_invoice`) and the accounting hook

### `service.issue_invoice(db, invoice, issue_date)`

`draft → issued` transition. It validates:

- The status must be `draft` (`"Only draft documents can be issued"`).
- It must have lines (`"Cannot issue a document without lines"`).
- It must have a `series_id` (`"A number series is required to issue"`).

It then recalculates totals, reserves a number (`next_number`), sets
`number`/`full_number`/`issue_date`, moves to `issued` and stamps `issued_at`.

### Endpoint `POST /invoices/{id}/issue`

In addition to `issue_invoice`:

- If there is no `due_date`, it computes it as `issue_date + contact.payment_terms_days`.
- **Accounting hook**: if `kind != quote`, it lazily imports
  `app.modules.accounting.service` and calls `post_invoice(db, invoice)`. Quotes
  never post to accounting.

See `accounting-and-analytics.md` for the journal entry recipe (D 43000000
customers / C 70x sales + C 47700000 output IGI).

### Voiding — `POST /invoices/{id}/void`

Only allowed in `draft` or `issued` status
(`"Only draft or freshly issued invoices can be voided"`). Moves to `voided`; if
it had been issued, it reverses the journal entries with
`accounting.reverse_entries_for_source(db, JournalSource.invoice, invoice.id)`.
The endpoint's comment makes clear that the standard way to correct an invoice
is a credit note, not a voiding.

---

## 6. Credit notes

A credit note is simply an `Invoice` with `kind=credit_note` and
`rectifies_invoice_id` pointing to the corrected invoice. It is created through
the same `POST /invoices` endpoint (passing `kind` and `rectifies_invoice_id` in
the `InvoiceIn`). When issued, `post_invoice` detects the `kind` and generates
the **mirror** journal entry of the invoice (debit↔credit reversed). In the
PDF, the template prints the title **ABONO** (credit note).

---

## 7. Service catalog and ServicePicker

### `Service` model (`services.py`)

Reusable items for invoice/quote lines: `code` (optional SKU, unique per org via
`uq_services_org_code`), `name`, `description`, `unit_price`, `tax_id`,
`category_id` (income category), `active`.

### `/services` endpoints (`services/router.py`)

- `GET /services` — search by `name`/`code`, `active` filter.
- `GET /services/{id}`, `POST /services`, `PUT /services/{id}`.
- `POST /services/{id}/archive` — sets `active = False` (soft archive).
- `_assert_code_free` ensures the optional SKU is unique (`ConflictError`).

### ServicePicker (frontend)

`frontend/components/app/service-picker.tsx` is a search combobox used in the
invoice and quote editors
(`frontend/app/(app)/invoices/invoice-editor.tsx`,
`.../quotes/quote-editor.tsx`). The input works as **free text + picker**:
while typing it reports plain text (`onFreeText`), and when a catalog
suggestion is chosen it returns the full `Service` (`onPick`), filling in
`service_id`, `description`, `unit_price` and `tax_id` on the line. It searches
against `/services?active=true&q=...` with debounce.

---

## 8. Quotes and conversion to invoice

In `backend/app/modules/quotes/router.py`. Quotes are `Invoice` rows with
`kind=quote` that reuse `_apply_lines`, `_load`, `_money_sum`, `InvoiceOut` and
`render_invoice_pdf` from the invoicing module.

Statuses: `draft → issued → sent → (accepted | rejected) → invoiced`.

Main endpoints:

- `GET/POST/PUT /quotes` — list and CRUD (always `kind=quote`). On create/edit,
  if no `series_id` is passed, it uses `_default_quote_series_id` (the default
  series of type `quote`).
- `POST /quotes/{id}/issue` — numbers from the quote series; **does not post to
  accounting** ("issuing a quote never posts to accounting").
- `GET /quotes/{id}/pdf` — the PDF prints **PRESUPUESTO** (quote). A draft is
  rendered on the fly; an issued quote stores an immutable PDF
  (`_ensure_stored_pdf`).
- `POST /quotes/{id}/send` — email delivery with `_send_quote_email` (uses the
  same SMTP machinery, but with `EmailTemplateKind.quote_send` and default
  Spanish texts `QUOTE_DEFAULT_SUBJECT`/`QUOTE_DEFAULT_BODY`, since the shared
  fallback uses invoice wording).
- `POST /quotes/{id}/accept` and `/reject` — only from `issued`/`sent`
  (`_OPEN_STATES`).

### Conversion — `POST /quotes/{id}/convert`

Converts the quote into a **new draft invoice**. Key details (docstring of
`convert_quote`):

- Convertible statuses: `issued`, `sent`, `accepted` (`_CONVERTIBLE_STATES`).
  Rejects if it is already `invoiced`.
- Lines are **rebuilt** through the normal pipeline (`_apply_lines`) instead of
  being copied, so **fresh tax snapshots** are recalculated: a rate change
  between quote and invoice is picked up.
- The resulting invoice stores `source_quote_id = quote.id`; the quote moves to
  `invoiced`. Returns `ConvertedInvoiceOut` (includes `source_quote_id`).

---

## 9. Recurring invoices

Models in `recurring.py`; logic in `recurring/service.py`; API in
`recurring/router.py`; cron in `recurring/tasks.py`.

### `RecurringInvoice` (template)

Stores invoice defaults plus `template_lines` (JSON:
`[{description, qty, unit_price, discount_pct, tax_id}]`). Scheduling fields:

- `frequency`: `RecurringFrequency` (`weekly`, `monthly`, `quarterly`, `yearly`).
- `interval`: every N frequency units (e.g. every 2 months).
- `next_run_date`, `end_date` (optional).
- `auto_issue` (default `True`) — issue + post to accounting automatically.
- `auto_send` (default `False`) — send by email after issuing.
- `active`, `last_run_at`.

Templates whose `next_run_date` is in the past are caught up when the worker
starts: the cron generates the overdue invoices all at once, month by month.

### Calendar arithmetic

`add_months(day, months)` does calendar-month arithmetic **clamping the day** to
the last day of the target month (e.g. Jan 31 + 1 month → Feb 28/29).
`advance_date(day, frequency, interval)` uses `timedelta(weeks=...)` for weekly
and `add_months` for the rest (`_MONTHS_PER_STEP`: monthly=1, quarterly=3,
yearly=12).

### Idempotent materialization

`RecurringRun` (table `recurring_runs`) audits every materialization, **one per
`(recurring_invoice_id, run_date)`**, guaranteed by
`uq_recurring_run_date`. Statuses: `created`, `issued`, `sent`, `failed`.

`materialize(db, template, run_date)` builds the `Invoice` for one period:

- If `auto_issue` is off → it stays `draft` (run `created`).
- If `auto_issue` → it issues (`issue_invoice`), sets `due_date` from
  `contact.payment_terms_days`, posts to accounting (`post_invoice`) → run `issued`.
- If `auto_send` is also on and the contact has an email → it tries to send with
  `_try_send` (run `sent`). **A failed email never makes the run fail**: it is
  recorded as an error string and the `InvoiceEmail` is saved with status
  `failed`.

`run_once(db, template, actor_id)` materializes the **next scheduled period**
idempotently: if a `RecurringRun` already exists for `next_run_date`, it
returns it with `created=False` without duplicating, and in any case advances
`next_run_date` with `advance_date`.

### Cron / worker

`process_due_recurring_invoices()` (in `tasks.py`) runs without a request, so
it lists **all organizations** and processes each one inside
`tenant_context(org_id)`. It is *catch-up safe*: after an outage, each missed
period generates its own invoice (`while next_run_date <= today` loop), with a
commit per period. Each template uses its own session, so a broken template is
recorded as a `failed` run (`_record_failure`), advances the period and does not
poison the rest of the batch.

Cron registration in `backend/app/workers/main.py`:
`cron(run_recurring_invoices, minute={5}, run_at_startup=True)` (daily, minute 5,
also when the worker starts).

API endpoints: CRUD, `POST /recurring-invoices/{id}/pause` and `/resume`
(activate/deactivate), `POST .../run-now` (materializes the next period right
away, same code as the cron, without duplicating), `GET .../runs` (history). The
list view computes `next_amount` (projected amount of the next period with the
current tax rates) via `_next_amount`.

---

## 10. PDF generation (WeasyPrint)

In `backend/app/modules/invoicing/pdf.py`.

- **Lazy WeasyPrint import** inside `_render`: it needs system libraries
  (pango/cairo). If they are missing, it raises
  `InvalidStateError("PDF engine unavailable: WeasyPrint system libraries not
  installed")` instead of preventing the API from starting (surfaces as a 422).
- **Jinja2 templates editable in the DB**: `get_active_template(db)` returns the
  active default `PdfTemplate` (`is_default desc, created_at`), or the built-ins
  `DEFAULT_TEMPLATE_HTML`/`DEFAULT_TEMPLATE_CSS` (version 0). The `PdfTemplate`
  model is versioned (`version`) and editable with preview from the panel.
- **CSS also goes through Jinja**: so rules can use
  `{{ company.pdf_accent_color }}`, etc.
- **Logo as a data URI**: `get_logo_data_uri` embeds the logo
  (`company.logo_document_id`) as `data:{mime};base64,...`, so WeasyPrint needs
  no network access.
- **Per-company accent color**: `CompanySettings.pdf_accent_color`
  (default `#1a3a6b`) tints the top bar, titles, table header and total.
- **Titles by type**: the template prints `FACTURA` (invoice), `ABONO`
  (credit_note) or `PRESUPUESTO` (quote), and switches "Vencimiento"↔"Válido
  hasta" (due date ↔ valid until) and "Facturar a"↔"Presupuesto para" (bill to
  ↔ quote for) according to `invoice.kind.value`.
- `render_preview_pdf` renders a template draft against sample data
  (`_sample_context`) for the panel preview.

Template context: `invoice`, `contact`, `company` (`CompanySettings`), `css`,
`logo_src`.

### PDF persistence (`GET /invoices/{id}/pdf`)

- If `pdf_document_id` already exists, it returns the stored PDF
  (`read_bytes(doc.storage_path)`).
- Draft → renders on the fly (preview, does not persist).
- Issued/non-draft → renders, stores it as an immutable `Document`
  (`store_bytes`, `.pdf`), and sets `pdf_document_id` + `pdf_template_version`.
  The PDF of an issued document is immutable from the first rendering onward.

---

## 11. Email delivery (SMTP)

In `backend/app/modules/invoicing/emailer.py`.

- `get_default_smtp(db)` selects the default active `SmtpAccount`
  (`is_default desc, created_at`); if there is none, `InvalidStateError`
  ("No active SMTP account configured").
- `get_email_template(db, kind, language)` looks up an `EmailTemplate` by `kind`
  (`EmailTemplateKind`: `invoice_send`, `invoice_reminder`, `credit_note_send`,
  `quote_send`) and `language`; if there is none, it uses
  `DEFAULT_SUBJECT`/`DEFAULT_BODY` (Spanish). Subject and body are rendered with
  Jinja2 using the context `{invoice, contact, company}`.
- `send_invoice_email(...)` builds a MIME `EmailMessage` with an HTML body and
  the PDF attached (`{full_number}.pdf`), and sends it with `aiosmtplib.send`
  using `start_tls=account.use_tls` and the decrypted password
  (`decrypt_secret(account.password_encrypted)`). For credit notes it uses the
  `credit_note_send` template.

### Endpoint `POST /invoices/{id}/send`

- Rejects drafts (`"Issue the invoice before sending it"`).
- `to_addr` defaults to the contact's email; errors if the contact has no email.
- Reuses the immutable PDF (renders and persists it if it is the first time).
- Records an `InvoiceEmail` (statuses `queued`/`sent`/`failed`). If sending
  succeeds and the status was `issued`, it moves to `sent` and stamps `sent_at`.
  A failure is saved with the error and then `InvalidStateError` is raised.

Recurring invoices with `auto_send` reuse this same logic via `_try_send`.

---

## 12. Public shared links (share links)

In `backend/app/modules/invoicing/share.py`. Applies to invoices, credit notes
and quotes (all are `Invoice` rows).

### Management (authenticated, accountant role)

- `POST /invoices/{id}/share` → returns `{token, url}`. It generates the
  `share_token` **lazily** on first use
  (`secrets.token_urlsafe(24)` → 32 URL-safe characters). Repeated calls return
  the **same** token (links already sent keep working). Rejects drafts
  (`"Draft documents cannot be shared — issue them first"`).
- `DELETE /invoices/{id}/share` → **revokes** by setting `share_token = None`.
  Idempotent; a later `share` mints a **new** token and the old links are dead.

The `url` is built as `{get_infra().public_url}/share/{token}`.

### Public endpoints (no authentication)

- `GET /api/public/documents/{token}` → `PublicDocumentOut` (JSON with company,
  customer, lines and totals).
- `GET /api/public/documents/{token}/pdf` → the same immutable PDF as the
  internal endpoint (persists it on first access).

**Multi-tenancy of the public link**: public endpoints run without a user, so
there is no tenant context. The token lookup runs inside `untenanted()` — the
unguessable token **is the access capability** — and every subsequent
org-scoped read (company settings, contact, template, stored document) is
wrapped in `tenant_context(invoice.organization_id)` so that nothing leaks
across organizations. Unknown/revoked tokens and drafts return 404
(`_load_shared`).

### `/share/[token]` page (frontend)

`frontend/app/share/[token]/page.tsx` consumes `/public/documents/${token}` to
display the document and links the PDF via `/api/public/documents/${token}/pdf`.

---

## 13. Import endpoint (historical data)

`POST /invoices/import` (admin role; used by `backend/scripts/import_holded.py`, see [migration-from-holded.md](migration-from-holded.md)), in `router.py` with `InvoiceImportIn`.
It preserves **verbatim** the `full_number`, dates and payment status of the
source system:

- **Deduplication**: rejects if an invoice with that `full_number` already
  exists (`"Invoice {full_number} already imported"`).
- **Status by paid amount** (`paid_amount`):
  `>= total` → `paid`; `> 0` → `partially_paid`; otherwise → `issued`.
- **Reconstructed tax rate**: `rate = tax_total / subtotal * 100` (to 2
  decimals) if there is a `subtotal`.
- Creates the invoice with `series_id=None` (number preserved, not reserved from
  a series), `issued_at` stamped, and **a single line** with the explicit tax
  snapshot.
- **Posts to accounting** by calling `accounting.post_invoice(db, invoice,
  income_account=body.income_account_code)`: the issue journal entry (D
  customers / C sales + IGI) **is** generated even if the invoice arrives
  already paid. What is **not** generated on import is the collection/payment
  entry; that posting only arises from bank reconciliation (see the note on
  *settled* documents in `accounting-and-analytics.md`).

There is a twin endpoint for purchases: `POST /expenses/import` (see
`expenses-and-scanner.md`).

---

## 14. Invoice list

`GET /invoices` (`list_invoices`) returns `InvoiceListOut` with:

- Filters: `q` (number or customer name), `status`, `kind`, `date_from`/`date_to`
  (on `issue_date`), `tag`, `contact_id`, `limit`/`offset`.
- If `kind` is not passed, it **excludes quotes** (`kind != quote`) — quotes live
  in their own `/quotes` module.
- `total`, `sum_subtotal`, `sum_tax`, `sum_total` cover the **whole filtered
  set**, not just the returned page.
- Each item includes `contact_name` and `effective_status` (with derived
  `overdue`).
