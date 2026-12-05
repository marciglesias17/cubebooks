# Banking and reconciliation

Documentation for the banking module (accounts, statement import) and the CubeBooks
reconciliation engine. It covers the classic importer, the import wizard and the
full matching engine.

Reference files:

- `backend/app/db/models/banking.py` — `BankAccount`, `BankTransaction`, `ImportBatch`, `ImportProfile`.
- `backend/app/db/models/recon.py` — `Reconciliation`, `ReconciliationRule`, `ReconAlias`.
- `backend/app/modules/banking/router.py` — accounts, profiles, classic import and transactions API.
- `backend/app/modules/banking/importer.py` — CSV parsing, deduplication and `import_rows`, seed profiles.
- `backend/app/modules/banking/wizard.py` — import wizard (preview / validate / commit).
- `backend/app/modules/recon/engine.py` — reconciliation engine (the crown jewel).
- `backend/app/modules/recon/router.py` — reconciliation API (run, match, candidates, rules…).
- `backend/app/core/settings_service.py` — `ReconciliationSettings`.
- `backend/app/modules/accounting/service.py` — `post_reconciliation`, `_reconciliation_lines`.
- Frontend: `frontend/app/(app)/recon/*`, `frontend/components/app/import-wizard/*`.

---

## 1. Bank accounts

### `BankAccount` (`backend/app/db/models/banking.py`)

Every bank account or cash box of the organization is a `bank_accounts` row. Fields:

| Field | Type | Notes |
|---|---|---|
| `name` | `String(100)` | Display name. |
| `kind` | `BankAccountKind` | `bank` (default) or `cash` (cash box). |
| `currency` | `String(3)` | Account currency, `EUR` by default. |
| `iban` | `String(42)` optional | Account IBAN. |
| `default_import_profile_id` | FK → `import_profiles.id` | Suggested default import profile. |
| `current_balance` | `Numeric(15,2)` | Balance (computed from the transactions). |
| `ledger_account_code` | `String(10)` | **Ledger account it points to** in the chart of accounts (PGC-style 57x subgroup). Defaults to `57200000`. |

`ledger_account_code` is the link to the chart of accounts: when a reconciliation
generates a journal entry, the "bank leg" of the entry is posted against this code
(see `post_reconciliation` in `accounting/service.py`). This way, each bank account
can be mapped to a different 572x account (one per bank) or to a 570x account for cash.

The account currency is used as a *fallback* when a statement row has no currency of
its own (`currency = row.currency or account.currency` in `import_rows`).

### Accounts API (`banking/router.py`)

- `GET  /banking/accounts` — lists all accounts ordered by name. Any authenticated user.
- `POST /banking/accounts` — creates an account (`accountant` role). Returns 201.
- `PUT  /banking/accounts/{account_id}` — updates it (`accountant` role).

The `AccountIn` input *schema* sets the defaults (`kind=bank`,
`currency="EUR"`, `ledger_account_code="57200000"`). `AccountOut` adds `id` and
`current_balance`.

---

## 2. Statement import (classic flow)

The classic importer (`banking/importer.py` + endpoints in `banking/router.py`)
requires a pre-existing `ImportProfile` describing how to read the CSV. The wizard
(section 3) inverts this flow. Both share the same `import_rows` and the same
deduplication.

### 2.1. `ImportProfile`

A profile maps CSV columns to the canonical transaction model. Fields
(`backend/app/db/models/banking.py`):

| Field | Default | Description |
|---|---|---|
| `name` | — | Profile name. |
| `bank_label` | `null` | Bank label (optional). |
| `column_mapping` | — (required JSON) | Dictionary `canonical_field → CSV column(s)`. |
| `date_format` | `"%Y-%m-%d"` | `strptime` format of the dates. |
| `decimal_separator` | `"."` | Decimal separator (`.` or `,`). |
| `delimiter` | `","` | Column delimiter. |
| `encoding` | `"utf-8"` | File encoding. |
| `skip_rows` | `0` | Rows to skip before the header. |
| `is_builtin_seed` | `false` | `true` for the seed profiles (they remain editable). |

**Mappable fields** (`MAPPABLE_FIELDS` in `importer.py`): `booking_date`, `value_date`,
`amount`, `currency`, `description`, `counterparty_name`, `counterparty_iban`,
`structured_ref`, `external_id`, `fee`, `original_amount`, `original_currency`,
`fx_rate`. Only `booking_date` and `amount` are required; `validate_mapping()`
rejects unknown fields or mappings that do not include those two.

#### `column_mapping` with fallback columns (list fallback)

The value of a field in `column_mapping` can be a **string** (one column) or a
**list of columns** that acts as an order of preference: the first column with
content wins. Logic in `parse_csv` → inner function `col()`:

```python
candidates = source if isinstance(source, list) else [source]
for candidate in candidates:
    value = raw.get(candidate)
    if value and value.strip():
        return value.strip()
return None
```

The Wise profile uses it for the counterparty, which Wise spreads across different
columns depending on the type of transaction:

```python
"counterparty_name": ["Payee Name", "Payer Name", "Merchant"],
```

That is: if `Payee Name` is present (outgoing payment) it is used; otherwise
`Payer Name` (incoming payment); otherwise `Merchant` (card purchase).

### 2.2. Seed profiles (`BUILTIN_PROFILES`)

They are seeded on first start (`backend/app/seeds.py`, for both `business` and
`personal` organizations) only if the `import_profiles` table is empty, with
`is_builtin_seed=True`. They remain fully editable from the panel. There are five:

1. **MoraBanc (Excel→CSV export)** — `bank_label="MoraBanc"`; dates `%d/%m/%Y`, decimal
   `.`, delimiter `,`. Maps `Fecha operación`, `Fecha valor`, `Concepto`, `Detalle`
   (counterparty), `Importe`, `Divisa`.
2. **Wise (CSV export)** — dates `%d-%m-%Y`. Uses the fallback list for the
   counterparty, `TransferWise ID` as `external_id`, and includes `Total fees`,
   `Source amount (after fees)`, `Source currency`, `Exchange rate`.
3. **Revolut Business (CSV)** — dates `%Y-%m-%d`; `Date completed (UTC)`, `Amount`,
   `Payment currency`, `Payer` (counterparty), `ID` as `external_id`, `Total fees`,
   `Orig amount`, `Orig currency`.
4. **N26 (CSV)** — dates `%Y-%m-%d`; `Booking Date`, `Value Date`, `Amount (EUR)`,
   `Payment Reference` (description), `Partner Name`, `Partner Iban`, `Original Amount`,
   `Original Currency`, `Exchange Rate`. N26 has no stable id, so it does not map
   `external_id` (deduplication falls back to the hash — see 2.3).
5. **Generic (Fecha; Concepto; Importe)** — `bank_label=None`; dates `%d/%m/%Y`,
   **decimal `,` and delimiter `;`** (Spanish convention). Only `Fecha`, `Importe`,
   `Concepto`.

### 2.3. Two-level deduplication

Re-importing a file (or overlapping ranges) must be a no-op. Deduplication happens at
two levels inside `import_rows`, plus a whole-file short-circuit.

#### Whole-file short-circuit (→ 409)

Before processing rows, `import_rows` computes the SHA-256 of the complete bytes
(`file_sha256`) and looks for a previous `ImportBatch` with the same hash **in the same
account**. If one exists, it raises `ConflictError` (HTTP 409):

```python
raise ConflictError(
    f"This exact file was already imported on {duplicate_file.created_at:%Y-%m-%d}"
)
```

This stops an identical re-upload of the same file without walking through the rows.
(The wizard also applies this short-circuit: the hash covers the uploaded bytes, Excel
included.)

#### Level 1 — `external_id` keyed by `(id, amount)`

When the bank provides a stable id (Wise `TransferWise ID`, Revolut `ID`, OFX
`FITID`) it is used as the first layer. **But the deduplication key is NOT just the id:
it is the pair `(external_id, amount)`.**

Reason (the *bug* that forced it): some banks **reuse the same id across related
transactions**. In particular, Wise uses the same `CARD` id for a **card authorization
and its later reversal**. If we deduplicated by id alone, the reversal (with the
opposite amount) would be discarded as a duplicate of the authorization, and the
balance would be wrong. That is why `existing_external` is a `dict[id → set(amounts)]`:

```python
existing_external = {}
for ext_id, amount in (...):
    existing_external.setdefault(ext_id, set()).add(str(amount))
...
if row.external_id and str(row.amount) in existing_external.get(row.external_id, ()):
    duplicated += 1
    continue
```

A row with an already-seen id **but a different amount** is not considered a duplicate.
So that the unique constraint `uq_banktx_external (bank_account_id, external_id)` does
not collide, when the id already exists it is persisted disambiguated with a `#N` suffix:

```python
external_id=(
    f"{row.external_id}#{len(existing_external.get(row.external_id, ()))}"
    if row.external_id and row.external_id in existing_external
    else row.external_id
),
```

#### Level 2 — SHA-256 `dedupe_hash` with an intraday occurrence index

For rows without a stable id (or as a second layer), `compute_dedupe_hash` is used: a
SHA-256 over stable fields **plus an occurrence counter within the same day**:

```python
parts = "|".join([
    str(account_id),
    row.booking_date.isoformat(),
    str(row.amount),
    row.currency or "",
    _normalize_desc(row.description),   # upper + whitespace collapse
    row.structured_ref or "",
    str(occurrence_index),
])
return hashlib.sha256(parts.encode()).hexdigest()
```

The **occurrence index** (`occurrence_index`) is the key to the design (Firefly III
pattern): it counts how many identical rows in `(date, amount, description)` have
appeared before **within this file**:

```python
day_key = (row.booking_date, str(row.amount), _normalize_desc(row.description))
occurrence = day_counters.get(day_key, 0)
day_counters[day_key] = occurrence + 1
```

This way, two legitimate identical payments on the same day (e.g. two coffees of €2.50)
produce different hashes (occurrence 0 and 1) and both are imported; but when the same
file is re-imported exactly the same hashes are produced again and the rows are detected as
duplicates. The `existing_hashes` set is preloaded with all the hashes of the account
(including those of *soft-deleted* rows, on purpose, so that re-importing after a
deletion stays clean) and is extended during the loop.

Unique constraints backing it (`BankTransaction.__table_args__`):

- `uq_banktx_external (bank_account_id, external_id)`
- `uq_banktx_dedupe (bank_account_id, dedupe_hash)`

### 2.4. `ImportBatch`

Every import creates an `ImportBatch` (`import_batches`) with: `filename`,
`file_sha256`, `source_format`, `import_profile_id`, `rows_total`, `rows_imported`,
`rows_duplicated`, `imported_by`. It is the record that makes the file short-circuit
possible (lookup by `file_sha256`) and provides the import history.

`BankTransaction` also stores `raw_payload` (JSON with the original non-empty columns
of the row) and `source_format` (`csv`, `n43`, `camt053`, `ofx`, `manual`,
`migration`). New transactions are born with `status = unmatched`.

### 2.5. Classic importer endpoints (`banking/router.py`)

- `GET  /banking/profiles`, `POST /banking/profiles`, `PUT /banking/profiles/{id}` — profile
  CRUD. Creation/editing validates the mapping with `importer.validate_mapping`.
- `POST /banking/accounts/{account_id}/import/preview?profile_id=…` — *dry run*: parses with
  the profile and returns `ImportPreview` (`rows_total`, `rows_valid`, `errors[:50]`,
  `sample[:10]`). **It writes nothing.**
- `POST /banking/accounts/{account_id}/import?profile_id=…` — real import. Parses,
  calls `import_rows`, audits and *commits*. Returns `BatchOut`.
- `GET  /banking/accounts/{account_id}/batches` — history of batches for that account.

### 2.6. Transactions (`banking/router.py`)

- `GET  /banking/transactions` — filterable, paginated list. Filters: `account_id`,
  `status`, `category_id`, `q` (searches `description`/`counterparty_name`/`structured_ref`),
  `date_from`, `date_to`, `limit` (1–500, default 100), `offset`. Returns `TxPageOut`
  (`items` + `total` of the filtered set). Excludes *soft-deleted* rows.
- `PATCH /banking/transactions/{tx_id}` — categorization in **personal mode**: sets or
  clears (`{"category_id": null}`) the transaction's `category_id`. The category is
  looked up with a tenant-filtered *get* (a category from another organization cannot be found).
- `DELETE /banking/transactions/{tx_id}` — *soft delete*: sets `deleted_at`. The row (and its
  `dedupe_hash`) survive so that re-imports stay clean.

---

## 3. The import wizard

`backend/app/modules/banking/wizard.py` (prefix `/banking/import`). It inverts the
classic flow: instead of requiring a profile, you upload the file, its structure is
**auto-detected** and a mapping is **suggested**; you iterate with dry-run validations
and finally confirm, optionally saving the configuration as a reusable `ImportProfile`.

It supports **CSV, XLS and XLSX**. Excel files are read into rows of strings (`.xlsx` with
`openpyxl` in `read_only`/`data_only` mode; `.xls` with `xlrd`) so that the rest of the
pipeline is identical. `_cell_to_str` normalizes cells: dates to ISO, integers without
floating-point noise, booleans to `1`/`0`. The file type is determined from the extension
and, if missing, from *magic bytes* (`PK\x03\x04` → xlsx; OLE signature `\xd0\xcf\x11\xe0…` → xls).

### 3.1. `POST /banking/import/preview` — auto-detection

Reads the file (`_read_tabular`) and returns `PreviewOut` with `encoding`, `delimiter`,
`header_row`, `headers`, `rows[:20]`, `total_rows` and `suggestions`. It writes nothing.
It accepts optional *overrides* (`delimiter`, `encoding`, `skip_rows`, `header_row`) to
redo the detection with the user's decisions.

**Encoding detection** (`_decode_csv`): if `encoding` is passed, it is used; otherwise,
UTF-8 BOM → `utf-8-sig`; then it tries `utf-8`; if that fails, `latin-1`.

**Delimiter detection** (`_detect_delimiter`): `csv.Sniffer` over the first 20 non-empty
lines, with `;,\t` as candidates; *fallback* to the candidate that appears most often.

**Header row detection** (`_detect_header_row`): bank exports (Holded/MoraBanc) often
carry title/metadata rows above the real header. It looks for the first row with
**≥2 non-numeric text cells** whose next row "parses differently" (contains numeric or
date cells).

**Mapping suggestions** (`_suggest`) — a combination of two strategies:

1. *By header name* (`_NAME_HINTS`): after stripping accents and lowercasing,
   hint substrings are searched, in order (order matters: earlier fields claim their
   column first):
   - `booking_date` ← fecha, date, booking
   - `amount` ← importe, amount, cantidad
   - `description` ← concepto, description, descripcion, detalle
   - `counterparty_name` ← beneficiario, payee, payer, contraparte, titular
   - `structured_ref` ← referencia, reference
   - `currency` ← divisa, currency
   - `fee` ← comision, fee
   - `external_id` ← `id` **only as a whole token** (`"Transaction ID"` yes, `"Divisa"` no).
2. *By content* (fallback): if no `booking_date` was found, a column whose values are all
   "date-ish" (`_DATE_RE`) is assigned to `booking_date`; if no `amount` was found, a
   numeric column **with mixed signs** (positive and negative) is assigned to `amount`.

**Debit/credit detection** (`_DEBIT_TOKENS = {debe, cargo}`, `_CREDIT_TOKENS = {haber, abono}`):
if there is a debit column and a credit column and `amount` was **not** detected,
`debit_credit_mode` is activated and `debit_column`/`credit_column` are returned.

`date_format` is also auto-detected (`_detect_date_format`, tries `%d/%m/%Y`,
`%d-%m-%Y`, `%Y-%m-%d`) along with `decimal_separator` (`_detect_decimal_separator`:
recognizes unambiguous grouped patterns such as `1.234,56` vs `1,234.56`).

### 3.2. `POST /banking/import/validate` — dry-run parsing

Parses **every row** with the chosen configuration (`_parse_rows`) without writing to
the DB. Returns `ValidateOut`: `valid_rows`, `error_rows[:50]` (with `row_number` and
message) and a normalized `sample[:10]` (`booking_date`, `amount`, `description`,
`counterparty_name`, `currency`).

`_parse_rows` reproduces the conventions of `importer.parse_csv` (same `_col` function
with fallback lists, same `_parse_decimal`) and adds **debit/credit synthesis**:
when there are `debit_column`/`credit_column`, the signed amount is computed as
`amount = credit - debit` before handing the rows to the shared importer.

`_load_mapping` validates the mapping JSON: known fields, `booking_date` required, and
debit/credit vs amount exclusivity (`debit_column` and `credit_column` go together; you
cannot map `amount` at the same time as debit/credit columns).

### 3.3. `POST /banking/import/commit` — real import

Reuses the shared importer (`importer.import_rows`), so **the whole-file SHA-256
short-circuit and the two per-row deduplication layers apply**, Excel included (the hash
covers the uploaded bytes). Returns `CommitOut` (batch id, counters and `profile_id` if a
profile was saved).

**Save as profile** (`save_profile_name`): persists a reusable `ImportProfile` with the
working configuration. Two details:

- A **debit/credit** configuration cannot be saved as a profile: the stored profile
  format has a single signed amount column and the classic importer cannot replicate the
  `credit - debit` synthesis. `InvalidStateError` is raised.
- The wizard's `header_row` is **absorbed into `skip_rows`** on save
  (`skip_rows = skip_rows + header_row`), so that the classic importer starts reading
  exactly at the header line.

When no profile is saved, `import_rows` only needs `profile.id`, so a transient
`SimpleNamespace(id=None)` is passed to it.

### 3.4. The 3-step wizard (frontend)

`frontend/components/app/import-wizard/` — all the state is client-side; the `File`
object is kept and resent on every `/validate` and `/commit`. Page at
`frontend/app/(app)/banking/import/page.tsx`.

- Step 1 — **Fichero y cuenta** ("File and account"; `step-file.tsx`): choose the target account and
  (optionally) a profile; uploading the file triggers `startPreview`. If an existing
  profile is chosen, its configuration is applied and **step 2 (the mapping) is skipped**.
  An account can be created on the fly.
- Step 2 — **Mapeo** ("Mapping"; `step-mapping.tsx`): adjust the structure (encoding / delimiter /
  header row — changing them re-triggers `/preview` because the headers may vary), map
  columns to fields (**Fecha** (Date) and **Importe** (Amount) are required), a *switch* for separate debit/credit columns (**Debe/Haber**),
  date format and decimal separator. It shows a **live dry-run validation**
  (debounced 500 ms) with the count of valid / error rows and a colored preview
  (green = valid, red = errors).
- Step 3 — **Confirmar** ("Confirm"; `step-confirm.tsx`): summary (account, file, profile, totals)
  and an import button, with an optional name to save the profile. A 409 (file already
  imported) is shown as a specific conflict error.

`import-wizard.tsx` orchestrates the steps: `configFromSuggestions` initializes from the
auto-detection; `configFromProfile` from a saved profile; `mergeAfterRestructure`
keeps the user's choices that are still valid after a structure change and fills the
gaps with the fresh suggestions.

---

## 4. The reconciliation engine (`recon/engine.py`)

The heart of the module. It is a **deterministic cascade with scoring** evaluated per
transaction. The module *docstring* summarizes the order; each level is detailed below
as it is implemented.

Sign convention: **amount > 0 (credit)** matches **open sales invoices**;
**amount < 0 (debit)** matches **pending expenses**.

### 4.0. Orchestration: `run_for_transaction`

For each `unmatched`/`suggested` transaction (already matched or excluded ones are skipped):

1. Loads `ReconciliationSettings` and the active rules ordered by `priority`.
2. **User rules** (`apply_rules`) → possible actions (level 0).
3. **Transfer detection** (`detect_transfer`) if `detect_transfers` is on;
   if it handles the transaction completely, it ends.
4. Loads candidates (`load_candidates`) and aliases (`alias_contact_ids`).
5. **Cascade** (`evaluate`): returns a single `Match` (auto) or a list of suggestions.
6. If auto → `apply_match`. If suggestions → they are ranked, **grouped matching** is
   applied (if relevant) and `tx.suggestions` + `status` are persisted.

### 4.0.1. `normalize_counterparty` — the canonical counterparty key

Central function for comparing names. Uppercases, strips accents (NFKD), removes
punctuation **without inserting spaces** (so `"S.L.U."` collapses to `"SLU"`) and drops
legal-form suffixes:

```python
LEGAL_SUFFIX_TOKENS = frozenset({
    "SL", "SLU", "SA", "SAU", "GMBH", "LLC", "LTD", "LIMITED", "INC", "BV", "OU", "SARL",
})
```

Result: `"COLDHOSTING S.L."` and `"ColdHosting SL"` produce the same key `COLDHOSTING`.

`_names_similar(tx_key, contact_name)` decides whether two names "are the same":

1. Exact equality of normalized keys, **or** `fuzz.token_set_ratio >= 90`.
2. **Prefix match (names truncated by the bank)**: banks cut the counterparty in the
   middle of a word (`"WASABI TECHNOLO"`). They are treated as matching when every token
   of one name is a prefix (≥4 characters) of the corresponding token of the other.
   So `"WASABI TECHNOLO"` ~ `"WASABI TECHNOLOGIES LLC"` (which normalizes to `WASABI TECHNOLOGIES`).

### 4.0.2. Candidates: `load_candidates`

Returns the open documents on the correct side:

- **Credit** → `Invoice` with `kind = invoice` and `status` in
  `OPEN_INVOICE_STATUSES = (issued, sent, partially_paid, overdue)`.
- **Debit** → `Expense` with `status = pending`.

The open amount of each candidate is `total - paid`, where "paid" is aggregated in a
single query (`_paid_amounts`, `SUM(Reconciliation.amount_applied)` grouped by
`target_id`) to avoid O(transactions × documents) queries in large migrations.
Only candidates with `amount_open > 0` are added.

**Historical mode** (setting `match_settled`): in addition to the open ones, it includes
**already-paid documents that have no recorded reconciliation payments** (migrated
backlog, settled in the source system before migrating), marked `settled=True`, with
`amount_open = total`. If a paid document does have real links (`paid != 0`) it is
skipped (nothing is left to offer). Details in 4.7.

### 4.1. Level 0 — User rules (`ReconciliationRule`)

`apply_rules` returns the actions of the **first active rule that matches**, evaluated by
ascending `priority`. `conditions` and `actions` are JSON.

Supported **`conditions`**:

- `sign`: `"credit"` / `"debit"` (filters by the sign of the amount).
- `amount_min` / `amount_max`: against `abs(tx.amount)`.
- `bank_account_id`: a specific account.
- `description_regex`: regex (case-insensitive) against `description + counterparty_name`.

**`actions`** applied in `run_for_transaction`:

- `set_category`: tags the transaction with an expense category (**personal mode**).
  `_apply_set_category` silently ignores invalid/foreign/malformed ids — a stale rule
  must never break a run.
- `auto_exclude`: sets `status = excluded` and ends.
- `writeoff_kind`: creates a `Reconciliation` link of type `writeoff` (with optional
  `writeoff_category_id`), posts it like any other reconciliation and sets
  `status = matched_auto`. `MatchedBy.rule`, `explanation = "regla: write-off"`.

### 4.T. Internal transfer detection (`detect_transfer`)

Before the cascade, if `detect_transfers` is on. It pairs a transaction with its
**counterpart of exactly the opposite amount in ANOTHER own account**, within
`TRANSFER_DATE_WINDOW_DAYS = 3` days.

`_transfer_counterparts` looks for unsettled transactions
(`status in (unmatched, suggested)`), `bank_account_id != tx.bank_account_id`,
`amount == -tx.amount`, within the time window (the tenant filter restricts it to the
organization).

**Auto-match only with bidirectional uniqueness**: `tx` must have exactly **one**
counterpart, and that counterpart must see exactly **one** candidate (which is `tx`).
Any other case only produces suggestions, on both legs (`_add_transfer_suggestion`
prepends a transfer suggestion on the opposite leg and marks it `suggested`).

`apply_transfer` **settles both legs together**: it creates one `Reconciliation` link per
leg (`target_type = transfer`, `target_id` = the counterpart transaction), both with
`amount_applied = abs(tx.amount)`. Both transactions become `matched_auto` (engine) or
`matched_manual` (manual) and their suggestions are cleared.

**No double entry**: `_reconciliation_lines` returns `None` for `target_type = transfer`
(a movement between own accounts has no P&L impact, and a bank-to-bank entry would
duplicate the balance). Even so, the primary link goes through `post_reconciliation` to
keep the posting path uniform; the counterpart leg deliberately never posts, so that even
if transfers generated a bank-to-bank entry in the future it could not be duplicated.

### 4.2. Level 1 — The reference contains the document number

`ref = normalized(structured_ref) + " " + normalized(description)`. For each candidate,
if its normalized `document_number` (with `len >= 4`) is contained in `ref`:

- **Open** document → **immediate auto-match**, `score = 100.0`,
  `explanation = "referencia contiene {number}"`.
- **Historical** (settled) document → accumulated; if `auto_match_settled` and there is
  exactly one, auto; otherwise it is offered as a suggestion.

### 4.3. Level 2 — Exact amount + known counterparty + date window

For candidates that satisfy `_amount_matches` (within tolerance) and `_date_ok`, it checks
whether the counterparty is "known", in this priority order:

1. **alias** — `candidate.contact_id` is among the learned aliases (`ReconAlias`).
2. **IBAN** — `tx.counterparty_iban` == the contact's IBAN.
3. **name** — `_names_similar` (includes the truncated prefix match).

`score = 98.0`, explanation `"{amount label} + contraparte conocida (alias|IBAN|nombre)"`.

- If there is **exactly one** level-2 candidate and it is not historical (or `auto_match_settled`) → auto.
- If there are several → the **date tiebreak** (`_date_tiebreak`) is attempted; if it does
  not resolve, all are returned as suggestions.

#### `_date_tiebreak` — monthly series resolver

Several candidates with the same amount (typical of **monthly subscriptions**) are
ambiguous as a set. But when one is **clearly the closest in date** the match is no
longer ambiguous: charges follow their invoice by a few days, while the "siblings" are a
month away. Condition for choosing the closest:

- The closest is **≤ 45 days** from the transaction, and
- The second is **≥ 15 days farther** than the first.

It requires all candidates to have a date. The explanation gets
`" (serie mensual: fecha mas cercana)"` appended. Historical ones only win here if
`allow_settled` (that is, `match_settled + auto_match_settled`).

### 4.3b. Level 3 — Exact amount + date window (no counterparty)

Candidates that match amount and date but whose counterparty was not recognized.
`score = 90.0`, explanation `"{amount label} en ventana de fechas"`.

- Exactly one → auto **if it is open**, or if it is historical only when
  `auto_match_settled` **and the amount is exact** (`amount_open == tx_abs`): without a
  known counterparty, an amount within tolerance is too weak to auto-link history.
- Several → `_date_tiebreak` or suggestions.

### 4.4. Level 4 — Fuzzy scoring (rapidfuzz)

For each candidate the following is computed:

- `name_score = fuzz.token_set_ratio(f"{tx_key} {ref}", f"{norm(contact)} {norm(doc no.)}")`.
- **Amount penalty**: `min(delta/amount * 100, 40)`.
- **Date penalty**: `min(days/date_window_days * 10, 20)`.
- `score = max(name_score - amount_penalty - date_penalty, 0)`.

Only candidates with `score >= suggest_threshold` enter the list. They are sorted
descending. **Auto-match** only if:

- `best.score >= fuzzy_auto_threshold`, **and**
- `best.score - runner_up >= fuzzy_margin` (a clear margin over the second), **and**
- the best one is **not historical**.

Otherwise, the 5 best are returned as suggestions. Explanation:
`"similitud {name_score}% con {name}"`.

### 4.5. Grouped matching (level G / "group")

`find_group_matches`: when no individual document matched, it looks for **combinations of
2..`GROUP_MAX_SIZE` (=4) open documents from the same counterparty** whose amounts add up
to `|tx.amount|` within tolerance. It is a bounded *subset-sum*:

- Only **open** documents (historical ones never enter groups) and with a contact.
- The counterparty is resolved with `resolve_counterparty_contacts` (alias → IBAN → name).
- Per contact: documents sorted **newest first**, limited to
  `GROUP_MAX_DOCS = 12` (subset-sum guard), combinations of size 2 to 4.

**Auto-match** only if there is **exactly one** combination **and** its sum is exact
(`== tx_abs`). Otherwise, up to `GROUP_MAX_SUGGESTIONS = 3` group suggestions
(`target_type = "group"`, `level = 5`, `score = 88.0`) are prepended to the individual
suggestions.

`apply_group_match` creates **one `Reconciliation` link per document** of the group, each
posted individually (historical ones do not post), refreshes the status of each document
and moves the transaction to matched.

### 4.6. Learned aliases (`ReconAlias`)

`ReconAlias` maps `pattern` (output of `normalize_counterparty`, `String(255)`) → `contact_id`,
with `UniqueConstraint(organization_id, pattern)` (one contact per pattern per organization).

- `learn_alias` does an **upsert** after every manual match: if the pattern does not
  exist, it creates it; if it exists with another contact, it reassigns it (the last
  manual decision wins). It does nothing with an empty pattern or a null `contact_id`.
- `alias_contact_ids` queries the learned contacts for the transaction's normalized
  counterparty; the engine queries them **before** name similarity (level 2, and in
  `resolve_counterparty_contacts` for groups).

This makes it possible to recognize payers/payees whose bank descriptor never resembles
the contact's legal name.

### 4.7. Settled / historical mode (`match_settled` + `auto_match_settled`)

Designed for **migrated backlogs**: documents already paid in the source system, with no
reconciliation links. With `match_settled` on, `load_candidates` offers them marked
`settled=True`.

- Explanations of historical candidates carry the prefix `SETTLED_PREFIX = "histórico: "`
  (applied by `_mk_match`).
- They **never post a journal entry**: `apply_match` and `apply_group_match` skip
  `post_reconciliation` when `candidate.settled`, and append `" (sin asiento)"` to the
  explanation (the payment was already recorded in the source; posting again would
  corrupt the books).
- By default they are **suggestion only**. Only with `auto_match_settled` **also** on can
  they **auto-match**, and only in unambiguous cases:
  - a single reference hit (level 1),
  - a single level-2 candidate,
  - a winner of the monthly-series date tiebreak (levels 2/3),
  - a single level-3 candidate **with an exact amount**.

Historical suggestions appear in the UI with the "Histórico" badge and the text
"— no genera asiento".

### 4.8. Honest explanation strings

`_amount_label` picks the wording according to the actual amount: `"importe exacto"` **only
when the amounts are equal**; otherwise `"importe similar (dif. +X.XX €)"` with the sign
of the difference. This way a reconciliation within tolerance (e.g. because of a fee)
is not misleadingly presented as exact.

### 4.9. Applying, partial reconciliation, undoing

**`apply_match`**: creates the `Reconciliation` link, posts (except historical ones) and
refreshes the document's payment status. The applied amount is
`applied = min(|tx.amount|, candidate.amount_open)`.

**Partial reconciliation**: since payments **accumulate** (`_paid_amounts` sums all of the
document's `amount_applied`), a transaction that covers only part of an invoice leaves it
as `partially_paid`; successive transactions complete it. `_refresh_target_status`:

- Invoice: `paid >= total` → `paid`; `paid > 0` → `partially_paid`.
- Expense: `paid >= total` → `paid`.

In a manual match an explicit `amount_applied` can be set (capped at `amount_open`).

**`unmatch`** (`recon/router.py`): deletes the links and **reverses the journal entries**
with the mirror reversal (`reverse_entries_for_source(JournalSource.reconciliation, link.id)` — posted
entries are never mutated). For paired transfers, it **also releases the counterpart
leg** (deletes its inverse link, reverses its entry if it had one and returns it to
`unmatched`). After deleting, it refreshes the statuses of the affected documents and
**reopens** documents that end up fully unpaid (invoice → `sent`/`issued` depending on
`sent_at`; expense → `pending`).

### 4.10. N:M links, `MatchedBy`, `TxStatus`

**`Reconciliation`** (`recon.py`) is the N:M table between transactions and documents:

- `bank_transaction_id`, `target_type` (`invoice`/`expense`/`transfer`/`writeoff`),
  `target_id` (invoice/expense id; for a transfer, the counterpart transaction),
  `writeoff_kind` + `writeoff_category_id`, `amount_applied`, `matched_by`, `rule_id`,
  `score`, `explanation`, `created_by`.
- A transaction can have several links (payment of a group, or partials), and a
  document can receive payments from several transactions (partials): hence the N:M.

**`WriteoffKind`**: `bank_fee`, `fx_difference`, `discount`, `rounding`.

**`MatchedBy`**: `rule`, `engine`, `ai`, `manual`, `migration`.

**`TxStatus`** (`banking.py`): `unmatched`, `suggested`, `matched_auto`, `matched_manual`,
`excluded`.

### 4.11. Reconciliation journal entries (`accounting/service.py`)

`_reconciliation_lines` generates the debit/credit pair according to the type, using the
bank account's `ledger_account_code` as the "bank leg":

| Type | Debit | Credit |
|---|---|---|
| `transfer` | *(nothing — `None`)* | |
| `invoice` (customer receipt) | bank | `CUSTOMERS_ACCOUNT` (customers) |
| `expense` (supplier payment) | `SUPPLIERS_ACCOUNT` (suppliers) | bank |
| `writeoff` `bank_fee` | `BANK_FEES_ACCOUNT` | bank |
| `writeoff` `fx_difference` (debit) | `FX_LOSS_ACCOUNT` | bank |
| `writeoff` `fx_difference` (credit) | bank | `FX_GAIN_ACCOUNT` |
| `writeoff` `discount`/`rounding` | `OTHER_SERVICES_ACCOUNT` | bank |

`post_reconciliation` posts against `bank_account.ledger_account_code`, dated
`tx.booking_date`, with `source = JournalSource.reconciliation`, `source_id = recon.id`. It
posts nothing if the lines are `None` or the applied amount is 0.

---

## 5. Reconciliation endpoints (`recon/router.py`)

### `POST /recon/run?account_id=…`

Runs the cascade over `unmatched`/`suggested` transactions (optionally of one account). It
is **two-pass**: the first processes all of them; the second reprocesses those that
remained `suggested`, because a later auto-match in the first pass may have settled
documents that earlier suggestions still pointed to. Returns
`{processed, auto, suggested, unmatched}` and audits the summary.

### `POST /recon/transactions/{tx_id}/match`

Manual match. `ManualMatchIn.target_type` ∈ `invoice | expense | transfer | writeoff | group`:

- **`invoice`/`expense`**: re-resolves the live candidate (if it is no longer open, 404
  with a Spanish message asking to re-run the engine), applies the match with optional
  `amount_applied` and **learns the alias**.
- **`transfer`**: with `target_id` → paired transfer (settles both legs via
  `apply_transfer`); without `target_id` → single-leg mark (counterpart not yet
  imported), `transfer` link without `target_id`.
- **`writeoff`**: requires `writeoff_kind`; creates the link and posts.
- **`group`** (API only): requires `targets` (≥2). Validates that each document is still
  open and of the right type, that each `amount_applied` is between 0 and the open amount,
  and that the sum matches the transaction amount within tolerance; then `apply_group_match`.
  Learns the alias only if the whole group shares a single contact.

Rejects (`InvalidStateError`) if the transaction is already matched ("unmatch first").

### `POST /recon/transactions/{tx_id}/unmatch`

See 4.9.

### `GET /recon/transactions/{tx_id}/candidates`

Manual match options: **all open documents on the correct side**, ranked the same way the
engine ranks its suggestions — **exact amount first, then counterparty by name, then date
proximity** — and **limited to `MAX_CANDIDATES = 50`** so that migrated backlogs remain
navigable. Each item includes `settled`.

### `GET /recon/transactions/{tx_id}/links`

Lists the `Reconciliation` links of a transaction (type, target, write-off, amount,
`matched_by`, score, explanation).

### `POST /recon/accept-historical?min_score=98`

Bulk-accepts the **unambiguous** historical suggestions left by a migration. A `suggested`
transaction qualifies when its **top suggestion**:

- points to a single `invoice`/`expense` document,
- its explanation starts with `"histórico: "`,
- `score >= min_score` (default 98), and
- `amount_open == |tx.amount|` **to the cent**.

It re-resolves against live documents (the suggestion may be stale) and applies the match
through the same path as a manual one, so **historical ones do not post a journal entry**.
It also learns the alias. Returns `{accepted, skipped}`.

### Rules CRUD

- `GET  /recon/rules`, `POST /recon/rules`, `PUT /recon/rules/{rule_id}` — CRUD of
  `ReconciliationRule` (ordered by `priority`). The UI lives in the **Reglas** (Rules) tab
  (`frontend/app/(app)/recon/rules-tab.tsx`).

---

## 6. `ReconciliationSettings` (all fields and defaults)

Defined in `backend/app/core/settings_service.py`. Editable per organization from the
panel; cached in-process and invalidated via Redis pub/sub.

| Field | Default | Meaning |
|---|---|---|
| `date_window_days` | `21` | Base date window. `_date_ok` uses **×4** (84 days) as a hard limit; the fuzzy date penalty uses the value as is. |
| `amount_tolerance_abs` | `2.0` | Absolute amount tolerance (€). |
| `amount_tolerance_pct` | `1.0` | Percentage amount tolerance. The **maximum** of both is used (`_amount_matches`). |
| `fuzzy_auto_threshold` | `92.0` | Minimum score (0–100) for auto-match at the fuzzy level. |
| `fuzzy_margin` | `8.0` | Minimum lead required over the 2nd candidate for a fuzzy auto-match. |
| `suggest_threshold` | `70.0` | Minimum score for a fuzzy candidate to enter as a suggestion. |
| `detect_transfers` | `True` | Pairs opposite transactions between own accounts. |
| `group_matching` | `True` | One payment covering several documents. |
| `match_settled` | `False` | Offers already-paid documents (migrated backlogs) as suggestions. |
| `auto_match_settled` | `True` | Allows auto-linking the unambiguous historical cases (**requires `match_settled`**). |

---

## 7. The reconciliation workspace UX (`/recon`)

`frontend/app/(app)/recon/page.tsx` — **two panels**:

- **Left: pending transactions.** The list endpoint filters by a single status, so the
  page requests `suggested` (up to 500, loaded in full: they are few and need attention)
  and `unmatched` (paginated 50 at a time; migrated backlogs bring hundreds) in parallel
  and merges them (suggested first). The header has an account selector and a
  **"Ejecutar motor"** (Run engine) button (which calls `/recon/run` and shows a *toast* with
  `auto / sugeridas / sin candidato`). Each row shows date, amount (green credit /
  red debit), counterparty and a badge with the number of suggestions.
- **Right: match panel** (`match-panel.tsx`) for the selection, mounted with
  `key={tx.id}` to reset its state per transaction. It contains, in order:
  1. **Engine suggestions** — with the badges "Transferencia interna" (Internal transfer),
     "Grupo" (Group) or "Histórico" (Historical); shows explanation + score and, for
     historical ones, "— no genera asiento"; groups list their documents. Accepting sends
     the right *payload* per `target_type` (group is expanded into `targets`; transfer
     settles both legs and removes both rows from the list).
  2. **Buscar documento** (Search document) — a list of candidates (`/candidates`)
     filterable by number or contact, with the "Histórico" badge where applicable, for
     manual matching.
  3. **Otras acciones** (Other actions) — quick write-off buttons ("Comisión" (Fee) → `bank_fee`,
     "Dif. cambio" (FX difference) → `fx_difference`).

After a successful match, the page **removes the settled transactions locally** (without
reloading) and **auto-selects the next** pending one, keeping the flow going. The
**Reglas** tab manages the `ReconciliationRule` items separately.
