# Migrating from Holded

CubeBooks imports a Holded export through its **public API** with the script
`backend/scripts/import_holded.py`. It preserves the original numbering, dates
and paid/collected status, and rebuilds the journal/general ledger because each
historical document posts its journal entry on its real date.

```bash
cd backend
export CUBEBOOKS_EMAIL=admin@example.com CUBEBOOKS_PASSWORD='...'
uv run python scripts/import_holded.py \
    --source /path/to/holded-export \
    --org "My Company" \
    --category-map holded_category_map.json \
    [--dry-run]
```

`--source` and `--org` are required. Environment variables: `CUBEBOOKS_URL`
(default `http://localhost:3000`) and the credentials of an admin user,
`CUBEBOOKS_EMAIL`/`CUBEBOOKS_PASSWORD` (or `ADMIN_EMAIL`/`ADMIN_PASSWORD`);
there are no defaults. The target organization is created if it does not exist
(`kind=business`); with `--dry-run` it must already exist so the run can be
simulated against its catalogs.

### Inside the container

The backend image includes `scripts/`, so you can run it without installing
anything on the host. Copy the export into the container and launch it with
`docker compose exec` (inside the container the API listens on port 8000):

```bash
docker compose cp /path/to/holded-export api:/tmp/holded
docker compose cp holded_category_map.json api:/tmp/holded_category_map.json
docker compose exec \
    -e CUBEBOOKS_URL=http://localhost:8000 \
    -e CUBEBOOKS_EMAIL=admin@example.com -e CUBEBOOKS_PASSWORD='...' \
    api python scripts/import_holded.py \
    --source /tmp/holded --org "My Company" \
    --category-map /tmp/holded_category_map.json --dry-run
```

Remove `--dry-run` once the summary looks as expected. If the container already
receives `ADMIN_EMAIL`/`ADMIN_PASSWORD`, you do not need to pass the
credentials.

### Options

| Option | Effect |
| --- | --- |
| `--category-map FILE` | JSON with the map of expense categories and income accounts (see below). |
| `--contacts-file`, `--invoices-file`, `--purchases-file`, `--payroll-file`, `--services-file` | Specify a particular file instead of searching for it by pattern. |
| `--invoice-prefix` | Prefix of Holded sales invoices (default `INV/`, format `INV/YYYY/NNNNN`). |
| `--purchase-prefix` | Prefix of the internal purchase number (default `PUR`). |
| `--paid-until-year` | Purchases from that year or earlier are imported as paid; later ones as pending (default: the year before the current one). |
| `--dry-run` | Simulates without writing. |

---

## Which exports it consumes

Files are detected by pattern inside `--source` (Excel's `~$*` lock files are
ignored) or specified with the `--*-file` options. All Holded `.xlsx` files
have **title rows at the top** and the **header** before the data; the reader
`sheet_rows(path, min_row)` skips ahead to the first data row:

| File | First data row | Contents |
| --- | --- | --- |
| `* - Contactos.xlsx` | row **5** | Customers and suppliers with rich data. |
| `*Ingresos*.xlsx` | row **6** | Sales invoices. |
| `*Compras*.xlsx` | row **6** | Purchase invoices / expenses. |
| `*Nóminas*.xlsx` | row **5** | Payslips per employee and month. |
| `*Servicios*.xlsx` | row **5** | Services catalog. |
| `Banco/statement_*.csv` | — | **Wise** statements in their native CSV format (optional). |
| `Banco/*.xls` | — | **MoraBanc** statement in binary Excel (optional). |

If a file or the `Banco/` folder is missing, that part is skipped.

The amount parser `money()` tolerates Holded's mixed cells (floats and strings
like `"1.234,56€"`); `norm()` normalizes names (case/accents/whitespace) for
dedup; `parse_date()` accepts `%Y-%m-%d`, `%d/%m/%Y` and timestamps.

---

## Mapping to CubeBooks entities

### Contacts → `contacts`

Loaded first (full data) via `POST /contacts`. The **sub-account** in the
export's column decides the type: if it starts with **`43`** → `customer`,
otherwise (sub-accounts **`40x`**) → `supplier`. Legal name, tax ID, email,
phone, mobile, address, city, postal code, province and country (default
**`AD`**, Andorra) are mapped, with `payment_terms_days=30`. Invoices and
purchases that reference a name not in the list **create the contact on the
fly** (with a warning).

### Income → invoices (`POST /invoices/import`)

Keeps the original number, e.g. **`INV/YYYY/NNNNN`** (`full_number`; the prefix
is adjusted with `--invoice-prefix`). Maps: `issue_date`, `due_date`,
`description`, `subtotal`/`tax_total`/`total`, `paid_amount` (the «Cobrado»
column) and the **income account** derived from the export's «Cuenta» label (by
default `Ventas de mercaderías → 70000000`, `Prestaciones de servicios →
70500000`, fallback `70500000`; configurable with `income_accounts` and
`income_fallback` in the category map). The customer is resolved by name,
stripping the trade name in parentheses that Holded appends. The maximum
`NNNNN` per year is recorded so the series can continue afterwards.

### Purchases → expenses (`POST /expenses/import`)

Keeps the internal **`PUR…`** number when present. Purchases without an
internal number in Holded (usually the oldest ones) get a placeholder
**`H<year>-<seq>`** (e.g. `H2024-0007`) that **stays outside the PUR sequence**
so it does not consume its counter. The **category** is mapped from Holded's
«Cuenta» label using the category map (each label → CubeBooks category name +
PGC account; PGC is the Spanish/Andorran general chart of accounts), with a fallback category for anything not listed. The `status` is
**`paid`** up to `--paid-until-year` and **`pending`** after it. A purchase with
a **blank supplier** (the export may contain some with a real amount) is
assigned to the placeholder **«Proveedor sin identificar (Holded)»** with a
warning, so that the annual totals add up.

#### Category map

«Cuenta» labels vary from one company to another, so the map lives outside the
code. Without `--category-map` a generic one is used; for your own, copy
`backend/scripts/holded_category_map.example.json`, adjust the labels to your
Holded and pass it with `--category-map`:

```json
{
  "expense_categories": {
    "Servicios en Cloud": {"name": "Servicios en Cloud", "account_code": "62900000"}
  },
  "expense_fallback": {"name": "Otros gastos", "account_code": "62900000"},
  "income_accounts": {"Prestaciones de servicios": "70500000"},
  "income_fallback": "70500000"
}
```

All keys are optional; a key that is present replaces the entire default
value. Categories that do not exist are created in the organization.

### Payslips → `payroll`

Groups rows by `(year, month)`. It creates each employee (`gross_monthly` from
the gross amount, IRPF (personal income tax) and CASS (Andorran social security) at 0%), creates the month's *run*
(`POST /payroll/runs`; a **409** means it was already imported), updates each
payslip with the gross amount and **IRPF** (`abs()` of the withholding),
**confirms** the run and, if all the month's payslips are marked «Pagado», marks
it as paid.

### Services → `services`

The **tax rate is derived** from `IGI / Subtotal × 100` (IGI is the Andorran general indirect tax, the Andorran VAT) and matched to the
organization tax whose `rate` is equal (tolerance 0.01). If there is no
equivalent tax, the service is created **without tax** (with a warning). Maps
name, description, code and `unit_price`. Dedup by normalized name.

### Banks → `banking` + reconciliation

- **Wise**: each `statement_*.csv` is imported with the built-in *Wise*
  profile. The currency comes from the file name (`_USD_` → USD, otherwise
  EUR), creating the accounts **«Wise USD»** and **«Wise EUR»**.
- **MoraBanc**: the `.xls` is converted to CSV with `xlrd` (`morabanc_to_csv`,
  extracting the IBAN from the first column). If it does not exist, an
  **import profile «MoraBanc (export Excel→CSV)»** is created with its
  `column_mapping` (`Fecha operación`, `Fecha valor`, `Concepto`, `Detalle`,
  `Importe`, `Divisa`), `date_format=%d/%m/%Y`, decimal separator `.`.

Each import goes to `POST /banking/accounts/{id}/import?profile_id=…`; a
**409** = file already imported (skipped). At the end, `POST /recon/run` is
triggered.

### Series continuity (`adjust_series`)

After importing, future numbering **continues Holded's sequence with no gaps**:
the default invoice series ends up as `INV/%YYYY%/%NNNNN%` with
`next_number = max(NNNNN of the current year) + 1` (`year_reset=True`), and the
purchase series as `<purchase prefix>%NNNNN%` with
`next_number = max(PUR) + 1` (`year_reset=False`).

---

## Idempotency and verification

- **Dedup by number:** the API rejects repeated invoices/expenses with `422
  "already imported"`; the script counts those as «skipped».
- **Contacts:** dedup by normalized name.
- **Banks:** **two-level** dedup — file (409) and row.
- **`--dry-run`:** simulates everything without writing (requires the
  organization to already exist) and reports what it would create.
- **Per-year verification (`verify`):** when done, it compares, year by year,
  the `sum_total` returned by the API (`/invoices` and `/expenses` filtered by
  range) against the sum from the export (tolerance €0.05), marking **`OK`** or
  **`MISMATCH`**. Mismatches are collected in the final warnings.

---

## Caveats

- Purchases with a **blank supplier** go to the placeholder «Proveedor sin
  identificar (Holded)».
- **PDFs are not migrated** (Holded's original documents/attachments are not
  imported; only the structured data).
- Contacts referenced in documents but missing from the contacts export are
  **created on the fly** and reflected in the warnings.
