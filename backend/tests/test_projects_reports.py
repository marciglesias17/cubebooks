"""Project profitability: invoiced revenue against labour cost and expenses.

Revenue only exists once an invoice is issued, so this module is the only one in
the projects suite that consumes number series. It parks the invoice and
credit-note counters far away (90001+) and restores them afterwards, the same
trick the analytics tests use for PUR — otherwise test_smoke, which asserts the
first invoice is numbered 0001, breaks depending on test order.
"""

from decimal import Decimal

import pytest

_SERIES_FIELDS = ("doc_type", "prefix", "format", "next_number", "year_reset", "is_default")
_PARKED_FROM = 90001


# Module-scoped on purpose: re-parking before every test would rewind the
# counter and the second test would try to mint a full_number that already
# exists (unique per organization) and get a 409.
@pytest.fixture(scope="module", autouse=True)
def parked_series(client, admin):
    """Move the sales counters out of everybody else's way for this module."""
    series = [
        s for s in client.get("/api/catalog/series").json()
        if s["doc_type"] in ("invoice", "credit_note") and s["is_default"]
    ]
    originals = {s["id"]: {field: s[field] for field in _SERIES_FIELDS} for s in series}
    for series_id, original in originals.items():
        # year_reset must go off while parked: the series resets to 1 the first
        # time it is used in a year it has not seen, which would undo the park
        # and mint the very numbers other modules expect to be free.
        parked = client.put(
            f"/api/catalog/series/{series_id}",
            json={**original, "next_number": _PARKED_FROM, "year_reset": False},
        )
        assert parked.status_code == 200, parked.text
    yield
    for series_id, original in originals.items():
        restored = client.put(f"/api/catalog/series/{series_id}", json=original)
        assert restored.status_code == 200, restored.text


def _contact(client, name: str) -> dict:
    created = client.post("/api/contacts", json={"legal_name": name, "kind": "both"})
    assert created.status_code == 201, created.text
    return created.json()


def _employee(client, name: str, **overrides) -> dict:
    body = {"name": name, "gross_monthly": "3000.00"}
    body.update(overrides)
    created = client.post("/api/payroll/employees", json=body)
    assert created.status_code == 201, created.text
    return created.json()


def _project(client, code: str, contact_id: str | None = None, **overrides) -> dict:
    body = {"name": f"Proyecto {code}", "code": code, "hourly_rate": "100.00",
            "contact_id": contact_id}
    body.update(overrides)
    created = client.post("/api/projects", json=body)
    assert created.status_code == 201, created.text
    return created.json()


def _approve_hours(client, project_id: str, employee_id: str, hours: list[str]) -> list[dict]:
    entries = []
    for index, value in enumerate(hours):
        created = client.post("/api/projects/time/entries", json={
            "project_id": project_id, "employee_id": employee_id,
            "entry_date": f"2073-02-{index + 1:02d}", "hours": value,
        })
        assert created.status_code == 201, created.text
        entries.append(created.json())
    approved = client.post("/api/projects/time/entries/approve",
                           json={"entry_ids": [e["id"] for e in entries]})
    assert approved.status_code == 200, approved.text
    return approved.json()


def test_margin_counts_issued_revenue_against_labour_cost(client, admin):
    contact = _contact(client, "Cliente Margen SL")
    project = _project(client, "PNL-MARGIN", contact["id"])
    employee = _employee(client, "Rentable Uno")   # 3000 gross -> 23.625 €/h
    _approve_hours(client, project["id"], employee["id"], ["10"])

    # Nothing invoiced yet: cost only, and margin is negative
    before = client.get(f"/api/projects/{project['id']}/profitability")
    assert before.status_code == 200, before.text
    body = before.json()
    assert Decimal(body["revenue"]["invoiced"]) == Decimal("0")
    assert Decimal(body["costs"]["labour"]) == Decimal("236.25")   # 10 * 23.625
    assert Decimal(body["margin"]) == Decimal("-236.25")
    assert body["margin_pct"] is None                              # undefined, not 0 %
    assert Decimal(body["hours"]["logged"]) == Decimal("10")

    invoice = client.post(f"/api/projects/{project['id']}/billing/invoice", json={}).json()

    # A draft is revenue *pending*, never revenue
    drafted = client.get(f"/api/projects/{project['id']}/profitability").json()
    assert Decimal(drafted["revenue"]["invoiced"]) == Decimal("0")
    assert Decimal(drafted["revenue"]["draft_pending"]) == Decimal("1000")

    issued = client.post(f"/api/invoices/{invoice['id']}/issue", json={})
    assert issued.status_code == 200, issued.text

    after = client.get(f"/api/projects/{project['id']}/profitability").json()
    assert Decimal(after["revenue"]["invoiced"]) == Decimal("1000")   # base, IGI excluded
    assert Decimal(after["revenue"]["draft_pending"]) == Decimal("0")
    assert Decimal(after["margin"]) == Decimal("763.75")
    assert Decimal(after["margin_pct"]) == Decimal("76.38")
    assert Decimal(after["hours"]["invoiced"]) == Decimal("10")


def test_expenses_charged_to_the_project_eat_the_margin(client, admin):
    contact = _contact(client, "Proveedor Proyecto SL")
    project = _project(client, "PNL-EXPENSE", contact["id"])

    expense = client.post("/api/expenses", json={
        "contact_id": contact["id"], "supplier_invoice_number": "PRJ-COST-1",
        "issue_date": "2073-02-10", "subtotal": "300.00", "tax_total": "13.50",
        "total": "313.50", "project_id": project["id"],
    })
    assert expense.status_code == 201, expense.text
    assert expense.json()["project_id"] == project["id"]

    body = client.get(f"/api/projects/{project['id']}/profitability").json()
    # The base, not the total: IGI on purchases is deductible
    assert Decimal(body["costs"]["expenses"]) == Decimal("300")
    assert Decimal(body["costs"]["total"]) == Decimal("300")
    assert Decimal(body["margin"]) == Decimal("-300")

    # Unassigning has to work too: a null project_id is a real value, not the
    # "field omitted" that every other patch field treats None as.
    cleared = client.patch(f"/api/expenses/{expense.json()['id']}", json={"project_id": None})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["project_id"] is None
    after = client.get(f"/api/projects/{project['id']}/profitability").json()
    assert Decimal(after["costs"]["expenses"]) == Decimal("0")


def test_hours_without_a_cost_are_reported_not_hidden(client, admin):
    contact = _contact(client, "Cliente Sin Coste SL")
    project = _project(client, "PNL-NOCOST", contact["id"])
    # No salary and no override: there is nothing to derive a cost from
    employee = _employee(client, "Rentable Sin Sueldo", gross_monthly="0")
    _approve_hours(client, project["id"], employee["id"], ["5"])

    body = client.get(f"/api/projects/{project['id']}/profitability").json()
    assert Decimal(body["costs"]["labour"]) == Decimal("0")
    # Surfaced, so a margin that ignores them is visibly incomplete
    assert Decimal(body["hours"]["without_cost"]) == Decimal("5")
    assert Decimal(body["hours"]["logged"]) == Decimal("5")


def test_credit_notes_subtract_from_revenue(client, admin):
    contact = _contact(client, "Cliente Abono SL")
    project = _project(client, "PNL-CREDIT", contact["id"])
    employee = _employee(client, "Rentable Abono")
    _approve_hours(client, project["id"], employee["id"], ["4"])

    invoice = client.post(f"/api/projects/{project['id']}/billing/invoice", json={}).json()
    client.post(f"/api/invoices/{invoice['id']}/issue", json={})
    assert Decimal(
        client.get(f"/api/projects/{project['id']}/profitability").json()["revenue"]["invoiced"]
    ) == Decimal("400")

    credit_series = next(
        s for s in client.get("/api/catalog/series").json() if s["doc_type"] == "credit_note"
    )
    credit = client.post("/api/invoices", json={
        "kind": "credit_note", "contact_id": contact["id"],
        "series_id": credit_series["id"],
        "rectifies_invoice_id": invoice["id"], "project_id": project["id"],
        "lines": [{"description": "Abono horas", "qty": "1", "unit_price": "150.00"}],
    })
    assert credit.status_code == 201, credit.text
    issued = client.post(f"/api/invoices/{credit.json()['id']}/issue", json={})
    assert issued.status_code == 200, issued.text

    body = client.get(f"/api/projects/{project['id']}/profitability").json()
    assert Decimal(body["revenue"]["invoiced"]) == Decimal("250")


def test_voided_invoices_do_not_count_as_revenue(client, admin):
    contact = _contact(client, "Cliente Anulada SL")
    project = _project(client, "PNL-VOID", contact["id"])
    employee = _employee(client, "Rentable Anulado")
    _approve_hours(client, project["id"], employee["id"], ["2"])

    invoice = client.post(f"/api/projects/{project['id']}/billing/invoice", json={}).json()
    client.post(f"/api/invoices/{invoice['id']}/issue", json={})
    client.post(f"/api/invoices/{invoice['id']}/void")

    body = client.get(f"/api/projects/{project['id']}/profitability").json()
    assert Decimal(body["revenue"]["invoiced"]) == Decimal("0")


def test_budget_consumption(client, admin):
    contact = _contact(client, "Cliente Presupuesto SL")
    project = _project(client, "PNL-BUDGET", contact["id"],
                       budget_amount="2000.00", budget_hours="40.00")
    employee = _employee(client, "Rentable Presupuesto")
    _approve_hours(client, project["id"], employee["id"], ["10"])

    body = client.get(f"/api/projects/{project['id']}/profitability").json()
    assert Decimal(body["budget"]["hours_consumed_pct"]) == Decimal("25")   # 10 of 40
    assert Decimal(body["budget"]["consumed_pct"]) == Decimal("0")          # nothing invoiced
    assert body["hours"]["budget"] == "40.00"


def test_overview_aggregates_and_totals_match_the_details(client, admin):
    contact = _contact(client, "Cliente Resumen SL")
    first = _project(client, "PNL-OV-1", contact["id"])
    second = _project(client, "PNL-OV-2", contact["id"])
    employee = _employee(client, "Rentable Resumen")
    _approve_hours(client, first["id"], employee["id"], ["6"])
    _approve_hours(client, second["id"], employee["id"], ["4"])

    invoice = client.post(f"/api/projects/{first['id']}/billing/invoice", json={}).json()
    client.post(f"/api/invoices/{invoice['id']}/issue", json={})

    overview = client.get("/api/projects/reports/overview")
    assert overview.status_code == 200, overview.text
    rows = {row["project_id"]: row for row in overview.json()["items"]}

    detail_first = client.get(f"/api/projects/{first['id']}/profitability").json()
    assert rows[first["id"]]["margin"] == detail_first["margin"]
    assert rows[first["id"]]["contact_name"] == "Cliente Resumen SL"
    assert Decimal(rows[second["id"]]["revenue"]["invoiced"]) == Decimal("0")

    # The totals row must be the sum of the rows it shows, to the cent: labour
    # cost has sub-cent precision, so summing unrounded values would drift.
    totals = overview.json()["totals"]
    assert Decimal(totals["labour"]) == sum(
        Decimal(row["costs"]["labour"]) for row in rows.values()
    )
    assert Decimal(totals["invoiced"]) == sum(
        Decimal(row["revenue"]["invoiced"]) for row in rows.values()
    )
    assert Decimal(totals["cost"]) == sum(
        Decimal(row["costs"]["total"]) for row in rows.values()
    )


def test_archived_projects_drop_out_of_the_overview(client, admin):
    project = _project(client, "PNL-ARCHIVED")
    client.post(f"/api/projects/{project['id']}/archive")

    default_rows = client.get("/api/projects/reports/overview").json()["items"]
    assert all(row["project_id"] != project["id"] for row in default_rows)

    filtered = client.get("/api/projects/reports/overview?status=archived").json()["items"]
    assert any(row["project_id"] == project["id"] for row in filtered)
