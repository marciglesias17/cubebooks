# Payroll

CubeBooks payroll module, adapted to Andorra (**CASS** + **IRPF**). CASS is the Andorran
social security; IRPF is personal income tax. It covers employee records, monthly payroll
run generation (one payslip per active employee), payslip editing, posting the aggregate
journal entry on confirmation, marking as paid, payslip PDFs (uploaded or generated) and
automatic recurring generation via cron.

Reference files:

- `backend/app/db/models/payroll.py` — `Employee`, `PayrollRun`, `Payslip`, `PayrollRunStatus`.
- `backend/app/modules/payroll/router.py` — endpoints (employees, runs, payslips, PDF).
- `backend/app/modules/payroll/service.py` — payslip calculation and aggregate journal entry.
- `backend/app/modules/payroll/pdf.py` — payslip PDF rendering (WeasyPrint).
- `backend/app/modules/payroll/tasks.py` — recurring generation (worker cron).
- `backend/app/core/settings_service.py` — `PayrollSettings`.
- `backend/app/workers/main.py` — cron registration.
- Frontend: `frontend/app/(app)/payroll/*`.

The whole module requires a business-type organization: the router is mounted with
`dependencies=[Depends(require_business_org)]`. Write operations require the
`accountant` role.

---

## 1. Employees (`Employee`)

Each employee (`employees`) stores their contract data **and their own percentages**, so
that each contract can differ (company-wide defaults live in
settings). Fields (`backend/app/db/models/payroll.py`):

| Field | Type | Default | Notes |
|---|---|---|---|
| `name` | `String(150)` | — | Name. |
| `tax_id` | `String(30)` | `null` | NRT (Andorran tax ID) / passport. |
| `cass_number` | `String(30)` | `null` | CASS number. |
| `email` | `String(255)` | `null` | |
| `iban` | `String(42)` | `null` | Payment account. |
| `position` | `String(100)` | `null` | Job position. |
| `gross_monthly` | `Numeric(15,2)` | `0` | **Gross monthly salary**. |
| `irpf_pct` | `Numeric(6,3)` | `0` | **IRPF withholding %**. |
| `cass_employee_pct` | `Numeric(6,3)` | `6.5` | **Employee CASS %** (6.5%). |
| `cass_employer_pct` | `Numeric(6,3)` | `15.5` | **Employer CASS %** (15.5%). |
| `active` | `Boolean` | `True` | Employee currently employed. |
| `hired_at` / `terminated_at` | `date` | `null` | Hire/termination dates. |
| `notes` | `Text` | `null` | |

The default percentages (CASS 6.5% employee / 15.5% employer) reflect the Andorran
contribution rates; IRPF starts at 0 and is set per employee.

### Employee API (`payroll/router.py`)

- `GET  /payroll/employees?include_inactive=false` — list sorted by name. By default
  only active employees; `include_inactive=true` includes terminated ones.
- `POST /payroll/employees` — create (201). `EmployeeIn` validates `gross_monthly >= 0`,
  `irpf_pct` and both `cass_*_pct` in `[0, 100]`.
- `PUT  /payroll/employees/{employee_id}` — edit. Changes to `iban`/`gross_monthly`
  are recorded in the audit log with *before/after* (an IBAN change in payroll is a
  classic fraud signal, so it is kept auditable).

### Deactivating employees: the real endpoint vs. the old no-op *switch*

`EmployeeIn` **does not include the `active` field**. Since `update_employee` applies
`body.model_dump()` to the employee, the `PUT` **cannot touch `active`**: an old
"active" *switch* in the form would have been a silent no-op (the field is not
persisted that way). Deactivation is done through the **dedicated endpoint**:

- `POST /payroll/employees/{employee_id}/deactivate` — sets `active = False` and, if
  `terminated_at` was empty, stamps it with `date.today()`. The employee keeps their
  history but is **excluded from new runs** (which only take active employees).

The frontend (`employees/employee-editor.tsx`) deliberately omits `active` from the form
and uses this endpoint; the list (`employees/page.tsx`) loads with `include_inactive=true` to
keep showing terminated employees with a "Baja" (Terminated) badge.

---

## 2. Payslip calculation (`compute_amounts`)

`backend/app/modules/payroll/service.py`. `round2` rounds to 2 decimals *half-up* (same
convention as invoicing). From the gross amount and the percentages:

```python
gross         = round2(gross)
irpf_amount   = round2(gross * irpf_pct / 100)
cass_employee = round2(gross * cass_employee_pct / 100)
cass_employer = round2(gross * cass_employer_pct / 100)
net           = gross - irpf_amount - cass_employee
```

Accounting key: **net pay is gross minus the employee-side deductions**
(IRPF + employee CASS). **Employer CASS is a company cost and never touches
net pay**. `payslip_for(employee)` creates a draft `Payslip` by **snapshotting** the
numbers of the employee's contract at that moment.

`run_totals(payslips)` aggregates a run: `gross_total`, `irpf_total`, `cass_employee_total`,
`cass_employer_total`, `net_total` and `cass_total` (= employee + employer), all quantized
to cents.

---

## 3. `PayrollRun` and `Payslip`

**`PayrollRun`** (`payroll_runs`) is the payroll of one month:

- `year`, `month`, `status` (`PayrollRunStatus`), `notes`, `created_by`, `confirmed_at`.
- `UniqueConstraint(organization_id, year, month)` → **one run per month and organization**.
- `payslips`: relationship with `cascade="all, delete-orphan"`.

**`PayrollRunStatus`**: `draft` (payslips editable) → `confirmed` (journal entry posted,
payslips frozen) → `paid`.

**`Payslip`** (`payslips`): `payroll_run_id`, `employee_id`, `gross`, `irpf_amount`,
`cass_employee`, `cass_employer`, `net`, `document_id` (attached or generated PDF), `notes`.
`UniqueConstraint(payroll_run_id, employee_id)` → one payslip per employee and run.

### Generating the month's run

`POST /payroll/runs` (`RunCreateIn` with `year` 2000–2100 and `month` 1–12):

- Rejects (`ConflictError`) if a run already exists for that `(year, month)`.
- Takes **all active employees** (sorted by name) and creates the run with **one payslip
  per employee** via `service.payslip_for`. Initial status `draft`.
- Returns `RunDetailOut` (summary + list of payslips with employee name).

Other query endpoints:

- `GET /payroll/runs?year=…` — summaries (`RunSummaryOut`) sorted by year/month desc.
- `GET /payroll/runs/{run_id}` — detail with payslips sorted by employee name.

### Editing a payslip

`PUT /payroll/runs/{run_id}/payslips/{payslip_id}` (`PayslipEditIn`):

- Only while the run is in `draft` (otherwise `InvalidStateError`).
- Allows manual *override* of `gross`, `irpf_amount`, `cass_employee`, `cass_employer` and
  `notes`. **Net pay is always recalculated on the server** as
  `gross - irpf_amount - cass_employee`.
- If net pay would be negative (deductions > gross) → `InvalidStateError`.
- Audits *before/after* of `gross`/`net`.

---

## 4. Confirming: the aggregate journal entry (`post_run_entry`)

`POST /payroll/runs/{run_id}/confirm`: freezes the payslips and **posts a single aggregate
journal entry for the month**, **dated the last day of the month** (`calendar.monthrange`).
Requires the run to be in `draft` and to have payslips. On confirming, `status = confirmed` and
`confirmed_at = utcnow()`.

The journal entry recipe (`service.post_run_entry`, PGC-style codes):

| Debit | Account | Concept |
|---|---|---|
| `gross_total` | `64000000` | Sueldos y salarios (Wages and salaries) |
| `cass_employer_total` | `64200000` | Seguridad Social (CASS) a cargo de la empresa (Employer-paid social security) |

| Credit | Account | Concept |
|---|---|---|
| `irpf_total` | `47510000` | Retenciones IRPF acreedoras (IRPF withholdings payable) |
| `cass_total` (employee + employer) | `47600000` | CASS acreedora (CASS payable) |
| `net_total` | `46500000` | Remuneraciones pendientes de pago (Outstanding remuneration; net pay due) |

**Zero-amount legs are omitted** (e.g. no IRPF withheld). The journal entry **always
balances** because, per payslip, `net = gross - irpf - employee CASS`, so that
`Debit (gross + employer CASS) = Credit (irpf + cass_total + net)`. It is posted with
`source = JournalSource.manual`, `source_id = run.id`, description `"Nóminas MM/AAAA"`.

### Undoing and marking as paid

- `POST /payroll/runs/{run_id}/unconfirm` — only `confirmed` runs (not `paid`). Reverses the
  journal entry through the accounting service's **mirror reversal**
  (`reverse_entries_for_source(JournalSource.manual, run.id)` — posted journal entries
  are never mutated) and reopens the run as `draft` (`confirmed_at = None`).
- `POST /payroll/runs/{run_id}/mark-paid` — only `confirmed` runs; moves to `paid`. (It
  generates no additional journal entry; payment of the net pay is reflected when
  reconciling the bank transaction against account `46500000`.)

---

## 5. Payslip PDF

### Attach / serve / generate

- `POST /payroll/payslips/{payslip_id}/upload` — attaches an externally produced payslip
  PDF (e.g. from the accounting firm). The content is **content-addressed**: it is stored by
  SHA-256 (`store_bytes`) and the `Document` row is reused if the bytes already existed.
  Rejects an empty file.
- `GET /payroll/payslips/{payslip_id}/document` — serves the bytes of the attached document
  (with `Content-Disposition inline` if there is an original name).
- `GET /payroll/payslips/{payslip_id}/pdf` — **generates the PDF on the fly** with the
  internal template.

### Rendering (`payroll/pdf.py`)

Fixed Jinja2 template (`PAYSLIP_TEMPLATE_HTML` + CSS) → **WeasyPrint**. WeasyPrint is
imported lazily (it needs the pango/cairo system libraries); if they are missing, the API
returns a clear error (`InvalidStateError`, 422) instead of failing at startup — it works
inside the Docker image where those libraries are installed.

The PDF shows: a header with the logo (embedded as a base64 *data URI*, reused from the
invoicing renderer, so WeasyPrint needs no network), issuer data
(`CompanySettings`) and employee data (NRT, CASS, IBAN), the amounts table (gross, −IRPF,
−employee CASS, **net pay**) and an informational **employer cost** section
(employer CASS and total cost = gross + employer CASS). The period is labeled in Spanish
(`MONTHS_ES`, e.g. "Julio 2026").

---

## 6. Recurring payroll (cron)

`backend/app/modules/payroll/tasks.py` — `process_monthly_payroll`, triggered by the worker.

### Schedule (`backend/app/workers/main.py`)

Registered as an `arq` cron:

```python
cron(run_monthly_payroll, hour={6}, minute={10}, run_at_startup=True)
```

That is, **once a day at 06:10** (and when the worker starts).

### `PayrollSettings` (`settings_service.py`)

| Field | Default | Meaning |
|---|---|---|
| `auto_generate` | `False` | Create the month's draft run automatically. |
| `day_of_month` | `25` | From this day of the month on, the cron may generate it. |
| `auto_confirm` | `False` | Post the journal entry without human review. |

### Logic

`process_monthly_payroll` lists **all organizations** (the `Organization` table is not
under tenancy; the cron runs without a request, so nothing sets the tenant ContextVar) and
processes each one inside `tenant_context(org_id)`. Per organization
(`_process_organization`):

1. If `auto_generate` is disabled → "auto-generation disabled".
2. If today is before `day_of_month` → "waiting for day N".
3. If a run for `(year, month)` already exists → no-op (**idempotent per `(organization, year, month)`**,
   backed by the `UniqueConstraint`).
4. If there are no active employees → "no active employees".
5. Creates the run with one payslip per active employee, `created_by=None`,
   `notes="Generada automáticamente"` (Automatically generated).
6. If `auto_confirm` is on, it posts the journal entry (`post_run_entry`) and marks
   `confirmed` right away; otherwise it stays `draft` for review (default behavior).

It returns one message per organization, joined into a single return string.

---

## 7. UX (frontend)

`frontend/app/(app)/payroll/`:

- `page.tsx` — monthly runs dashboard (create the month, view totals, confirm / mark as paid).
- `[id]/` — detail of a run with its payslips (edit in draft, download/upload PDF).
- `employees/` — employee records: `page.tsx` (list with the "Baja" badge and a
  deactivate action), `employee-editor.tsx` (create/edit; the `active` field is deliberately
  omitted and deactivation goes through `/deactivate`), `new/`.
- `shared.tsx` — shared utilities for the section.
