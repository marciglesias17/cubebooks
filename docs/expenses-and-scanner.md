# Expenses and AI Invoice Scanner (AI + email)

Documentation for the purchases side of CubeBooks: the expense model and its
state machine, manual creation, the AI invoice scanner (Anthropic) and email
ingestion (IMAP).

Reference files:

- `backend/app/db/models/expenses.py` — `ExpenseDocument`, `Expense`, `ExpenseLine`
- `backend/app/db/models/documents.py` — `Document` (content-addressed storage)
- `backend/app/db/models/ai.py` — `AIJob` (AI call ledger)
- `backend/app/db/models/mail.py` — `EmailMessage`, `EmailSender`
- `backend/app/modules/expenses/{router,service}.py` — expenses and ingestion pipeline
- `backend/app/modules/ai/{extractor,router}.py` — AI extraction and cost ledger
- `backend/app/workers/main.py` — arq worker (`extract_expense_document`)
- `backend/app/workers/mail.py` — IMAP poller
- `backend/app/core/settings_service.py` — `AISettings`

---

## 1. Models and state machine

### `ExpenseDocument` — incoming document

Represents a received purchase document (via upload/email/migration) that flows
through a review state machine before becoming an `Expense`.

```python
class ExpenseDocSource(str, enum.Enum):
    upload = "upload"
    email = "email"
    migration = "migration"

class ExpenseDocStatus(str, enum.Enum):
    received = "received"
    extracting = "extracting"
    pending_review = "pending_review"
    approved = "approved"
    rejected = "rejected"
    duplicate = "duplicate"
```

Typical flow:
`received → extracting → pending_review → (approved | rejected | duplicate)`.

Fields: `source`, `document_id` (FK to the binary), `email_message_id` (optional),
`received_at`, `status`, AI results (`ai_extraction` JSON, `ai_confidence`,
`ai_model`), `review_flags` (JSON, e.g. `["new_sender", "dmarc_fail"]`),
`reviewed_by`/`reviewed_at`.

### `Expense` — accounting expense

This is the record that matters for accounting, created when a document is
**approved** or through manual creation.

```python
class ExpenseStatus(str, enum.Enum):
    pending = "pending"
    paid = "paid"
    disputed = "disputed"
```

Key fields: `expense_document_id` (optional), `internal_number`
(PUR numbering), `contact_id` (**nullable** — personal mode), `merchant`
(merchant name), `supplier_invoice_number`, `issue_date`/`due_date`,
`currency`/`fx_rate`, `subtotal`/`tax_total`/`total`, `category_id`, `tax_id`,
`status`, `tags`, `payment_method`, `notes`, and `lines` (`ExpenseLine`).

**Business dedup constraint** (`__table_args__`):

```python
UniqueConstraint("contact_id", "supplier_invoice_number", "total",
                 name="uq_expenses_business_dedup")
UniqueConstraint("organization_id", "internal_number",
                 name="uq_expenses_internal_number")
```

The first implements the rule "same supplier + invoice number + total = the
same expense" to prevent double entry. The second makes the internal number
unique per organization.

---

## 2. PUR internal numbering

`_assign_internal_number(db, expense)` (in `expenses/router.py`) reserves the
next number from the default number series of type `SeriesDocType.purchase`
using `invoicing_service.next_number`. The `purchase` series is seeded with
`prefix="PUR"`, `format="%NNNNN%"` and `year_reset=False` (seed in `seeds.py`),
producing `PUR00001`, `PUR00002`, … If no series is configured, the expense is
left unnumbered.

---

## 3. Creating / approving expenses

### Supplier resolution — `_resolve_supplier`

Shared by approval and manual creation. It accepts three modes:

1. `contact_id` of an existing supplier.
2. `new_supplier_name` (+ optional tax_id/iban/email) → **creates the contact**
   on the fly (`ContactKind.supplier`, flush).
3. `merchant` (merchant name only) → **personal mode**: returns `None`, no
   contact is created and the name is stored in `Expense.merchant`.

If none is given, `InvalidStateError("Provide contact_id, new_supplier_name or
merchant")`.

### Accounting hook — `_post_expense_journal`

Posts the purchase **only in business organizations**:

- **Personal** organizations track spending without formal books → it does not
  touch the journal (`OrganizationKind.personal` → return).
- **Merchant-only** expenses (no `contact_id`) have no supplier account to
  credit → return.
- In all other cases, it imports `accounting.service` and calls `post_expense`
  (recipe: D expense + D 47200000 input IGI (Andorran VAT) / C 40000000 suppliers — see
  `accounting-and-analytics.md`).

### Approve — `POST /expenses/documents/{id}/approve`

Receives the reviewed and possibly corrected fields (`ApproveRequest`). Steps:

1. The document status must be `pending_review`/`extracting`/`received`.
2. `_resolve_supplier`.
3. If there is a contact, it checks `_find_business_duplicate` (same supplier +
   number + total). If it is a duplicate, it marks the document `duplicate` and
   raises `ConflictError`.
4. Creates the `Expense`, assigns the internal number, marks the document
   `approved` (`reviewed_by`/`reviewed_at`), and runs `_post_expense_journal`.

### Create manually — `POST /expenses`

`create_expense` with `ExpenseCreateIn`: same supplier resolution and dedup,
with no source document required. At least one of `contact_id`,
`new_supplier_name` or `merchant` is required.

### Paid/pending toggle — `PATCH /expenses/{id}`

`update_expense` with `ExpensePatchIn`. It only edits `status`, `category_id`,
`due_date`, `payment_method`, `tags` and `notes`. **Amounts are immutable**
after approval (they belong to the document and its journal entry); the payment
status is changed here or through bank reconciliation (which also posts the
payment leg).

### Reject — `POST /expenses/documents/{id}/reject`

Marks the document `rejected` with an optional `reason`.

### Import — `POST /expenses/import`

Historical migration (admin role, `ExpenseImportIn`); it preserves
`internal_number`. Dedup by internal number; in addition, if it collides with
the business dedup constraint (two genuine historical documents with the same
supplier/number/total), it **disambiguates** the `supplier_invoice_number` by
appending `(internal_number)` instead of failing. It posts with `post_expense`.
`status=paid` by default.

---

## 4. AI invoice scanner

### General pipeline

1. **Upload** — `POST /expenses/documents/upload` (multi-file). Each PDF goes
   through `ingest_document`; if it is new, it enqueues the arq job
   `extract_expense_document` with the document id.
2. **arq worker** — `extract_expense_document(ctx, doc_id)` in
   `backend/app/workers/main.py`.
3. **Extraction** — `extract_invoice(...)` in `ai/extractor.py`.
4. **Review** — the document stays in `pending_review` with the extraction, the
   confidence and flags; the review dialog lets the operator approve (creates
   the expense + journal entry).

### The `extract_expense_document` worker

- The job args carry no organization: it locates the `ExpenseDocument`
  **untenanted**, and then runs everything inside
  `tenant_context(doc.organization_id)`.
- It only processes documents in `received`/`extracting` (idempotent).
- If the binary is not `application/pdf`, it sets `pending_review` with the
  `not_pdf` flag.
- It sets `extracting`, calls `check_budget(db)`, gathers expense categories
  (`expense_category_names`) and runs `extract_invoice`.
- It saves `ai_extraction`, `ai_confidence`, `ai_model`; recomputes
  `review_flags`: adds `not_an_invoice` if `is_invoice=false` and
  `low_confidence` if the confidence is below
  `AISettings.confidence_review_threshold` (0.85 by default). A successful pass
  discards earlier `extraction_failed` flags.
- On exception, it leaves `pending_review` with the flag
  `extraction_failed: {exc}`.

### `extract_invoice` — Anthropic call

- Model and options come from `AISettings` (`model` defaults to
  `claude-opus-4-8`; `extra_instructions` are appended **after** the cacheable
  system prefix).
- It records an `AIJob` (`kind=extract_invoice`, `status=running`) before
  calling.
- It uses **native PDF input** + **structured outputs**: `client.messages.parse`
  with the Pydantic schema `InvoiceExtraction` as `output_format`. The PDF is
  sent as a base64 `document` block (`{"type": "document", "source": {"type":
  "base64", "media_type": "application/pdf", ...}}`).
- **Retry + fallback**: the first use of a structured-output schema compiles it
  server-side and may return 400. The code catches `anthropic.BadRequestError`:
  - `"grammar compilation"` (transient timeout) → waits 15 s and retries once.
  - `"schema is too complex"` (deterministic rejection) → goes straight to the
    fallback.
  - The `_extract_without_grammar` fallback asks for **plain JSON** (removes
    `output_format`, adds the JSON Schema to the system prompt, extracts the
    `{...}` object from the text) and validates it with **the same Pydantic
    model** `InvoiceExtraction`.
- When finished, it marks the `AIJob` `done` and stores `tokens_in`/`tokens_out`
  and `cost_estimate` (`_estimate_cost`, with € per Mtok prices per model in
  `_PRICE_PER_MTOK`). On error, the `AIJob` is set to `failed` and the error is
  re-raised.

### `InvoiceExtraction` schema

Fields: `is_invoice`, `supplier_name`, `supplier_tax_id`, `supplier_iban`,
`supplier_email`, `invoice_number`, `issue_date`/`due_date` (ISO), `currency`,
`subtotal`, `tax_amount`, `tax_rate`, `total`, `lines` (`ExtractedLine[]`),
`suggested_category`, `human_summary` (a sentence in Spanish) and `confidence`
(0-1). The `SYSTEM_EXTRACTOR` system prompt is tailored to an Andorran company
(IGI).

### Job ledger and budget guard

- `AIJob` (table `ai_jobs`) records every call with token usage and estimated
  cost, so the monthly budget guard can enforce the configured cap.
- `monthly_spend_eur(db)` sums the `cost_estimate` of the current calendar
  month.
- `check_budget(db)` raises `InvalidStateError` if `spent >=
  AISettings.monthly_budget_eur` (€50 by default).
- Endpoints in `ai/router.py`: `GET /ai/jobs` (latest jobs) and `GET /ai/spend`
  (this month's spend vs budget, `budget_exhausted`, model).
- `POST /expenses/documents/{id}/reextract` re-enqueues the extraction (clears
  `extraction_failed` flags).

### Review dialog → approve

The operator reviews the extraction in `pending_review`, corrects fields if
needed and approves via `POST /expenses/documents/{id}/approve`, which
**creates the expense and its journal entry** (section 3).

---

## 5. Email ingestion (IMAP)

In `backend/app/workers/mail.py` (paperless-ngx pattern). There is no
`modules/mail/` module; the poller lives in the worker.

### Cron cycle

`poll_all_accounts()` (cron `poll_mailboxes`, every 2 minutes and on worker
startup — see `workers/main.py`). It runs without a request: it lists the active
`ImapAccount` rows **untenanted**, and polls each one inside
`tenant_context(account.organization_id)` so that messages, documents and
expenses land in the account's organization (**tenant-scoped per account**
isolation).

### `process_account` — per mailbox

- IMAP login with the decrypted password (`decrypt_secret(secret_encrypted)`)
  and reading of the `folder_inbox` folder (INBOX by default).
- **The mailbox is never touched**: messages are read with `mark_seen=False`
  (BODY.PEEK, they stay unread) and are not moved, labeled or flagged. Until
  December 2026 they were marked as read and moved to `Processed`/`Errors`;
  with no alias configured, that pulled all normal mail out of the inbox
  (migration `0009`).
- Progress lives on the account as a **UID cursor**: `last_uid` (the highest UID
  already read from `folder_inbox`) together with `uid_validity` (the folder's
  `UIDVALIDITY` it is valid for). Each pass requests the UIDs above the cursor
  and downloads only those.
- **Cursor rebuild**: if `last_uid` is NULL (first pass, or the host, user or
  folder was changed in **Ajustes** (Settings)) or the server has changed the
  `UIDVALIDITY`, only the messages from the last `CURSOR_REBUILD_LOOKBACK_DAYS`
  days (7) are read and the cursor is set to `UIDNEXT - 1`. Dedup by
  `Message-ID` avoids duplicating what was already ingested.
- **Failures**: if a message fails, the pass is cut short and the cursor stays
  right before it, so the next pass retries it. During a rebuild the cursor is
  not saved until the whole window has gone well.
- Messages not addressed to any alias in `invoice_aliases` are skipped (with
  the list empty the whole mailbox is processed, but still without moving
  anything).

### `_process_message` — per message

- **Level 1 dedup**: by `Message-ID` + account (`uq_email_msgid`). If the
  `EmailMessage` already exists, it does not reprocess.
- Stores the raw `.eml` as the source of truth (`Document`, `message/rfc822`).
- **Sender trust** (`_sender_trust`): checks against allow/block lists
  (`EmailSender`, full address first, then domain). Adds the flags
  `sender_blocklisted` or `new_sender`.
- **SPF/DKIM/DMARC** (`_auth_flags`): inspects the `Authentication-Results`
  header and adds `spf_fail`/`dkim_fail`/`dmarc_fail`.
- **PDF attachments** (`_extract_pdfs`): collects PDFs; expands **ZIPs one
  level** with anti zip-bomb limits (`MAX_ZIP_MEMBERS=20`,
  `MAX_ZIP_UNCOMPRESSED=50 MB`), adding the flags
  `zip_too_many_files`/`zip_too_large`/`zip_password_protected`/`zip_corrupt`.
- **No PDFs**: if the body contains download-link hints (`LINK_HINTS`, e.g.
  "descarga tu factura"), it sets `needs_review` with the flag
  `download_link_only` — it **never follows links** (a phishing vector).
  Otherwise, `ignored`.
- Creates the `EmailMessage` (with `auth_results`, status, etc.) and, unless the
  sender is on the blocklist, ingests each PDF with
  `ingest_document(source=email, email_message_id=..., review_flags=flags)`;
  new ones enqueue `extract_expense_document`.

### `EmailSender` — allow/blocklist

`pattern` (email or domain), `trust` (`allowlist`/`blocklist`/`unknown`) and
`auto_approve` (auto-approve **the extraction**, never the payment, for trusted
recurring senders — the field is read in `_sender_trust`, but approval remains a
review step).

---

## 6. Content-addressed storage and technical dedup

`Document` (`documents.py`) stores metadata for a **content-addressed** binary:
`sha256`, `storage_path`, `mime`, `size`, `original_filename`. Unique per
`(organization_id, sha256)` (`uq_documents_org_sha`) — the same bytes are never
stored twice.

`ingest_document(db, data, filename, source, ...)` (in `expenses/service.py`)
implements **technical dedup**:

- Computes the sha256 (`store_bytes`).
- If a `Document` with that sha already exists and already has an
  `ExpenseDocument`, it returns it with `is_new=False` (the same bytes do not
  create a second pending document).
- Otherwise, it creates/reuses the `Document` and creates the `ExpenseDocument`
  (`status=received`), returning `is_new=True`.

Upload, email and migration all share this. **Technical dedup** (same bytes,
sha256) is independent of **business dedup** (same supplier + number + total,
on `Expense`).
