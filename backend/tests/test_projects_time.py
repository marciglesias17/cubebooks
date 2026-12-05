"""Time tracking: logging hours, the timer, rate/cost snapshots and approval.

Uses its own project, employee and dates so it never collides with the rest of
the shared-database suite.
"""

from decimal import Decimal


def _employee(client, name: str, **overrides) -> dict:
    body = {"name": name, "gross_monthly": "3000.00"}
    body.update(overrides)
    created = client.post("/api/payroll/employees", json=body)
    assert created.status_code == 201, created.text
    return created.json()


def _linked_employee(client, admin) -> dict:
    """The employee bound to the logged-in admin. Only one may exist per
    organization, so every test that needs "my hours" shares this one."""
    existing = client.get("/api/payroll/employees").json()
    for employee in existing:
        if employee["user_id"] == admin["id"]:
            return employee
    return _employee(client, "Imputador Enlazado", user_id=admin["id"])


def _project(client, code: str, **overrides) -> dict:
    body = {"name": f"Proyecto {code}", "code": code, "hourly_rate": "60.00"}
    body.update(overrides)
    created = client.post("/api/projects", json=body)
    assert created.status_code == 201, created.text
    return created.json()


def _log(client, project_id: str, employee_id: str, hours: str, **overrides) -> dict:
    body = {
        "project_id": project_id, "employee_id": employee_id,
        "entry_date": "2070-03-02", "hours": hours,
    }
    body.update(overrides)
    created = client.post("/api/projects/time/entries", json=body)
    assert created.status_code == 201, created.text
    return created.json()


def test_hours_become_whole_minutes(client, admin):
    project = _project(client, "TIME-MIN")
    employee = _employee(client, "Imputador Minutos")

    entry = _log(client, project["id"], employee["id"], "1.5")
    assert entry["minutes"] == 90
    assert Decimal(entry["hours"]) == Decimal("1.5")
    assert entry["status"] == "draft"
    assert entry["project_name"] == "Proyecto TIME-MIN"
    assert entry["employee_name"] == "Imputador Minutos"

    # A third of an hour has no exact decimal form; the column stays integer
    third = _log(client, project["id"], employee["id"], "0.333")
    assert third["minutes"] == 20


def test_rate_hierarchy_task_beats_member_beats_project(client, admin):
    project = _project(client, "TIME-RATE", hourly_rate="60.00")
    employee = _employee(client, "Imputador Tarifas")

    # Only the project rate so far
    entry = _log(client, project["id"], employee["id"], "1")
    assert Decimal(entry["hourly_rate"]) == Decimal("60")

    # The member rate wins over the project's
    added = client.post(f"/api/projects/{project['id']}/members", json={
        "employee_id": employee["id"], "hourly_rate": "75.00",
    })
    assert added.status_code == 201, added.text
    entry = _log(client, project["id"], employee["id"], "1")
    assert Decimal(entry["hourly_rate"]) == Decimal("75")

    # The task rate wins over everything
    task = client.post(f"/api/projects/{project['id']}/tasks", json={
        "name": "Trabajo caro", "hourly_rate": "90.00",
    }).json()
    entry = _log(client, project["id"], employee["id"], "1", task_id=task["id"])
    assert Decimal(entry["hourly_rate"]) == Decimal("90")
    assert entry["task_name"] == "Trabajo caro"


def test_manual_rate_beats_the_hierarchy(client, admin):
    project = _project(client, "TIME-MANUAL", hourly_rate="60.00")
    employee = _employee(client, "Imputador Manual")
    task = client.post(f"/api/projects/{project['id']}/tasks", json={
        "name": "Con tarifa propia", "hourly_rate": "90.00",
    }).json()

    entry = _log(client, project["id"], employee["id"], "1",
                 task_id=task["id"], hourly_rate="200.00")
    assert Decimal(entry["hourly_rate"]) == Decimal("200")
    assert Decimal(entry["manual_hourly_rate"]) == Decimal("200")
    assert entry["rate_source"] == "manual"


def test_manual_rate_survives_a_save_that_omits_it(client, admin):
    """The weekly grid saves a cell without sending a price; that must not wipe
    a rate somebody typed by hand."""
    project = _project(client, "TIME-KEEP", hourly_rate="60.00")
    employee = _employee(client, "Imputador Conserva")
    entry = _log(client, project["id"], employee["id"], "1", hourly_rate="150.00")

    grid_save = client.put(f"/api/projects/time/entries/{entry['id']}", json={
        "project_id": project["id"], "employee_id": employee["id"],
        "entry_date": "2070-03-02", "hours": "3", "billable": True,
    })
    assert grid_save.status_code == 200, grid_save.text
    assert Decimal(grid_save.json()["hourly_rate"]) == Decimal("150")
    assert grid_save.json()["minutes"] == 180

    # Sending it explicitly as null goes back to inheriting from the project
    cleared = client.put(f"/api/projects/time/entries/{entry['id']}", json={
        "project_id": project["id"], "employee_id": employee["id"],
        "entry_date": "2070-03-02", "hours": "3", "billable": True,
        "hourly_rate": None,
    })
    assert cleared.status_code == 200, cleared.text
    assert Decimal(cleared.json()["hourly_rate"]) == Decimal("60")
    assert cleared.json()["manual_hourly_rate"] is None
    assert cleared.json()["rate_source"] == "inherited"


def test_manual_rate_is_what_gets_billed(client, admin):
    contact = client.post("/api/contacts", json={
        "legal_name": "Cliente Tarifa Manual SL", "kind": "customer",
    }).json()
    project = _project(client, "TIME-MANUAL-BILL", hourly_rate="60.00",
                       contact_id=contact["id"])
    employee = _employee(client, "Imputador Factura Manual")
    entry = _log(client, project["id"], employee["id"], "2", hourly_rate="250.00")
    client.post("/api/projects/time/entries/approve", json={"entry_ids": [entry["id"]]})

    preview = client.post(f"/api/projects/{project['id']}/billing/preview",
                          json={"group_by": "single"}).json()
    assert Decimal(preview["subtotal"]) == Decimal("500")   # 2 h x 250, no 2 x 60


def test_project_without_rate_leaves_it_unresolved(client, admin):
    project = _project(client, "TIME-NORATE", hourly_rate=None)
    employee = _employee(client, "Imputador Sin Tarifa")
    entry = _log(client, project["id"], employee["id"], "2")
    assert entry["hourly_rate"] is None


def test_hourly_cost_derives_from_gross_plus_employer_cass(client, admin):
    project = _project(client, "TIME-COST")
    employee = _employee(client, "Imputador Coste")  # 3000 gross, 15.5% employer CASS

    entry = _log(client, project["id"], employee["id"], "1")
    # 3000 * 12 * 1.155 / 1760 annual hours
    assert Decimal(entry["hourly_cost"]) == Decimal("23.625")

    # An explicit cost on the employee overrides the formula
    override = _employee(client, "Imputador Coste Fijo", hourly_cost="40.00")
    entry = _log(client, project["id"], override["id"], "1")
    assert Decimal(entry["hourly_cost"]) == Decimal("40")

    # And the project member rate overrides even that
    client.post(f"/api/projects/{project['id']}/members", json={
        "employee_id": override["id"], "hourly_cost": "12.50",
    })
    entry = _log(client, project["id"], override["id"], "1")
    assert Decimal(entry["hourly_cost"]) == Decimal("12.5")


def test_approval_freezes_the_snapshots(client, admin):
    project = _project(client, "TIME-FREEZE", hourly_rate="60.00")
    employee = _employee(client, "Imputador Congelado")
    entry = _log(client, project["id"], employee["id"], "3")

    approved = client.post("/api/projects/time/entries/approve",
                           json={"entry_ids": [entry["id"]]})
    assert approved.status_code == 200, approved.text
    assert approved.json()[0]["status"] == "approved"
    frozen_rate = Decimal(approved.json()[0]["hourly_rate"])
    frozen_cost = Decimal(approved.json()[0]["hourly_cost"])

    # Raise the salary and the project rate afterwards
    client.put(f"/api/payroll/employees/{employee['id']}", json={
        "name": employee["name"], "gross_monthly": "9000.00",
    })
    client.put(f"/api/projects/{project['id']}", json={
        "name": project["name"], "code": "TIME-FREEZE", "hourly_rate": "200.00",
        "billing_mode": "hourly", "status": "active", "currency": "EUR",
    })

    listed = client.get(f"/api/projects/{project['id']}/time-entries").json()
    still = next(e for e in listed if e["id"] == entry["id"])
    assert Decimal(still["hourly_rate"]) == frozen_rate == Decimal("60")
    assert Decimal(still["hourly_cost"]) == frozen_cost

    # Re-approving something already approved is a conflict, not a silent no-op
    again = client.post("/api/projects/time/entries/approve",
                        json={"entry_ids": [entry["id"]]})
    assert again.status_code == 409, again.text


def test_draft_entries_track_the_current_rate(client, admin):
    project = _project(client, "TIME-DRAFT", hourly_rate="50.00")
    employee = _employee(client, "Imputador Borrador")
    entry = _log(client, project["id"], employee["id"], "1")
    assert Decimal(entry["hourly_rate"]) == Decimal("50")

    client.put(f"/api/projects/{project['id']}", json={
        "name": project["name"], "code": "TIME-DRAFT", "hourly_rate": "70.00",
        "billing_mode": "hourly", "status": "active", "currency": "EUR",
    })
    updated = client.put(f"/api/projects/time/entries/{entry['id']}", json={
        "project_id": project["id"], "employee_id": employee["id"],
        "entry_date": "2070-03-03", "hours": "2", "billable": True,
    })
    assert updated.status_code == 200, updated.text
    assert Decimal(updated.json()["hourly_rate"]) == Decimal("70")
    assert updated.json()["minutes"] == 120


def test_listing_filters_by_date_project_and_status(client, admin):
    project = _project(client, "TIME-FILTER")
    other = _project(client, "TIME-FILTER-2")
    employee = _employee(client, "Imputador Filtros")

    _log(client, project["id"], employee["id"], "1", entry_date="2071-01-10")
    _log(client, project["id"], employee["id"], "2", entry_date="2071-02-10")
    _log(client, other["id"], employee["id"], "3", entry_date="2071-01-10")

    january = client.get(
        "/api/projects/time/entries"
        f"?project_id={project['id']}&date_from=2071-01-01&date_to=2071-01-31"
    ).json()
    assert len(january) == 1
    assert january[0]["minutes"] == 60

    both = client.get(
        f"/api/projects/time/entries?employee_id={employee['id']}"
        "&date_from=2071-01-01&date_to=2071-12-31"
    ).json()
    assert len(both) == 3

    drafts = client.get(
        f"/api/projects/time/entries?project_id={other['id']}&status=approved"
    ).json()
    assert drafts == []


def test_timer_start_stop_and_single_running_guard(client, admin):
    project = _project(client, "TIME-TIMER")
    # The timer works off the employee linked to the logged-in user
    employee = _linked_employee(client, admin)

    assert client.get("/api/projects/timer/current").json() is None

    started = client.post("/api/projects/timer/start", json={"project_id": project["id"]})
    assert started.status_code == 201, started.text
    assert started.json()["status"] == "running"
    assert started.json()["started_at"] is not None
    assert started.json()["employee_id"] == employee["id"]

    current = client.get("/api/projects/timer/current").json()
    assert current["id"] == started.json()["id"]

    duplicate = client.post("/api/projects/timer/start", json={"project_id": project["id"]})
    assert duplicate.status_code == 409, duplicate.text

    stopped = client.post("/api/projects/timer/stop")
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["status"] == "draft"
    assert stopped.json()["started_at"] is None
    # Anything under a minute still counts as one
    assert stopped.json()["minutes"] == 1

    assert client.get("/api/projects/timer/current").json() is None
    assert client.post("/api/projects/timer/stop").status_code == 422


def test_one_user_maps_to_one_employee(client, admin):
    _linked_employee(client, admin)
    dup = client.post("/api/payroll/employees", json={
        "name": "Otro con el mismo usuario", "user_id": admin["id"],
    })
    assert dup.status_code == 409, dup.text


def test_entry_without_employee_uses_the_linked_one(client, admin):
    project = _project(client, "TIME-ME")
    employee = _linked_employee(client, admin)

    me = client.get("/api/projects/time/me").json()
    assert me["employee_id"] == employee["id"]

    created = client.post("/api/projects/time/entries", json={
        "project_id": project["id"], "entry_date": "2070-03-05", "hours": "4",
    })
    assert created.status_code == 201, created.text
    assert created.json()["employee_id"] == employee["id"]


def test_deleting_an_entry(client, admin):
    project = _project(client, "TIME-DEL")
    employee = _employee(client, "Imputador Borrado")
    entry = _log(client, project["id"], employee["id"], "1")

    assert client.delete(f"/api/projects/time/entries/{entry['id']}").status_code == 204
    remaining = client.get(f"/api/projects/{project['id']}/time-entries").json()
    assert remaining == []
