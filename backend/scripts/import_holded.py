"""Holded → CubeBooks migration through the public API.

Reads a Holded export folder (Compras/Ingresos/Contactos/Nóminas/Servicios
.xlsx plus an optional Banco/ folder with Wise CSV statements and a bank .xls)
and imports everything into one organization, preserving original numbering,
dates and paid state. Historical documents post their journal entries on their
original dates, so the journal and general ledger are rebuilt from source documents.

Usage (stack running, from the backend directory):
    CUBEBOOKS_EMAIL=admin@example.com CUBEBOOKS_PASSWORD=... \\
    uv run python scripts/import_holded.py \\
        --source /path/to/holded-export \\
        --org "Mi Empresa" [--category-map holded_category_map.json] [--dry-run]

The export files are found by name pattern inside --source ("* - Contactos.xlsx",
"*Ingresos*.xlsx", ...); any of them can be given explicitly instead with
--contacts-file, --invoices-file, --purchases-file, --payroll-file and
--services-file. Credentials come from CUBEBOOKS_EMAIL / CUBEBOOKS_PASSWORD
(or ADMIN_EMAIL / ADMIN_PASSWORD), and CUBEBOOKS_URL points at the app
(default http://localhost:3000; inside the api container use
http://localhost:8000).

Idempotent: documents dedup on their original numbers (API rejects repeats),
contacts dedup by name, bank imports dedup at file and row level.
"""

import argparse
import csv
import io
import json
import os
import re
import sys
import unicodedata
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import openpyxl
import xlrd

BASE = os.environ.get("CUBEBOOKS_URL", "http://localhost:3000")

client = httpx.Client(base_url=f"{BASE}/api", timeout=120)
warnings: list[str] = []
DRY = False

# Holded account label → (CubeBooks category name, PGC account code). Meant to
# be replaced per company with --category-map (see holded_category_map.example.json).
DEFAULT_EXPENSE_CATEGORY_MAP = {
    "Servicios de profesionales independientes": ("Servicios profesionales", "62300000"),
    "Consultoría y Gestoria": ("Consultoría y Gestoría", "62300000"),
    "Servicio de Telecomunicaciones": ("Telecomunicaciones", "62900000"),
    "Servicios en Cloud": ("Servicios en Cloud", "62900000"),
    "Licencias Software": ("Licencias de software", "62900000"),
    "Alquiler": ("Alquileres", "62100000"),
    "Seguros": ("Seguros", "62500000"),
    "Publicidad": ("Publicidad", "62700000"),
    "Suministros": ("Suministros", "62800000"),
    "Otros servicios": ("Otros servicios", "62900000"),
}
DEFAULT_FALLBACK_EXPENSE_CATEGORY = ("Otros gastos", "62900000")
DEFAULT_INCOME_ACCOUNT_MAP = {
    "Ventas de mercaderías": "70000000",
    "Prestaciones de servicios": "70500000",
}
DEFAULT_FALLBACK_INCOME_ACCOUNT = "70500000"

EXPENSE_CATEGORY_MAP = dict(DEFAULT_EXPENSE_CATEGORY_MAP)
FALLBACK_EXPENSE_CATEGORY = DEFAULT_FALLBACK_EXPENSE_CATEGORY
INCOME_ACCOUNT_MAP = dict(DEFAULT_INCOME_ACCOUNT_MAP)
FALLBACK_INCOME_ACCOUNT = DEFAULT_FALLBACK_INCOME_ACCOUNT

# Numbering prefixes of the source documents (overridable from the CLI).
INVOICE_PREFIX = "INV/"
PURCHASE_PREFIX = "PUR"
# Purchases dated up to this year are imported as paid, later ones as pending.
PAID_UNTIL_YEAR = date.today().year - 1

# Export file name patterns inside --source.
FILE_PATTERNS = {
    "contacts": "*Contactos*.xlsx",
    "invoices": "*Ingresos*.xlsx",
    "purchases": "*Compras*.xlsx",
    "payroll": "*Nóminas*.xlsx",
    "services": "*Servicios*.xlsx",
}
FILES: dict[str, list[Path]] = {}


def load_category_map(path: Path) -> None:
    """Replace the built-in category/income maps with the ones in a JSON file.

    Shape (every key optional, see holded_category_map.example.json):
      {"expense_categories": {"<Holded label>": {"name": "...", "account_code": "..."}},
       "expense_fallback": {"name": "...", "account_code": "..."},
       "income_accounts": {"<Holded label>": "70500000"},
       "income_fallback": "70500000"}
    """
    global EXPENSE_CATEGORY_MAP, FALLBACK_EXPENSE_CATEGORY
    global INCOME_ACCOUNT_MAP, FALLBACK_INCOME_ACCOUNT
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        die(f"cannot read the category map {path}: {exc}")

    def pair(entry, where: str) -> tuple[str, str]:
        if not isinstance(entry, dict) or not entry.get("name") or not entry.get("account_code"):
            die(f"{path}: {where} needs «name» and «account_code»")
        return str(entry["name"]), str(entry["account_code"])

    if "expense_categories" in data:
        EXPENSE_CATEGORY_MAP = {
            str(label): pair(entry, f"expense_categories[{label!r}]")
            for label, entry in data["expense_categories"].items()
        }
    if "expense_fallback" in data:
        FALLBACK_EXPENSE_CATEGORY = pair(data["expense_fallback"], "expense_fallback")
    if "income_accounts" in data:
        INCOME_ACCOUNT_MAP = {str(k): str(v) for k, v in data["income_accounts"].items()}
    if "income_fallback" in data:
        FALLBACK_INCOME_ACCOUNT = str(data["income_fallback"])


def discover_files(source: Path, overrides: dict[str, str | None]) -> dict[str, list[Path]]:
    """Locate the export files: explicit argument first, else name pattern."""
    found: dict[str, list[Path]] = {}
    for kind, pattern in FILE_PATTERNS.items():
        explicit = overrides.get(kind)
        if explicit:
            path = Path(explicit)
            if not path.is_absolute() and not path.exists():
                path = source / explicit
            if not path.is_file():
                die(f"the file given for {kind} does not exist: {explicit}")
            found[kind] = [path]
        else:
            # "~$" prefixes are Excel lock files
            found[kind] = sorted(p for p in source.glob(pattern) if not p.name.startswith("~$"))
    return found


def die(msg: str) -> None:
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def check(response: httpx.Response, context: str):
    if response.status_code >= 400:
        die(f"{context}: HTTP {response.status_code} — {response.text[:300]}")
    return response.json() if response.content else {}


def norm(text: str) -> str:
    """Name normalization for dedup (case/accents/spacing insensitive)."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", text).strip().lower()


def money(value) -> Decimal:
    """Holded cells mix floats and strings like '1.234,56€'."""
    if value is None or value == "":
        return Decimal("0")
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    text = str(value).replace("€", "").replace(" ", "").strip()
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    return Decimal(text or "0")


def parse_date(value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text[:19], fmt).date()
        except ValueError:
            continue
    return None


def sheet_rows(path: Path, min_row: int):
    wb = openpyxl.load_workbook(path, read_only=True)
    try:
        yield from wb.active.iter_rows(min_row=min_row, values_only=True)
    finally:
        wb.close()


def login() -> None:
    email = os.environ.get("CUBEBOOKS_EMAIL") or os.environ.get("ADMIN_EMAIL")
    password = os.environ.get("CUBEBOOKS_PASSWORD") or os.environ.get("ADMIN_PASSWORD")
    if not email or not password:
        die("set CUBEBOOKS_EMAIL and CUBEBOOKS_PASSWORD (or ADMIN_EMAIL and ADMIN_PASSWORD)")
    response = client.post("/auth/login", json={"email": email, "password": password})
    check(response, "login")
    token = response.cookies.get("access_token")
    if not token:
        die("login returned no access_token cookie")
    client.cookies = httpx.Cookies({"access_token": token})
    print(f"· session: {email}")


def ensure_org(name: str) -> None:
    orgs = check(client.get("/orgs"), "orgs")
    target = next((o for o in orgs if o["name"] == name), None)
    if target is None:
        if DRY:
            print(f"· [dry] would create organization «{name}»")
            die("dry-run needs the organization to exist so it can simulate against its catalogs")
        target = check(client.post("/orgs", json={"name": name, "kind": "business"}),
                       "create org")
        print(f"· organization «{name}» created")
    else:
        check(client.post(f"/orgs/{target['id']}/switch"), "switch org")
        print(f"· active organization: «{name}»")


# ------------------------------------------------------------- categories ----

def ensure_categories() -> dict:
    existing = {c["name"]: c for c in check(client.get("/catalog/categories"), "categories")}
    resolved: dict[str, str] = {}
    for holded_label, (name, account) in list(EXPENSE_CATEGORY_MAP.items()) + [
        ("(fallback)", FALLBACK_EXPENSE_CATEGORY)
    ]:
        if name not in existing:
            if DRY:
                print(f"· [dry] would create category «{name}» ({account})")
                resolved[holded_label] = "(dry)"
                continue
            existing[name] = check(client.post("/catalog/categories", json={
                "name": name, "kind": "expense", "account_code": account,
            }), f"create category {name}")
        resolved[holded_label] = existing[name]["id"]
    return resolved


# ---------------------------------------------------------------- contacts ----

def import_contacts(source: Path) -> dict:
    """Contacts file first (rich data), then invoices/purchases auto-create
    any referenced name that is missing. Returns norm(name) → contact row."""
    existing = check(client.get("/contacts"), "contacts")
    by_name = {norm(c["legal_name"]): c for c in existing}

    created = 0
    contact_rows = (
        row for path in FILES["contacts"] for row in sheet_rows(path, min_row=5)
    )
    if not FILES["contacts"]:
        print("· contacts: no contacts export, they will be created from the documents")
    for row in contact_rows:
        name = (row[1] or "").strip() if row[1] else ""
        if not name or norm(name) in by_name:
            continue
        account = str(row[15] or "")
        kind = "customer" if account.startswith("43") else "supplier"
        payload = {
            "kind": kind, "legal_name": name,
            "tax_id": (str(row[2]).strip() or None) if row[2] else None,
            "email": (str(row[3]).strip() or None) if row[3] else None,
            "phone": (str(row[4]).strip() or None) if row[4] else None,
            "mobile": (str(row[5]).strip() or None) if row[5] else None,
            "address": (str(row[6]).strip() or None) if row[6] else None,
            "city": (str(row[7]).strip() or None) if row[7] else None,
            "postal_code": (str(row[8]).strip() or None) if row[8] else None,
            "province": (str(row[9]).strip() or None) if row[9] else None,
            "country": (str(row[11]).strip() or "AD") if row[11] else "AD",
            "payment_terms_days": 30,
        }
        if DRY:
            created += 1
            by_name[norm(name)] = {"id": "(dry)", "legal_name": name}
            continue
        by_name[norm(name)] = check(client.post("/contacts", json=payload), f"contact {name}")
        created += 1
    print(f"· contacts: {created} created, {len(by_name)} total")
    return by_name


def resolve_contact(by_name: dict, name: str, kind: str):
    key = norm(name)
    if key not in by_name:
        if DRY:
            by_name[key] = {"id": "(dry)", "legal_name": name}
            warnings.append(f"contact not listed in the contacts export, will be created: {name} ({kind})")
        else:
            by_name[key] = check(client.post("/contacts", json={
                "kind": kind, "legal_name": name, "payment_terms_days": 30,
            }), f"auto contact {name}")
            warnings.append(f"contact created from documents (not in the contacts export): {name}")
    return by_name[key]


# ---------------------------------------------------------------- invoices ----

def import_invoices(source: Path, contacts: dict) -> tuple[int, dict]:
    imported, skipped = 0, 0
    max_by_year: Counter = Counter()
    sums: Counter = Counter()
    for path in FILES["invoices"]:
        for row in sheet_rows(path, min_row=6):
            number = str(row[1]).strip() if row[1] else ""
            issue = parse_date(row[0])
            if not number or number == "None" or issue is None or not row[4]:
                skipped += 1
                continue
            client_name = str(row[4]).strip()
            # Holded appends the commercial name in parentheses: keep the legal part
            client_name = re.sub(r"\s*\([^)]*\)\s*$", "", client_name)
            contact = resolve_contact(contacts, client_name, "customer")
            subtotal, tax = money(row[10]), money(row[11])
            total, cobrado = money(row[14]), money(row[15])
            account_label = str(row[7]).strip() if row[7] else ""
            body = {
                "full_number": number,
                "contact_id": contact["id"],
                "issue_date": issue.isoformat(),
                "due_date": (parse_date(row[3]) or issue).isoformat(),
                "description": (str(row[5]).strip() if row[5] else "") or number,
                "subtotal": str(subtotal), "tax_total": str(tax), "total": str(total),
                "paid_amount": str(cobrado),
                "income_account_code": INCOME_ACCOUNT_MAP.get(
                    account_label, FALLBACK_INCOME_ACCOUNT
                ),
            }
            match = re.match(rf"{re.escape(INVOICE_PREFIX)}(\d{{4}})/(\d+)", number)
            if match:
                max_by_year[int(match.group(1))] = max(
                    max_by_year[int(match.group(1))], int(match.group(2))
                )
            sums[issue.year] += total
            if DRY:
                imported += 1
                continue
            response = client.post("/invoices/import", json=body)
            if response.status_code == 422 and "already imported" in response.text:
                skipped += 1
                continue
            check(response, f"invoice {number}")
            imported += 1
    print(f"· income: {imported} invoices imported, {skipped} skipped")
    print(f"  totals/year: {{{', '.join(f'{y}: {v:.2f}' for y, v in sorted(sums.items()))}}}")
    return imported, {"max_by_year": max_by_year, "sums": sums}


# --------------------------------------------------------------- purchases ----

def import_purchases(source: Path, contacts: dict, categories: dict) -> dict:
    imported, skipped = 0, 0
    max_pur = 0
    sums: Counter = Counter()
    # Purchases without a Holded internal number (older ones) get an
    # H<year>-<seq> placeholder that stays out of the purchase sequence.
    fallback_seq: Counter = Counter()
    for path in FILES["purchases"]:
        for row in sheet_rows(path, min_row=6):
            issue = parse_date(row[0])
            supplier_name = str(row[5]).strip() if row[5] else ""
            if issue is None:
                skipped += 1
                continue
            if not supplier_name:
                # Real amounts with a blank supplier exist in the export;
                # keep them under a placeholder so yearly totals stay exact.
                supplier_name = "Proveedor sin identificar (Holded)"
                warnings.append(
                    f"purchase {row[1]} of {issue} has no supplier in the export → assigned to a placeholder"
                )
            internal = str(row[2]).strip() if row[2] else ""
            if not internal:
                fallback_seq[issue.year] += 1
                internal = f"H{issue.year}-{fallback_seq[issue.year]:04d}"
            match = re.match(rf"{re.escape(PURCHASE_PREFIX)}(\d+)$", internal)
            if match:
                max_pur = max(max_pur, int(match.group(1)))
            contact = resolve_contact(contacts, supplier_name, "supplier")
            account_label = str(row[8]).strip() if row[8] else ""
            category_id = categories.get(account_label, categories["(fallback)"])
            subtotal, tax, total = money(row[11]), money(row[12]), money(row[15])
            status = "paid" if issue.year <= PAID_UNTIL_YEAR else "pending"
            body = {
                "internal_number": internal,
                "contact_id": contact["id"],
                "supplier_invoice_number": (str(row[1]).strip() if row[1] else None),
                "issue_date": issue.isoformat(),
                "due_date": (parse_date(row[4]) or issue).isoformat(),
                "subtotal": str(subtotal), "tax_total": str(tax), "total": str(total),
                "category_id": category_id, "status": status,
                "notes": (str(row[6]).strip() if row[6] else None),
            }
            sums[issue.year] += total
            if DRY:
                imported += 1
                continue
            response = client.post("/expenses/import", json=body)
            if response.status_code == 422 and "already imported" in response.text:
                skipped += 1
                continue
            check(response, f"expense {internal}")
            imported += 1
    print(f"· purchases: {imported} imported, {skipped} skipped")
    if fallback_seq:
        detail = ", ".join(f"{y}: {n}" for y, n in sorted(fallback_seq.items()))
        warnings.append(
            f"purchases without an internal number in Holded, numbered H<year>-<seq> ({detail})"
        )
    print(f"  totals/year: {{{', '.join(f'{y}: {v:.2f}' for y, v in sorted(sums.items()))}}}")
    return {"max_pur": max_pur, "sums": sums}


# ----------------------------------------------------------------- payroll ----

def import_payroll(source: Path) -> None:
    rows = []
    for path in FILES["payroll"]:
        for row in sheet_rows(path, min_row=5):
            when = parse_date(row[0])
            employee = str(row[1]).strip() if row[1] else ""
            if when is None or not employee or "Informe" in employee:
                continue
            rows.append({
                "date": when, "employee": employee,
                "gross": money(row[3]), "irpf": abs(money(row[6])),
                "net": money(row[8]), "paid": str(row[9]).strip() == "Pagado",
            })
    if not rows:
        print("· payroll: nothing to import")
        return
    employees = {}
    for entry in rows:
        employees.setdefault(entry["employee"], entry["gross"])
    if DRY:
        months = sorted({(r["date"].year, r["date"].month) for r in rows})
        print(f"· [dry] payroll: {len(employees)} employee(s), {len(rows)} payslips "
              f"({months[0][0]}-{months[0][1]:02d} → {months[-1][0]}-{months[-1][1]:02d})")
        return

    employees_resp = check(client.get("/payroll/employees?include_inactive=true"), "employees")
    existing = {e["name"]: e for e in employees_resp}
    for name, gross in employees.items():
        if name not in existing:
            existing[name] = check(client.post("/payroll/employees", json={
                "name": name, "gross_monthly": str(gross),
                "irpf_pct": "0", "cass_employee_pct": "0", "cass_employer_pct": "0",
            }), f"employee {name}")

    by_month: dict[tuple, list] = {}
    for entry in rows:
        by_month.setdefault((entry["date"].year, entry["date"].month), []).append(entry)

    created = 0
    for (year, month), entries in sorted(by_month.items()):
        response = client.post("/payroll/runs", json={"year": year, "month": month})
        if response.status_code == 409:
            continue  # already imported on a previous run
        run = check(response, f"run {month:02d}/{year}")
        for payslip in run["payslips"]:
            entry = next((e for e in entries
                          if norm(e["employee"]) == norm(payslip["employee_name"])), None)
            if entry is None:
                continue
            check(client.put(f"/payroll/runs/{run['id']}/payslips/{payslip['id']}", json={
                "gross": str(entry["gross"]), "irpf_amount": str(entry["irpf"]),
                "cass_employee": "0", "cass_employer": "0",
                "notes": "Importada de Holded",
            }), f"payslip {month:02d}/{year}")
        check(client.post(f"/payroll/runs/{run['id']}/confirm"), f"confirm {month:02d}/{year}")
        if all(e["paid"] for e in entries):
            check(client.post(f"/payroll/runs/{run['id']}/mark-paid"), f"paid {month:02d}/{year}")
        created += 1
    print(f"· payroll: {created} months imported and posted")


# ---------------------------------------------------------------- services ----

def import_services(source: Path) -> None:
    """Holded services export: Nombre, Descripción, Tags, Código, Cuenta,
    Subtotal (unit price), Coste, IGI (tax amount), Retención, Empleados, Total.
    The tax RATE is derived from IGI/Subtotal and mapped to the org's taxes."""
    files = FILES["services"]
    if not files:
        print("· services: no export, skipped")
        return
    taxes = check(client.get("/catalog/taxes"), "taxes")
    existing = {norm(row["name"]) for row in check(client.get("/services"), "services")}

    def tax_for(rate: Decimal):
        for tax in taxes:
            if abs(Decimal(str(tax["rate"])) - rate) < Decimal("0.01"):
                return tax["id"]
        return None

    created = skipped = 0
    for row in sheet_rows(files[0], min_row=5):
        name = (str(row[0]).strip() if row[0] else "")
        if not name or name.startswith("Informe"):
            continue
        if norm(name) in existing:
            skipped += 1
            continue
        price = money(row[5])
        tax_amount = money(row[7])
        rate = (tax_amount / price * 100).quantize(Decimal("0.1")) if price else Decimal("0")
        payload = {
            "name": name,
            "description": (str(row[1]).strip() if row[1] else None),
            "code": (str(row[3]).strip() if row[3] else None) or None,
            "unit_price": str(price),
            "tax_id": tax_for(rate),
        }
        if rate and payload["tax_id"] is None:
            warnings.append(f"service {name}: rate {rate}% has no matching tax, created without tax")
        if DRY:
            created += 1
            continue
        check(client.post("/services", json=payload), f"service {name}")
        created += 1
    print(f"· services: {created} created, {skipped} already existing")


# ------------------------------------------------------------------- banks ----

def morabanc_to_csv(path: Path) -> tuple[bytes, str]:
    wb = xlrd.open_workbook(path)
    ws = wb.sheet_by_index(0)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Fecha operación", "Fecha valor", "Concepto", "Detalle", "Importe", "Divisa"])
    iban = ""
    for i in range(1, ws.nrows):
        iban = str(ws.cell_value(i, 0)).strip() or iban
        writer.writerow([ws.cell_value(i, j) for j in range(1, 7)])
    return out.getvalue().encode(), iban


def import_banks(source: Path) -> None:
    profiles = check(client.get("/banking/profiles"), "profiles")
    wise_profile = next(p["id"] for p in profiles if "Wise" in p["name"])
    mora_profile = next((p["id"] for p in profiles if "MoraBanc" in p["name"]), None)
    if mora_profile is None and not DRY:
        created = check(client.post("/banking/profiles", json={
            "name": "MoraBanc (export Excel→CSV)",
            "bank_label": "MoraBanc",
            "column_mapping": {
                "booking_date": "Fecha operación",
                "value_date": "Fecha valor",
                "description": "Concepto",
                "counterparty_name": "Detalle",
                "amount": "Importe",
                "currency": "Divisa",
            },
            "date_format": "%d/%m/%Y",
            "decimal_separator": ".",
            "delimiter": ",",
            "encoding": "utf-8",
            "skip_rows": 0,
        }), "create MoraBanc profile")
        mora_profile = created["id"]

    accounts = {a["name"]: a for a in check(client.get("/banking/accounts"), "accounts")}

    def ensure_account(name: str, currency: str, iban: str | None, profile: str):
        if name in accounts:
            return accounts[name]
        if DRY:
            return {"id": "(dry)", "name": name}
        accounts[name] = check(client.post("/banking/accounts", json={
            "name": name, "currency": currency, "iban": iban,
            "default_import_profile_id": profile,
        }), f"account {name}")
        return accounts[name]

    jobs = []
    for statement in sorted((source / "Banco").glob("statement_*.csv")):
        currency = "USD" if "_USD_" in statement.name else "EUR"
        account = ensure_account(f"Wise {currency}", currency, None, wise_profile)
        jobs.append((account, wise_profile, statement.name, statement.read_bytes()))

    mora_files = list((source / "Banco").glob("*.xls"))
    if mora_files:
        data, iban = morabanc_to_csv(mora_files[0])
        account = ensure_account("MoraBanc", "EUR", iban, mora_profile)
        jobs.append((account, mora_profile, "morabanc.csv", data))

    for account, profile, filename, data in jobs:
        if DRY:
            rows = data.decode(errors="replace").count("\n") - 1
            print(f"· [dry] would import {rows} transactions into {account['name']}")
            continue
        response = client.post(
            f"/banking/accounts/{account['id']}/import?profile_id={profile}",
            files={"file": (filename, data, "text/csv")},
        )
        if response.status_code == 409:
            print(f"· {account['name']}: file already imported before, skipped")
            continue
        result = check(response, f"import {filename}")
        print(f"· {account['name']}: {result['rows_imported']}/{result['rows_total']} "
              f"transactions ({result['rows_duplicated']} duplicates)")

    if not DRY:
        recon = check(client.post("/recon/run"), "recon")
        print(f"· reconciliation: {recon}")


# ------------------------------------------------------------------ series ----

def adjust_series(invoice_meta: dict, purchase_meta: dict) -> None:
    """Future numbering continues Holded's sequences seamlessly."""
    if DRY:
        return
    series = check(client.get("/catalog/series"), "series")
    current_year = date.today().year
    invoice_next = invoice_meta["max_by_year"].get(current_year, 0) + 1
    for row in series:
        if row["doc_type"] == "invoice" and row["is_default"]:
            check(client.put(f"/catalog/series/{row['id']}", json={
                "doc_type": "invoice", "prefix": INVOICE_PREFIX, "format": "%YYYY%/%NNNNN%",
                "next_number": invoice_next, "year_reset": True, "is_default": True,
            }), "series invoice")
            print(f"· invoice series: {INVOICE_PREFIX}%YYYY%/%NNNNN%, next {invoice_next}")
        if row["doc_type"] == "purchase" and row["is_default"]:
            check(client.put(f"/catalog/series/{row['id']}", json={
                "doc_type": "purchase", "prefix": PURCHASE_PREFIX, "format": "%NNNNN%",
                "next_number": purchase_meta["max_pur"] + 1,
                "year_reset": False, "is_default": True,
            }), "series purchase")
            print(f"· purchase series: next {PURCHASE_PREFIX}{purchase_meta['max_pur'] + 1:05d}")


# ------------------------------------------------------------ verification ----

def verify(invoice_meta: dict, purchase_meta: dict) -> None:
    if DRY:
        return
    print("\n=== VERIFICATION (export vs imported) ===")
    for year, expected in sorted(invoice_meta["sums"].items()):
        data = check(client.get(
            f"/invoices?date_from={year}-01-01&date_to={year}-12-31&limit=1"), "verify inv")
        got = Decimal(data["sum_total"])
        flag = "OK" if abs(got - expected) < Decimal("0.05") else "MISMATCH"
        print(f"  income {year}: export {expected:.2f} / imported {got} → {flag}")
        if flag != "OK":
            warnings.append(f"income mismatch {year}: export {expected:.2f} vs {got}")
    for year, expected in sorted(purchase_meta["sums"].items()):
        data = check(client.get(
            f"/expenses?date_from={year}-01-01&date_to={year}-12-31&limit=1"), "verify exp")
        got = Decimal(data["sum_total"])
        flag = "OK" if abs(got - expected) < Decimal("0.05") else "MISMATCH"
        print(f"  purchases {year}: export {expected:.2f} / imported {got} → {flag}")
        if flag != "OK":
            warnings.append(f"purchases mismatch {year}: export {expected:.2f} vs {got}")


def main() -> None:
    global DRY, FILES, INVOICE_PREFIX, PURCHASE_PREFIX, PAID_UNTIL_YEAR
    parser = argparse.ArgumentParser(description="Import a Holded export into CubeBooks.")
    parser.add_argument("--source", required=True, help="folder with the Holded export")
    parser.add_argument("--org", required=True, help="name of the target organization")
    parser.add_argument("--category-map", help="JSON file with the expense category map "
                        "(see holded_category_map.example.json)")
    parser.add_argument("--invoice-prefix", default=INVOICE_PREFIX,
                        help="sales invoice prefix (default %(default)s)")
    parser.add_argument("--purchase-prefix", default=PURCHASE_PREFIX,
                        help="purchase internal number prefix (default %(default)s)")
    parser.add_argument("--paid-until-year", type=int, default=PAID_UNTIL_YEAR,
                        help="purchases up to that year are imported as paid "
                        "(default %(default)s)")
    for kind in FILE_PATTERNS:
        parser.add_argument(f"--{kind}-file", help=f"{kind} file (default: pattern "
                            f"{FILE_PATTERNS[kind]!r} inside --source)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    DRY = args.dry_run
    INVOICE_PREFIX, PURCHASE_PREFIX = args.invoice_prefix, args.purchase_prefix
    PAID_UNTIL_YEAR = args.paid_until_year
    source = Path(args.source)
    if not source.is_dir():
        die(f"{source} does not exist")
    if args.category_map:
        load_category_map(Path(args.category_map))
    FILES = discover_files(source, {k: getattr(args, f"{k}_file") for k in FILE_PATTERNS})
    for kind, paths in FILES.items():
        print(f"· {kind}: {', '.join(p.name for p in paths) or 'not found'}")

    login()
    ensure_org(args.org)
    categories = ensure_categories()
    contacts = import_contacts(source)
    _, invoice_meta = import_invoices(source, contacts)
    purchase_meta = import_purchases(source, contacts, categories)
    import_payroll(source)
    import_services(source)
    if (source / "Banco").is_dir():
        import_banks(source)
    else:
        print("· banks: no Banco/ folder, skipped")
    adjust_series(invoice_meta, purchase_meta)
    verify(invoice_meta, purchase_meta)

    print(f"\n{'[DRY-RUN] ' if DRY else ''}Migration finished.")
    if warnings:
        print(f"\nWARNINGS ({len(warnings)}):")
        for w in warnings:
            print(f"  ! {w}")


if __name__ == "__main__":
    main()
