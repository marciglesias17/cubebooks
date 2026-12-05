"""Billing project work: approved hours and fixed-price milestones.

Everything lands as a draft invoice, so nothing here consumes a number series
and the tests never disturb the shared counters.
"""

from decimal import Decimal


def _contact(client, name: str) -> dict:
    created = client.post("/api/contacts", json={"legal_name": name, "kind": "customer"})
    assert created.status_code == 201, created.text
    return created.json()


def _employee(client, name: str) -> dict:
    created = client.post("/api/payroll/employees",
                          json={"name": name, "gross_monthly": "3000.00"})
    assert created.status_code == 201, created.text
    return created.json()


def _project(client, code: str, contact_id: str | None = None, **overrides) -> dict:
    body = {"name": f"Proyecto {code}", "code": code, "hourly_rate": "100.00",
            "contact_id": contact_id}
    body.update(overrides)
    created = client.post("/api/projects", json=body)
    assert created.status_code == 201, created.text
    return created.json()


def _approved_hours(client, project_id: str, employee_id: str, hours: list[str],
                    **overrides) -> list[dict]:
    entries = []
    for index, value in enumerate(hours):
        body = {"project_id": project_id, "employee_id": employee_id,
                "entry_date": f"2072-01-{index + 1:02d}", "hours": value}
        body.update(overrides)
        created = client.post("/api/projects/time/entries", json=body)
        assert created.status_code == 201, created.text
        entries.append(created.json())
    approved = client.post("/api/projects/time/entries/approve",
                           json={"entry_ids": [e["id"] for e in entries]})
    assert approved.status_code == 200, approved.text
    return approved.json()


def test_preview_groups_hours_and_totals(client, admin):
    contact = _contact(client, "Cliente Facturable SL")
    project = _project(client, "BILL-PREV", contact["id"])
    employee = _employee(client, "Facturable Uno")
    _approved_hours(client, project["id"], employee["id"], ["2", "3"])

    preview = client.post(f"/api/projects/{project['id']}/billing/preview",
                          json={"group_by": "single"})
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert len(body["lines"]) == 1
    assert Decimal(body["lines"][0]["qty"]) == Decimal("5")
    assert Decimal(body["lines"][0]["unit_price"]) == Decimal("100")
    assert Decimal(body["subtotal"]) == Decimal("500")
    assert body["entry_count"] == 2
    assert body["unbillable"] == []

    # Previewing writes nothing: the hours are still approved and billable
    again = client.post(f"/api/projects/{project['id']}/billing/preview",
                        json={"group_by": "single"})
    assert Decimal(again.json()["subtotal"]) == Decimal("500")


def test_preview_splits_lines_by_task_and_by_rate(client, admin):
    contact = _contact(client, "Cliente Agrupado SL")
    project = _project(client, "BILL-GROUP", contact["id"])
    employee = _employee(client, "Facturable Dos")
    cheap = client.post(f"/api/projects/{project['id']}/tasks", json={
        "name": "Soporte", "hourly_rate": "50.00",
    }).json()

    _approved_hours(client, project["id"], employee["id"], ["2"])
    _approved_hours(client, project["id"], employee["id"], ["4"], task_id=cheap["id"])

    grouped = client.post(f"/api/projects/{project['id']}/billing/preview",
                          json={"group_by": "task"}).json()
    assert len(grouped["lines"]) == 2
    by_price = {Decimal(line["unit_price"]): line for line in grouped["lines"]}
    assert Decimal(by_price[Decimal("50")]["qty"]) == Decimal("4")
    assert "Soporte" in by_price[Decimal("50")]["description"]
    assert Decimal(grouped["subtotal"]) == Decimal("400")  # 2*100 + 4*50

    # Even collapsed into "single", two different rates cannot share one line
    single = client.post(f"/api/projects/{project['id']}/billing/preview",
                         json={"group_by": "single"}).json()
    assert len(single["lines"]) == 2
    assert Decimal(single["subtotal"]) == Decimal("400")


def test_hours_without_a_rate_block_the_invoice(client, admin):
    contact = _contact(client, "Cliente Sin Tarifa SL")
    project = _project(client, "BILL-NORATE", contact["id"], hourly_rate=None)
    employee = _employee(client, "Facturable Tres")
    _approved_hours(client, project["id"], employee["id"], ["2"])

    preview = client.post(f"/api/projects/{project['id']}/billing/preview", json={}).json()
    assert preview["lines"] == []
    assert len(preview["unbillable"]) == 1
    assert "tarifa" in preview["unbillable"][0]["reason"].lower()

    blocked = client.post(f"/api/projects/{project['id']}/billing/invoice", json={})
    assert blocked.status_code == 422, blocked.text


def test_invoicing_hours_creates_a_draft_and_marks_them(client, admin):
    contact = _contact(client, "Cliente Factura SL")
    project = _project(client, "BILL-INV", contact["id"])
    employee = _employee(client, "Facturable Cuatro")
    _approved_hours(client, project["id"], employee["id"], ["2", "1.5"])

    created = client.post(f"/api/projects/{project['id']}/billing/invoice",
                          json={"group_by": "single"})
    assert created.status_code == 201, created.text
    invoice = created.json()
    assert invoice["status"] == "draft"
    assert invoice["full_number"] is None      # numbering happens on issue
    # ...but the series is already set, so the draft is ready to be issued
    assert invoice["series_id"] is not None
    assert invoice["contact_id"] == contact["id"]
    assert len(invoice["lines"]) == 1
    assert Decimal(invoice["subtotal"]) == Decimal("350")
    # The line went through the normal pipeline, so it carries a tax snapshot
    assert invoice["lines"][0]["tax_rate_snapshot"] is not None

    entries = client.get(f"/api/projects/{project['id']}/time-entries").json()
    assert {entry["status"] for entry in entries} == {"invoiced"}
    assert all(entry["invoice_id"] == invoice["id"] for entry in entries)

    # Nothing left to bill
    empty = client.post(f"/api/projects/{project['id']}/billing/invoice", json={})
    assert empty.status_code == 422, empty.text


def test_generated_lines_carry_the_default_tax(client, admin):
    """Hours are not catalog items, so nothing would give the line a tax rate.
    Leaving it at zero would quietly produce invoices without IGI."""
    contact = _contact(client, "Cliente IGI SL")
    project = _project(client, "BILL-TAX", contact["id"])
    employee = _employee(client, "Facturable IGI")
    _approved_hours(client, project["id"], employee["id"], ["10"])

    default_tax = next(t for t in client.get("/api/catalog/taxes").json() if t["is_default"])
    invoice = client.post(f"/api/projects/{project['id']}/billing/invoice", json={}).json()

    assert invoice["lines"][0]["tax_id"] == default_tax["id"]
    assert Decimal(invoice["lines"][0]["tax_rate_snapshot"]) == Decimal(default_tax["rate"])
    expected = Decimal("1000") * Decimal(default_tax["rate"]) / 100
    assert Decimal(invoice["tax_total"]) == expected.quantize(Decimal("0.01"))
    assert Decimal(invoice["total"]) == Decimal("1000") + expected


def test_invoiced_hours_cannot_be_edited(client, admin):
    contact = _contact(client, "Cliente Congelado SL")
    project = _project(client, "BILL-FROZEN", contact["id"])
    employee = _employee(client, "Facturable Cinco")
    entries = _approved_hours(client, project["id"], employee["id"], ["1"])
    client.post(f"/api/projects/{project['id']}/billing/invoice", json={})

    edit = client.put(f"/api/projects/time/entries/{entries[0]['id']}", json={
        "project_id": project["id"], "employee_id": employee["id"],
        "entry_date": "2072-01-01", "hours": "8",
    })
    assert edit.status_code == 422, edit.text
    assert client.delete(f"/api/projects/time/entries/{entries[0]['id']}").status_code == 422


def test_already_billed_hours_never_get_billed_twice(client, admin):
    contact = _contact(client, "Cliente Carrera SL")
    project = _project(client, "BILL-RACE", contact["id"])
    employee = _employee(client, "Facturable Seis")
    entries = _approved_hours(client, project["id"], employee["id"], ["2", "2"])
    ids = [entry["id"] for entry in entries]

    # Somebody else bills the first entry while we still hold both ids
    first = client.post(f"/api/projects/{project['id']}/billing/invoice",
                        json={"entry_ids": [ids[0]]})
    assert first.status_code == 201, first.text

    racing = client.post(f"/api/projects/{project['id']}/billing/invoice",
                         json={"entry_ids": ids})
    # The selection is recomputed server-side, so the already-billed entry drops
    # out before the invoice is built: only the untouched hour is charged. (The
    # 409 guard is the narrower case where a row is claimed between that SELECT
    # and the UPDATE, which a synchronous test client cannot stage.)
    assert racing.status_code == 201, racing.text
    assert Decimal(racing.json()["subtotal"]) == Decimal("200")

    invoices = client.get("/api/invoices").json()["items"]
    linked = [inv for inv in invoices if inv["id"] in (first.json()["id"], racing.json()["id"])]
    assert len(linked) == 2


def test_deleting_the_draft_releases_the_hours(client, admin):
    contact = _contact(client, "Cliente Rollback SL")
    project = _project(client, "BILL-ROLLBACK", contact["id"])
    employee = _employee(client, "Facturable Siete")
    _approved_hours(client, project["id"], employee["id"], ["3"])

    invoice = client.post(f"/api/projects/{project['id']}/billing/invoice", json={}).json()
    assert client.delete(f"/api/invoices/{invoice['id']}").status_code == 204

    entries = client.get(f"/api/projects/{project['id']}/time-entries").json()
    assert entries[0]["status"] == "approved"
    assert entries[0]["invoice_id"] is None

    # And they can be billed again
    again = client.post(f"/api/projects/{project['id']}/billing/invoice", json={})
    assert again.status_code == 201, again.text
    assert Decimal(again.json()["subtotal"]) == Decimal("300")


def test_voiding_the_invoice_releases_the_hours(client, admin):
    contact = _contact(client, "Cliente Anulado SL")
    project = _project(client, "BILL-VOID", contact["id"])
    employee = _employee(client, "Facturable Ocho")
    _approved_hours(client, project["id"], employee["id"], ["1"])

    invoice = client.post(f"/api/projects/{project['id']}/billing/invoice", json={}).json()
    voided = client.post(f"/api/invoices/{invoice['id']}/void")
    assert voided.status_code == 200, voided.text

    entries = client.get(f"/api/projects/{project['id']}/time-entries").json()
    assert entries[0]["status"] == "approved"
    assert entries[0]["invoice_id"] is None


def test_milestones_crud_and_invoicing(client, admin):
    contact = _contact(client, "Cliente Hitos SL")
    project = _project(client, "BILL-MILE", contact["id"], billing_mode="fixed_price")

    first = client.post(f"/api/projects/{project['id']}/milestones", json={
        "name": "Fase 1 — diseño", "amount": "2000.00",
    })
    assert first.status_code == 201, first.text
    assert first.json()["status"] == "pending"
    assert first.json()["position"] == 0

    second = client.post(f"/api/projects/{project['id']}/milestones", json={
        "name": "Fase 2 — desarrollo", "amount": "5000.00",
    }).json()
    assert second["position"] == 1

    listed = client.get(f"/api/projects/{project['id']}/milestones").json()
    assert [m["name"] for m in listed] == ["Fase 1 — diseño", "Fase 2 — desarrollo"]

    invoice = client.post(f"/api/projects/{project['id']}/billing/milestone-invoice",
                          json={"milestone_ids": [first.json()["id"], second["id"]]})
    assert invoice.status_code == 201, invoice.text
    assert len(invoice.json()["lines"]) == 2
    assert Decimal(invoice.json()["subtotal"]) == Decimal("7000")

    after = client.get(f"/api/projects/{project['id']}/milestones").json()
    assert {m["status"] for m in after} == {"invoiced"}

    # An invoiced milestone is frozen, and cannot be billed twice
    frozen = client.put(f"/api/projects/{project['id']}/milestones/{second['id']}",
                        json={"name": "Otro nombre", "amount": "1.00"})
    assert frozen.status_code == 422, frozen.text
    assert client.delete(
        f"/api/projects/{project['id']}/milestones/{second['id']}"
    ).status_code == 422
    repeat = client.post(f"/api/projects/{project['id']}/billing/milestone-invoice",
                         json={"milestone_ids": [second["id"]]})
    assert repeat.status_code == 409, repeat.text


def test_deleting_the_draft_releases_the_milestones(client, admin):
    contact = _contact(client, "Cliente Hito Rollback SL")
    project = _project(client, "BILL-MILE-ROLL", contact["id"])
    milestone = client.post(f"/api/projects/{project['id']}/milestones", json={
        "name": "Entrega única", "amount": "1200.00",
    }).json()

    invoice = client.post(f"/api/projects/{project['id']}/billing/milestone-invoice",
                          json={"milestone_ids": [milestone["id"]]}).json()
    assert client.delete(f"/api/invoices/{invoice['id']}").status_code == 204

    released = client.get(f"/api/projects/{project['id']}/milestones").json()[0]
    assert released["status"] == "pending"
    assert released["invoice_id"] is None


def test_a_project_without_a_customer_cannot_be_billed(client, admin):
    project = _project(client, "BILL-NOCLIENT", None)
    employee = _employee(client, "Facturable Nueve")
    _approved_hours(client, project["id"], employee["id"], ["1"])

    blocked = client.post(f"/api/projects/{project['id']}/billing/invoice", json={})
    assert blocked.status_code == 422, blocked.text

    # Naming a customer for this one invoice is enough
    contact = _contact(client, "Cliente Puntual SL")
    ok = client.post(f"/api/projects/{project['id']}/billing/invoice",
                     json={"contact_id": contact["id"]})
    assert ok.status_code == 201, ok.text


def test_non_billable_hours_are_never_invoiced(client, admin):
    contact = _contact(client, "Cliente Interno SL")
    project = _project(client, "BILL-NONBILL", contact["id"])
    employee = _employee(client, "Facturable Diez")
    _approved_hours(client, project["id"], employee["id"], ["4"], billable=False)

    preview = client.post(f"/api/projects/{project['id']}/billing/preview", json={}).json()
    assert preview["lines"] == []
    assert preview["unbillable"] == []
    blocked = client.post(f"/api/projects/{project['id']}/billing/invoice", json={})
    assert blocked.status_code == 422, blocked.text
