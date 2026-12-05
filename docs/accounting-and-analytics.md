# Accounting and Analytics

Documentation for CubeBooks' double-entry bookkeeping core (adapted PGC chart of
accounts, Andorran IGI), treasury, and the Analytics section (Holded-style financial
and commercial reports). PGC is the Spanish/Andorran general chart of accounts; IGI is
the Andorran general indirect tax (the Andorran VAT).

Reference files:

- `backend/app/db/models/accounting.py` — `ChartAccount`, `JournalEntry`, `JournalLine`
- `backend/app/modules/accounting/service.py` — automatic journal entry recipes
- `backend/app/modules/accounting/router.py` — chart of accounts, journal, general ledger, trial balance
- `backend/app/modules/treasury/{service,router}.py` — treasury
- `backend/app/modules/reports/router.py` — dashboard and accountant reports/exports
- `backend/app/modules/reports/finance.py` — `/analytics/finance/{pnl,balance,trial-balance}`
- `backend/app/modules/reports/commercial.py` — `/analytics/commercial/{sales,purchases,bank-flows}`
- `backend/app/seeds.py` — `CHART_OF_ACCOUNTS` and the other seeds

---

## 1. Double-entry bookkeeping model

### `ChartAccount` — chart of accounts

PGC-style ledger account with **8-digit codes** (`code`, `String(10)`), `name`,
`kind` (`AccountKind`) and `is_active`. Unique per organization (`uq_chart_org_code`).

```python
class AccountKind(str, enum.Enum):
    asset = "asset"          # asset (debit-normal)
    liability = "liability"  # liability (credit-normal)
    equity = "equity"        # equity (credit-normal)
    income = "income"        # income (credit-normal)
    expense = "expense"      # expense (debit-normal)
```

### `JournalEntry` / `JournalLine`

`JournalEntry` (table `journal_entries`):

- `year`, `entry_number` — **sequential per fiscal year per organization**
  (`uq_journal_year_number` on `organization_id, year, entry_number`).
- `entry_date`, `description`, `source` (`JournalSource`), `source_id`
  (id of the invoice/expense/reconciliation), `reverses_entry_id` (for reversal entries).
- `lines` — relationship with `cascade="all, delete-orphan"`, ordered by `position`.

```python
class JournalSource(str, enum.Enum):
    invoice = "invoice"
    expense = "expense"
    reconciliation = "reconciliation"
    manual = "manual"
```

`JournalLine`: `account_code`, `debit`, `credit` (`Numeric(15,2)`),
`description`, `contact_id` (optional, for customer/supplier lines).

### Invariants (docstring of `service.py`)

- **Every journal entry balances**: `sum(debit) == sum(credit) > 0`, with at least 2 lines.
  `create_entry` guarantees it.
- Numbering is sequential per fiscal year (`next_entry_number` = `max + 1`).
- **Posted journal entries are never mutated**: corrections go through mirror
  reversal entries (`debit`/`credit` swapped) linked by `reverses_entry_id`.

### `create_entry(...)`

Validates and persists (flush, no commit — the caller owns the commit). It checks:
at least 2 lines, that it balances (`"Journal entry does not balance"`), amount > 0, and
that **every `account_code` exists** in the chart of accounts (`"Unknown account code(s)"`).
It flushes after creating so that a later `next_entry_number` in the same transaction
already sees the entry (correct numbering within a batch).

---

## 2. Reference PGC accounts and chart seed

Constants in `accounting/service.py`:

| Code | Constant | Name |
|--------|-----------|--------|
| `43000000` | `CUSTOMERS_ACCOUNT` | Clientes (Customers) |
| `40000000` | `SUPPLIERS_ACCOUNT` | Proveedores (Suppliers) |
| `47700000` | `OUTPUT_TAX_ACCOUNT` | IGI repercutido (Output IGI) |
| `47200000` | `INPUT_TAX_ACCOUNT` | IGI soportado (Input IGI) |
| `62600000` | `BANK_FEES_ACCOUNT` | Servicios bancarios (Bank services) |
| `66800000` | `FX_LOSS_ACCOUNT` | Diferencias negativas de cambio (Negative exchange differences) |
| `76800000` | `FX_GAIN_ACCOUNT` | Diferencias positivas de cambio (Positive exchange differences) |
| `70500000` | `SALES_SERVICES_ACCOUNT` | Prestación de servicios (Service revenue; default sales account) |
| `62900000` | `OTHER_SERVICES_ACCOUNT` | Otros servicios (Other services; default expense account) |

The full chart of accounts is seeded in `seeds.py` (`CHART_OF_ACCOUNTS`), idempotent by
code (existing installations receive new accounts on startup). It also includes the
payroll accounts (`64000000`, `64200000`, `46500000`, `47510000`, `47600000`),
cash/banks (`57000000`, `57200000`) and several class 62 expenses. Categories
(`BASE_CATEGORIES`) map to income/expense accounts via `account_code`.

---

## 3. Automatic posting recipes

All in `accounting/service.py`; zero amounts do not generate a journal entry.

### Invoice issuing — `post_invoice`

Regular invoice (`Factura {full_number}`, `source=invoice`):

```
D 43000000 Clientes           total   (contact_id)
  C 70x    Ventas/servicios   subtotal
  C 47700000 IGI repercutido  tax_total   (only if tax_total != 0)
```

The income account is `income_account` if passed (e.g. from the import with
`income_account_code`), or `SALES_SERVICES_ACCOUNT` (`70500000`) by default.

**Credit note** (`credit_note`) — **mirror** journal entry:

```
D 70x     Ventas/servicios   subtotal
D 47700000 IGI repercutido   tax_total
  C 43000000 Clientes        total   (contact_id)
```

### Expense approval — `post_expense`

(`Compra {internal_number|supplier_invoice_number} {legal_name}`, `source=expense`):

```
D <expense account>   subtotal
D 47200000 IGI soportado  tax_total   (only if tax_total != 0)
  C 40000000 Proveedores   total   (contact_id)
```

The expense account comes from `category.account_code` (if the expense's category
defines it) or `OTHER_SERVICES_ACCOUNT` (`62900000`) by default. It requires a supplier
contact (`"Supplier contact not found"`).

### Bank reconciliation — `post_reconciliation`

Generates the **bank leg** of the payment against the bank account's
`ledger_account_code` (`_reconciliation_lines`, `source=reconciliation`,
`Conciliación {account} {date}`):

- **Customer receipt** (`ReconTargetType.invoice`): `D bank / C 43000000 Clientes`.
- **Supplier payment** (`ReconTargetType.expense`): `D 40000000 Proveedores / C bank`.
- **Transfer between own accounts** (`transfer`): **generates no journal entry**
  (`None`) — no impact on the P&L.
- **Adjustments/write-offs**: bank fee (`bank_fee` → `62600000`), exchange
  difference (`fx_difference` → `66800000`/`76800000` depending on the sign of the
  transaction), discount/rounding (`OTHER_SERVICES_ACCOUNT`).

> **Settled/historical documents do not generate a payment entry.** When a
> transaction is reconciled against a document marked as *settled* (migrated backlog,
> already paid in the source system), `recon/engine.py::apply_match`
> **skips** `post_reconciliation` entirely: posting again would corrupt the books.
> The reconciliation link is labeled `"(sin asiento)"` (no journal entry). Note: this
> refers to the **receipt/payment leg**; the issuing journal entry was indeed created
> when the invoice/expense was imported (see `invoicing.py::import_invoice`).

### Payroll — aggregate journal entry

In `backend/app/modules/payroll/service.py::post_run_entry`. Confirming a payroll run
posts **a single aggregate journal entry** (dated the last day of the month,
`Nóminas MM/YYYY`, `source=manual`, `source_id=run.id`):

```
D 64000000 Sueldos y salarios         gross_total
D 64200000 CASS a cargo de la empresa cass_employer_total
  C 47510000 Retenciones IRPF acreedoras   irpf_total
  C 47600000 CASS acreedora               cass_total (employee + employer)
  C 46500000 Remuneraciones pendientes    net_total
```

Legs with a zero amount are omitted. The entry balances because
`net = gross - irpf - employee CASS` per payslip. Unconfirming reverses via
`reverse_run_entries` → `reverse_entries_for_source`.

### Reversal entries — `reverse_entries_for_source`

Creates mirror reversal entries (`debit`↔`credit`) for each live journal entry of a
document, with description `Extorno: {original description}` and
`reverses_entry_id` pointing to the original. It **skips** entries that are already
reversals and those already reversed, so reversing twice is a no-op.
Used by invoice voiding, payroll unconfirmation, etc.

---

## 4. Journal, general ledger and trial balance

In `accounting/router.py`. `Decimal` amounts end to end (serialized as
2-decimal strings via `_q2`).

- **Chart of accounts**: `GET/POST/PUT /accounting/accounts`
  (`_assert_code_free` prevents duplicate codes; creating/editing requires the admin role).
- **Journal** — `GET /accounting/journal`: filters `date_from`/`date_to`,
  `source`, `q` (on `description`), paginated. Returns `JournalPageOut` with
  each journal entry and its lines (with `account_name` resolved). Sorted by date
  and number descending.
- **Manual journal entry** — `POST /accounting/journal`: creates a `source=manual`
  journal entry from `ManualEntryIn` (accountant role).
- **General ledger** — `GET /accounting/ledger?account_code=...`: statement of one
  account with a **running balance** (`balance`). Movements before
  `date_from` are collapsed into `opening_balance`. The movement is **signed by the
  account's natural side**: `_signed()` uses `debit - credit` for
  asset/expense (`_DEBIT_POSITIVE`) and `credit - debit` for the rest.
- **Annual trial balance** — `GET /accounting/trial-balance?year=...`: `debit_total`/`credit_total`
  totals per account with movement in the fiscal year. A balanced journal gives
  `sum_debit == sum_credit`.

---

## 5. Treasury

In `treasury/{service,router}.py`. Monthly *bucketing* is done **in Python**
over `(booking_date, amount)` rows so it behaves the same on SQLite (dev/tests)
and MySQL (production), avoiding engine-specific date functions.

- **`GET /treasury/summary`**: balance per account (sum of non-deleted transactions,
  all statuses) and count of items pending reconciliation
  (`unmatched`/`suggested`). It **persists** the computed balance in
  `BankAccount.current_balance` (derived cache refresh, no audit).
  `total_balance_eur` sums only EUR accounts (no FX conversion).
- **`GET /treasury/cashflow`**: inflow/outflow/net per calendar month for
  the last `months` months (including the current one) plus the cumulative balance at
  month end (`build_cashflow`). With a fixed `year` it renders its 12 months, carrying
  over the balance from previous years.
- **`GET /treasury/payments`** (payments and receipts): all non-deleted bank transactions
  — one row per reconciliation link (`Reconciliation`) and one per
  transaction without a link, with `status` (`matched`/`suggested`/`unmatched`/`excluded`,
  also a filter), `direction`
  `in`/`out`, document label (`resolve_label` / `payment_label_map`
  resolves the invoice `full_number` or the expense's `internal_number`/supplier number),
  counterparty, `matched_by` and explanation.

---

## 6. Analytics — Finance (`/analytics/finance`)

In `reports/finance.py`. The three endpoints derive **only from journal lines**
(one aggregate query each, bucketing in Python). All `Decimal`s are serialized
as 2-decimal strings (`_fmt`).

### `GET /analytics/finance/pnl` — Profit and loss (P&L)

Holded style, with **PGC groups** and per-account detail per period.
`granularity` = `year` | `quarter` | `month` defines the columns
(`MONTH_LABELS` in Spanish: Ene…Dic; `QUARTER_LABELS`: T1…T4).

**Holded sign convention**: income positive, expense negative (each cell is
`credit - debit` of the P&L account).

Groups (`PNL_GROUPS`) mapped by code prefix (`_pnl_group_key`). The titles are the
literal strings the report returns (in Spanish), with the English meaning in parentheses:

| Group | Prefixes | Title |
|-------|----------|--------|
| `ingresos` | `70` | 1. Importe neto de la cifra de negocios (Net turnover) |
| `personal` | `64` | 6. Gastos de personal (Personnel expenses) |
| `servicios_exteriores` | `60`, `62` | 7. Otros gastos de explotación (Servicios exteriores) (Other operating expenses: external services) |
| `ingresos_financieros` | `76` | 14. Ingresos financieros (Financial income) |
| `gastos_financieros` | `66` | 15. Gastos financieros (Financial expenses) |
| `impuesto_beneficios` | `63` | 17. Impuesto sobre beneficios (Corporate income tax) |
| `otros` | the rest | Otros (Other) |

Only groups with movement in the year appear. Only accounts of kind
`income`/`expense` are included (`P_AND_L_KINDS`); balance sheet accounts are ignored.

**Result rows** (`result_rows`), computed by combining groups:

- `Resultado de explotación` (operating result) = `OPERATING_KEYS` (income + personnel + external
  services + other).
- `Resultado financiero` (financial result) = `FINANCIAL_KEYS`.
- `Resultado antes de impuestos` (result before tax) = operating + financial.
- `Resultado del ejercicio` (result for the year) = before tax + `impuesto_beneficios`.

### `GET /analytics/finance/balance` — Balance sheet

As of a date (`date`, today by default). Balances follow each account's natural side
(asset: `debit - credit`; liability/equity: `credit - debit`).

Key point: income and expense movements **are folded into equity** so that
`assets == liabilities + equity` **without needing closing entries**:

- P&L accounts of the **fiscal year of the date** → "Resultado del ejercicio"
  (`current_result`).
- P&L accounts of **previous years** → "Resultados de ejercicios anteriores"
  (`prior_results`, only if != 0).

Returns sections `activo` (assets), `pasivo` (liabilities), `patrimonio` (equity), each
with `rows` and `total` (rows with a zero balance are omitted).

### `GET /analytics/finance/trial-balance` — Trial balance (range)

Trial balance over a date range (`date_from`/`date_to`). Movements
before `date_from` are collapsed into an **opening balance** that is added to
the sums on the account's natural side, so that
`debit_sum == credit_sum` always holds. Each row gives `debit_sum`, `credit_sum`,
`debit_balance`, `credit_balance`. It includes accounts with movement in the range
or with a non-zero opening balance. (Different from the annual `/accounting/trial-balance`,
which does not handle opening balances.)

---

## 7. Analytics — Commercial (`/analytics/commercial`)

In `reports/commercial.py`. Monthly bucketing in Python.

- **`GET /analytics/commercial/sales`**: sales grouped by customer and by month
  over issued documents. Excludes `draft` and `voided`
  (`EXCLUDED_INVOICE_STATUSES`). **Credit notes subtract** (net income: `sign = -1`
  for `credit_note`), while the `invoices` counter only counts
  `kind=invoice`.
- **`GET /analytics/commercial/purchases`**: purchases grouped by supplier,
  category and month over expenses. Expenses with **only a merchant** (no supplier
  contact) are grouped by merchant name; uncategorized ones are bucketed under
  null `category_id`/`name`.
- **`GET /analytics/commercial/bank-flows`** (Bank inflows and outflows):
  money in/out/net per bank account per month. Excludes deleted transactions
  (soft-delete).

---

## 8. Accountant reports and dashboard (`/reports`)

In `reports/router.py` (simpler, accountant-oriented reports, largely
based on document amounts, not on the journal):

- **`GET /reports/dashboard`**: pending receipts (open invoices), pending payments
  (`pending` expenses), income/expense for the month, documents pending
  review, unreconciled transactions and account balances.
- **`GET /reports/spending`**: spending analytics over bank transactions
  (centerpiece of personal mode): `by_category`, `monthly` (last 12 months),
  `subscriptions` (same merchant + amount in ≥ 2 distinct months).
- **`GET /reports/tax-summary`**: output IGI (sales) vs input IGI
  (purchases) by period/quarter — the accountant's quarterly report.
- **`GET /reports/pnl`**: simple cash-basis P&L by expense category (different from the
  journal-based `/analytics/finance/pnl`).
- **`GET /reports/export/invoices.csv`** and **`/export/expenses.csv`**: issued
  invoice/expense ledgers as CSV for the accountant.

---

## 9. Notes on multi-tenancy and precision

- *Tenancy* is automatic via the tenant listener: all queries are
  filtered by organization and every insert stamps `organization_id`.
- All amounts are `Decimal` end to end; they are serialized as 2-decimal
  strings. `as_decimal()` coerces driver scalars (float on SQLite,
  Decimal on MySQL) to `Decimal`.
- Quotes (`kind=quote`) **never** post.
- Documents with a zero total amount do not generate a journal entry.
