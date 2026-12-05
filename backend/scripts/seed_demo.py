"""Demo data seeder — fills the whole platform through the public API.

Creates an obviously fictional US-flavored dataset in the active organization
(contacts, services, invoices across several months, quotes in every lifecycle
state, purchases, two bank accounts with imported statements + reconciliation,
employees with confirmed payroll runs, recurring templates). Company names are
movie/comic-style fakes on purpose so screenshots are safe to share.

Usage (stack must be running), from the folder with docker-compose.yml:
    docker compose exec api python scripts/seed_demo.py
Inside the api container it talks to the API on localhost:8000 and signs in
with the admin credentials of the stack (ADMIN_EMAIL / ADMIN_PASSWORD).

From a development checkout, against any running stack:
    cd backend && CUBEBOOKS_URL=http://localhost:3000 \
    CUBEBOOKS_EMAIL=admin@example.com CUBEBOOKS_PASSWORD=... \
        uv run python scripts/seed_demo.py

Safe-guard: refuses to run twice against the same organization (sentinel =
service code INFRA-01). Wipe the DB volume for a fresh start:
    docker compose down -v && docker compose up -d
"""

import io
import os
import sys
from datetime import date, timedelta

import httpx

BASE = os.environ.get("CUBEBOOKS_URL", "http://localhost:8000")
EMAIL = (os.environ.get("CUBEBOOKS_EMAIL") or os.environ.get("CUBEBOOKS_ADMIN_EMAIL")
         or "admin@example.com")
PASSWORD = (os.environ.get("CUBEBOOKS_PASSWORD") or os.environ.get("CUBEBOOKS_ADMIN_PASSWORD")
            or "local-dev-password")

client = httpx.Client(base_url=f"{BASE}/api", timeout=60)

# Every date is relative to today (the last five months up to the current one),
# so the dashboard of a fresh install is never empty.
TODAY = date.today()


def month_of(back: int) -> tuple[int, int]:
    """(year, month) of the month `back` months before the current one."""
    index = TODAY.year * 12 + TODAY.month - 1 - back
    return index // 12, index % 12 + 1


def day_in(back: int, day: int) -> date:
    """`day` of the month `back` months ago (capped at 28; in the current month,
    never after today)."""
    year, month = month_of(back)
    day = min(day, 28)
    if back == 0:
        day = min(day, TODAY.day)
    return date(year, month, day)


def first_of_month_ahead(ahead: int) -> date:
    index = TODAY.year * 12 + TODAY.month - 1 + ahead
    return date(index // 12, index % 12 + 1, 1)


def die(msg: str) -> None:
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def check(response: httpx.Response, context: str) -> dict | list:
    if response.status_code >= 400:
        die(f"{context}: HTTP {response.status_code} — {response.text[:300]}")
    return response.json() if response.content else {}


def login() -> None:
    response = client.post("/auth/login", json={"email": EMAIL, "password": PASSWORD})
    check(response, "login")
    # The API marks cookies Secure in prod mode; httpx's jar won't replay those
    # over plain http://localhost, so re-set the token without flags.
    token = response.cookies.get("access_token")
    if not token:
        die("login returned no access_token cookie")
    client.cookies = httpx.Cookies({"access_token": token})
    print(f"· signed in as {EMAIL}")


# ---------------------------------------------------------------- catalog ----

def company_settings() -> None:
    check(client.put("/settings/values/company", json={
        "legal_name": "Acme Software Inc.",
        "tax_id": "00-0000000",
        "address": "100 Example St, Springfield",
        "country": "US", "base_currency": "USD",
        "invoice_footer": "Acme Software Inc. — EIN 00-0000000 — "
                          "100 Example St, Springfield",
        "pdf_accent_color": "#1a3a6b",
        "languages": ["es", "en"], "logo_document_id": None,
    }), "company settings")
    # A US sales-tax rate on top of the seeded IGI set
    taxes = check(client.get("/catalog/taxes"), "taxes")
    if not any(t["name"].startswith("Sales tax") for t in taxes):
        check(client.post("/catalog/taxes", json={
            "name": "Sales tax 8.25%", "rate": "8.25", "kind": "vat", "is_default": False,
        }), "create sales tax")
    print("· company + taxes configured")


def get_default_series(doc_type: str) -> str:
    series = check(client.get("/catalog/series"), "series")
    return next(s["id"] for s in series if s["doc_type"] == doc_type and s["is_default"])


def get_tax(prefix: str) -> str:
    taxes = check(client.get("/catalog/taxes"), "taxes")
    return next(t["id"] for t in taxes if t["name"].startswith(prefix))


def get_category(name: str) -> str:
    categories = check(client.get("/catalog/categories"), "categories")
    return next(c["id"] for c in categories if c["name"] == name)


# --------------------------------------------------------------- contacts ----

# All names are intentionally fictional (movie/TV-style); EINs are fake.
CUSTOMERS = [
    ("Globex Hosting Corp", "84-2233445", "billing.globex@example.com", "Austin",
     30, ["hosting", "recurrente"]),
    ("Initech Consulting LLC", "47-1122334", "accounts.initech@example.com", "Denver",
     15, ["consultoria"]),
    ("Stark Web Services Inc.", "92-5566778", "procurement.stark@example.com", "Seattle",
     60, ["web"]),
    ("Umbrella Cloud LLC", "61-8899001", "finance.umbrella@example.com", "Portland",
     30, ["cloud"]),
    ("Pied Piper Networks", "45-6677889", "info.piedpiper@example.com", "Palo Alto",
     30, []),
]

SUPPLIERS = [
    ("Vandelay Datacenter Inc.", "82-7654321", "invoices.vandelay@example.com", 15),
    ("Gotham National Bank", "31-9988776", "fees.gothambank@example.com", 0),
    ("Wolfram & Hart Advisors LLP", "56-4433221", "clients.wolframhart@example.com", 30),
    ("Hooli Infrastructure LLC", "88-1234567", "billing.hooli@example.com", 7),
    ("Dunder Mifflin Office Supply Inc.", "23-7788990", "orders.dundermifflin@example.com", 30),
]


def contacts() -> tuple[dict, dict]:
    customers, suppliers = {}, {}
    for name, tax_id, email, city, terms, tags in CUSTOMERS:
        row = check(client.post("/contacts", json={
            "kind": "customer", "legal_name": name, "tax_id": tax_id, "email": email,
            "city": city, "payment_terms_days": terms, "tags": tags, "is_company": True,
            "payment_method": "Transferencia",
        }), f"customer {name}")
        customers[name] = row["id"]
    for name, tax_id, email, terms in SUPPLIERS:
        row = check(client.post("/contacts", json={
            "kind": "supplier", "legal_name": name, "tax_id": tax_id, "email": email,
            "payment_terms_days": terms, "is_company": True,
        }), f"supplier {name}")
        suppliers[name] = row["id"]
    print(f"· {len(customers)} customers and {len(suppliers)} suppliers")
    return customers, suppliers


# --------------------------------------------------------------- services ----

SERVICES = [
    ("INFRA-01", "Gestión de infraestructura", "950", "Administración de servidores y monitorización 24/7"),
    ("HOUS-01", "Housing 1U", "120", "Alojamiento de servidor 1U en datacenter, energía incluida"),
    ("HOUS-04", "Housing 4U", "390", "Alojamiento de servidor 4U en datacenter"),
    ("SUP-H", "Soporte técnico (hora)", "65", None),
    ("BKP-2T", "Backup gestionado 2TB", "45", "Copia diaria cifrada con retención 30 días"),
    ("CONS-D", "Consultoría (día)", "480", "Consultoría de arquitectura e infraestructura"),
]


def services(tax_igi: str) -> dict:
    result = {}
    for code, name, price, description in SERVICES:
        row = check(client.post("/services", json={
            "code": code, "name": name, "unit_price": price,
            "description": description, "tax_id": tax_igi,
        }), f"service {code}")
        result[code] = row["id"]
    print(f"· {len(result)} services in the catalog")
    return result


# --------------------------------------------------------------- invoices ----

def invoices(customers: dict, svc: dict, series_invoice: str, series_credit: str) -> list[dict]:
    """Issued invoices over the last five months + one draft + one credit note."""
    plan = [
        # (customer, issue_date, lines)
        ("Globex Hosting Corp", day_in(4, 10),
         [{"service_id": svc["INFRA-01"], "qty": "1"}]),
        ("Initech Consulting LLC", day_in(4, 24),
         [{"service_id": svc["HOUS-01"], "qty": "2"}, {"service_id": svc["BKP-2T"], "qty": "1"}]),
        ("Globex Hosting Corp", day_in(3, 10),
         [{"service_id": svc["INFRA-01"], "qty": "1"}]),
        ("Stark Web Services Inc.", day_in(3, 18),
         [{"service_id": svc["CONS-D"], "qty": "3"},
          {"description": "Desplazamiento", "qty": "1", "unit_price": "80"}]),
        ("Globex Hosting Corp", day_in(2, 10),
         [{"service_id": svc["INFRA-01"], "qty": "1"}, {"service_id": svc["SUP-H"], "qty": "6"}]),
        ("Umbrella Cloud LLC", day_in(2, 22),
         [{"service_id": svc["HOUS-04"], "qty": "1"}]),
        ("Globex Hosting Corp", day_in(1, 11),
         [{"service_id": svc["INFRA-01"], "qty": "1"}]),
        ("Pied Piper Networks", day_in(1, 2),       # short terms → overdue by now
         [{"service_id": svc["SUP-H"], "qty": "12"}]),
        ("Globex Hosting Corp", day_in(0, 10),
         [{"service_id": svc["INFRA-01"], "qty": "1"}]),
        ("Initech Consulting LLC", day_in(0, 15),
         [{"service_id": svc["HOUS-01"], "qty": "2"}, {"service_id": svc["BKP-2T"], "qty": "1"}]),
    ]
    issued = []
    for customer, issue_date, lines in plan:
        draft = check(client.post("/invoices", json={
            "contact_id": customers[customer], "series_id": series_invoice, "lines": lines,
        }), f"invoice for {customer}")
        row = check(client.post(f"/invoices/{draft['id']}/issue?issue_date={issue_date.isoformat()}"),
                    f"issue {customer} {issue_date}")
        issued.append(row)
    # A draft (shown as Borrador in the list)
    check(client.post("/invoices", json={
        "contact_id": customers["Stark Web Services Inc."], "series_id": series_invoice,
        "lines": [{"service_id": svc["CONS-D"], "qty": "2"}],
        "notes": "Pendiente de confirmar alcance con cliente",
    }), "draft invoice")
    # Credit note over the April Umbrella invoice (customer complaint)
    umbrella = issued[5]
    credit = check(client.post("/invoices", json={
        "kind": "credit_note", "contact_id": customers["Umbrella Cloud LLC"],
        "series_id": series_credit, "rectifies_invoice_id": umbrella["id"],
        "lines": [{"description": "Abono parcial housing (incidencia red)",
                   "qty": "1", "unit_price": "97.50"}],
    }), "credit note draft")
    check(
        client.post(f"/invoices/{credit['id']}/issue?issue_date={day_in(1, 5).isoformat()}"),
        "issue credit note",
    )
    print(f"· {len(issued)} issued invoices + 1 draft + 1 credit note")
    return issued


# ------------------------------------------------------------------ quotes ----

def quotes(customers: dict, svc: dict, series_invoice: str) -> None:
    def new_quote(customer: str, lines: list) -> dict:
        return check(client.post("/quotes", json={
            "contact_id": customers[customer], "lines": lines,
        }), f"quote {customer}")

    # Draft
    new_quote("Pied Piper Networks", [{"service_id": svc["CONS-D"], "qty": "1"}])
    # Issued (pending answer)
    pending = new_quote("Stark Web Services Inc.", [{"service_id": svc["INFRA-01"], "qty": "1"},
                                                    {"service_id": svc["BKP-2T"], "qty": "2"}])
    check(client.post(f"/quotes/{pending['id']}/issue"), "issue quote")
    # Rejected
    rejected = new_quote("Initech Consulting LLC", [{"service_id": svc["HOUS-04"], "qty": "2"}])
    check(client.post(f"/quotes/{rejected['id']}/issue"), "issue quote")
    check(client.post(f"/quotes/{rejected['id']}/reject"), "reject quote")
    # Accepted + converted + invoiced
    won = new_quote("Umbrella Cloud LLC", [{"service_id": svc["INFRA-01"], "qty": "1"},
                                           {"service_id": svc["SUP-H"], "qty": "5"}])
    check(client.post(f"/quotes/{won['id']}/issue"), "issue quote")
    check(client.post(f"/quotes/{won['id']}/accept"), "accept quote")
    converted = check(client.post(f"/quotes/{won['id']}/convert"), "convert quote")
    # The converted draft has no series (quote series is not valid for invoices)
    detail = check(client.get(f"/invoices/{converted['id']}"), "converted invoice")
    check(client.put(f"/invoices/{converted['id']}", json={
        "contact_id": detail["contact_id"], "series_id": series_invoice,
        "lines": [{"service_id": line["service_id"], "description": line["description"],
                   "qty": line["qty"], "unit_price": line["unit_price"],
                   "tax_id": line["tax_id"]} for line in detail["lines"]],
    }), "set series on converted")
    check(client.post(f"/invoices/{converted['id']}/issue?issue_date={day_in(0, 28).isoformat()}"),
          "issue converted")
    print("· 4 quotes (draft, issued, rejected, accepted→invoiced)")


# --------------------------------------------------------------- purchases ----

def purchases(suppliers: dict) -> list[dict]:
    infra = get_category("Infraestructura y hosting")
    profesionales = get_category("Gestoría y profesionales")
    bancarios = get_category("Gastos bancarios")
    suministros = get_category("Suministros")
    plan = [
        ("Hooli Infrastructure LLC", "HI", day_in(3, 28), "119.40", "0", infra, None),
        ("Hooli Infrastructure LLC", "HI", day_in(2, 28), "119.40", "0", infra, None),
        ("Hooli Infrastructure LLC", "HI", day_in(1, 28), "119.40", "0", infra, None),
        ("Hooli Infrastructure LLC", "HI", day_in(0, 28), "119.40", "0", infra, None),
        ("Vandelay Datacenter Inc.", "VD", day_in(2, 5), "86.03", "3.87", infra, "paid"),
        ("Vandelay Datacenter Inc.", "VD", day_in(0, 5), "86.03", "3.87", infra, None),
        ("Wolfram & Hart Advisors LLP", "WH", day_in(2, 15), "220.00", "9.90", profesionales, "paid"),
        ("Dunder Mifflin Office Supply Inc.", "DM", day_in(1, 20), "64.35", "0", suministros, None),
        ("Gotham National Bank", "GNB", day_in(0, 28), "12.40", "0", bancarios, "paid"),
    ]
    rows = []
    paid = 0
    for supplier, prefix, issue, subtotal, tax, category, mark in plan:
        number = f"{prefix}-{issue:%Y%m%d}"
        total = f"{float(subtotal) + float(tax):.2f}"
        row = check(client.post("/expenses", json={
            "contact_id": suppliers[supplier], "supplier_invoice_number": number,
            "issue_date": issue.isoformat(), "subtotal": subtotal, "tax_total": tax, "total": total,
            "category_id": category,
        }), f"expense {number}")
        if mark == "paid":
            check(client.patch(f"/expenses/{row['id']}", json={"status": "paid"}),
                  f"mark paid {number}")
            paid += 1
        rows.append(row)
    print(f"· {len(rows)} purchases recorded ({paid} marked paid)")
    return rows


# ----------------------------------------------------------------- banking ----

def wise_csv(rows: list[tuple[str, str, str, str, str, str]]) -> bytes:
    """Rows: (date %d-%m-%Y, amount, description, reference, payee, external id)."""
    out = io.StringIO()
    out.write("Date,Amount,Currency,Description,Payment Reference,Payee Name,TransferWise ID\n")
    for d, amount, description, reference, payee, ext in rows:
        out.write(f"{d},{amount},USD,{description},{reference},{payee},{ext}\n")
    return out.getvalue().encode()


def banking(issued: list[dict], customers: dict) -> None:
    profiles = check(client.get("/banking/profiles"), "profiles")
    wise_profile = next(p["id"] for p in profiles if "Wise" in p["name"])

    mercury = check(client.post("/banking/accounts", json={
        "name": "Mercury Checking", "currency": "USD", "iban": None,
        "default_import_profile_id": wise_profile,
    }), "mercury account")
    chase = check(client.post("/banking/accounts", json={
        "name": "Chase Business", "currency": "USD", "iban": None,
    }), "chase account")

    def bank_day(day: date) -> str:
        return day.strftime("%d-%m-%Y")

    def paid_row(invoice: dict, ext: str) -> tuple:
        name = next(n for n, cid in customers.items() if cid == invoice["contact_id"])
        paid_on = min(date.fromisoformat(invoice["issue_date"]) + timedelta(days=3), TODAY)
        return (bank_day(paid_on), invoice["total"], "Incoming transfer", invoice["full_number"], name, ext)

    # Mercury: 4 incoming payments matched by reference + fees + supplier card charges
    mercury_rows = [
        paid_row(issued[0], "TW-101"),
        paid_row(issued[2], "TW-102"),
        paid_row(issued[4], "TW-103"),
        paid_row(issued[6], "TW-104"),
        (
            bank_day(day_in(2, 28)), "-119.40",
            "Card payment Hooli Infrastructure", "", "Hooli Infrastructure LLC", "TW-105",
        ),
        (
            bank_day(day_in(1, 28)), "-119.40",
            "Card payment Hooli Infrastructure", "", "Hooli Infrastructure LLC", "TW-106",
        ),
        (bank_day(day_in(0, 28)), "-12.40", "Bank charges", "", "", "TW-107"),
        (
            bank_day(day_in(0, 21)), "-350.00",
            "Transferencia a Chase Business", "", "Acme Software Inc", "TW-108",
        ),
    ]
    # Chase: one customer payment, advisors receipt, unknown movement
    chase_rows = [
        paid_row(issued[8], "CH-201"),
        (
            bank_day(day_in(2, 16)), "-229.90",
            "Recibo Wolfram & Hart Advisors", "", "Wolfram & Hart Advisors LLP", "CH-202",
        ),
        (bank_day(day_in(0, 21)), "350.00", "Traspaso desde Mercury", "", "Acme Software Inc", "CH-203"),
        (bank_day(day_in(0, 25)), "-45.00", "Cuota mantenimiento cuenta", "", "", "CH-204"),
    ]
    for account, rows, label in ((mercury, mercury_rows, "Mercury"), (chase, chase_rows, "Chase")):
        data = wise_csv(rows)
        result = check(client.post(
            f"/banking/accounts/{account['id']}/import?profile_id={wise_profile}",
            files={"file": (f"{label.lower()}-{TODAY.year}.csv", data, "text/csv")},
        ), f"import {label}")
        print(f"· {label}: {result['rows_imported']} transactions imported")

    recon = check(client.post("/recon/run"), "recon run")
    print(f"· reconciliation: {recon}")


# ----------------------------------------------------------------- scanner ----

def minimal_pdf(lines: list[str]) -> bytes:
    """Tiny single-page PDF writer (Helvetica text, no dependencies) so the
    seeder can drop a supplier invoice into the scanner queue. Avoid non-ASCII
    characters: the standard font encoding does not cover them."""
    def escape(text: str) -> str:
        return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")

    content = ["BT /F1 11 Tf 50 780 Td 16 TL"]
    for line in lines:
        content.append(f"({escape(line)}) Tj T*")
    content.append("ET")
    stream = "\n".join(content).encode("latin-1", "replace")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, obj in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode())
        out.write(obj)
        out.write(b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n".encode())
    out.write(b"0000000000 65535 f \n")
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF".encode()
    )
    return out.getvalue()


def scanner() -> None:
    """Drop a supplier invoice PDF into the scanner queue. The worker picks it
    up and runs the AI extraction in the background (needs ANTHROPIC_API_KEY;
    without it the document still lands in review with a flag)."""
    pdf = minimal_pdf([
        f"FACTURA F-{TODAY.year}-0081",
        "",
        "Globex Cloud Services Inc.",
        "EIN: 98-7654321",
        "500 Industrial Way, Springfield, OR 97477",
        "billing.globexcloud@example.com",
        "",
        "Cliente: Acme Software Inc. (EIN 00-0000000)",
        f"Fecha de emision: {day_in(0, 28):%d/%m/%Y}    "
        f"Vencimiento: {day_in(0, 28) + timedelta(days=30):%d/%m/%Y}",
        "",
        "Concepto                                Cant.   Precio    Total",
        f"Servidor cloud CX42 - {TODAY:%m/%Y}             1     92.00     92.00",
        "Almacenamiento por bloques 500GB          1     24.00     24.00",
        "Trafico adicional 2TB                     1     33.00     33.00",
        "",
        "Base imponible: 149.00 USD",
        "Sales tax (8.25%): 12.29 USD",
        "TOTAL: 161.29 USD",
        "",
        "Forma de pago: cargo en tarjeta",
    ])
    check(client.post(
        "/expenses/documents/upload",
        files={"files": ("factura-globexcloud.pdf", pdf, "application/pdf")},
    ), "scanner upload")
    print("· 1 invoice in the scanner (the AI extracts it in the background)")


# ----------------------------------------------------------------- payroll ----

def payroll() -> None:
    staff = [
        ("Alex Johnson", "CEO", "3800", "10"),
        ("Sam Rivera", "SRE", "2500", "6"),
        ("Jamie Chen", "Soporte", "1900", "4"),
    ]
    for name, position, gross, irpf in staff:
        check(client.post("/payroll/employees", json={
            "name": name, "position": position, "gross_monthly": gross, "irpf_pct": irpf,
        }), f"employee {name}")
    for back in (2, 1):
        year, month = month_of(back)
        run = check(client.post("/payroll/runs", json={"year": year, "month": month}),
                    f"payroll {month}/{year}")
        check(client.post(f"/payroll/runs/{run['id']}/confirm"), f"confirm {month}/{year}")
    year, month = month_of(0)
    check(client.post("/payroll/runs", json={"year": year, "month": month}),
          f"payroll draft {month}/{year}")
    print("· 3 employees; the two previous payslips posted, the current month's one in draft")


# --------------------------------------------------------------- recurring ----

def recurring(customers: dict, tax_igi: str) -> None:
    check(client.post("/recurring-invoices", json={
        "name": "Mantenimiento mensual Globex", "contact_id": customers["Globex Hosting Corp"],
        "frequency": "monthly", "interval": 1, "next_run_date": first_of_month_ahead(1).isoformat(),
        "auto_issue": True,
        "template_lines": [{"description": "Gestión de infraestructura — mensual",
                            "qty": "1", "unit_price": "950", "tax_id": tax_igi}],
    }), "recurring globex")
    check(client.post("/recurring-invoices", json={
        "name": "Housing trimestral Initech", "contact_id": customers["Initech Consulting LLC"],
        "frequency": "monthly", "interval": 3, "next_run_date": first_of_month_ahead(2).isoformat(),
        "auto_issue": False,
        "template_lines": [{"description": "Housing 1U (x2) — trimestre",
                            "qty": "6", "unit_price": "120", "tax_id": tax_igi}],
    }), "recurring initech")
    print("· 2 recurring templates")



def main() -> None:
    login()
    existing = check(client.get("/services?q=INFRA-01"), "sentinel")
    if existing:
        die("demo data already exists in this organization (service INFRA-01). "
            "To regenerate: docker compose down -v && docker compose up -d")

    company_settings()
    tax_igi = get_tax("IGI general")
    series_invoice = get_default_series("invoice")
    series_credit = get_default_series("credit_note")

    customers, suppliers = contacts()
    svc = services(tax_igi)
    issued = invoices(customers, svc, series_invoice, series_credit)
    quotes(customers, svc, series_invoice)
    purchases(suppliers)
    banking(issued, customers)
    scanner()
    payroll()
    recurring(customers, tax_igi)

    print("\nDemo complete. Open the web app and check Inicio, Ventas, Compras,")
    print("Tesorería, Contabilidad and RRHH — and switch organization in the sidebar.")


if __name__ == "__main__":
    main()
