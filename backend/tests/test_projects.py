"""Projects: CRUD, kanban stages/tasks and the assigned team.

The suite shares one database, so everything here uses dedicated codes
(PRJ-TEST-*) and its own contact/employee instead of the seeded fixtures.
"""

import uuid
from decimal import Decimal


def _contact(client) -> dict:
    created = client.post("/api/contacts", json={
        "legal_name": "Cliente Proyectos SL", "kind": "customer",
    })
    assert created.status_code == 201, created.text
    return created.json()


def _employee(client) -> dict:
    created = client.post("/api/payroll/employees", json={
        "name": "Empleado Proyectos", "gross_monthly": "3000.00",
    })
    assert created.status_code == 201, created.text
    return created.json()


def _project(client, **overrides) -> dict:
    body = {"name": "Proyecto de prueba", "billing_mode": "hourly", "hourly_rate": "60.00"}
    body.update(overrides)
    created = client.post("/api/projects", json=body)
    assert created.status_code == 201, created.text
    return created.json()


def test_project_crud_and_default_stages(client, admin):
    contact = _contact(client)
    project = _project(client, code="PRJ-TEST-1", contact_id=contact["id"],
                       budget_hours="100.00", budget_amount="6000.00")

    assert project["status"] == "active"
    assert project["contact_name"] == "Cliente Proyectos SL"
    # A new project is usable as a board straight away
    assert [s["name"] for s in project["stages"]] == ["Pendiente", "En curso", "Hecho"]
    assert [s["is_done"] for s in project["stages"]] == [False, False, True]
    assert project["members"] == []

    fetched = client.get(f"/api/projects/{project['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["budget_hours"] == "100.00"

    updated = client.put(f"/api/projects/{project['id']}", json={
        "name": "Proyecto renombrado", "code": "PRJ-TEST-1",
        "contact_id": contact["id"], "billing_mode": "fixed_price",
        "status": "active", "currency": "EUR",
    })
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "Proyecto renombrado"
    assert updated.json()["billing_mode"] == "fixed_price"

    listing = client.get("/api/projects").json()
    row = next(p for p in listing if p["id"] == project["id"])
    assert row["contact_name"] == "Cliente Proyectos SL"
    assert row["hours_logged"] == "0.00"
    assert row["open_tasks"] == 0


def test_project_code_unique(client, admin):
    _project(client, code="PRJ-TEST-DUP")
    dup = client.post("/api/projects", json={"name": "Otro", "code": "PRJ-TEST-DUP"})
    assert dup.status_code == 409, dup.text


def test_project_unknown_contact_is_404(client, admin):
    missing = client.post("/api/projects", json={
        "name": "Sin cliente", "contact_id": str(uuid.uuid4()),
    })
    assert missing.status_code == 404, missing.text


def test_completed_project_stamps_and_clears_completed_at(client, admin):
    project = _project(client, code="PRJ-TEST-DONE")
    done = client.put(f"/api/projects/{project['id']}", json={
        "name": project["name"], "code": "PRJ-TEST-DONE", "status": "completed",
        "billing_mode": "hourly", "currency": "EUR",
    })
    assert done.status_code == 200, done.text
    assert done.json()["completed_at"] is not None

    reopened = client.put(f"/api/projects/{project['id']}", json={
        "name": project["name"], "code": "PRJ-TEST-DONE", "status": "active",
        "billing_mode": "hourly", "currency": "EUR",
    })
    assert reopened.json()["completed_at"] is None


def test_archive_and_reactivate(client, admin):
    project = _project(client, code="PRJ-TEST-ARCH")
    assert client.post(f"/api/projects/{project['id']}/archive").status_code == 200

    # Archived projects drop out of the default listing but not of the filter
    listing = client.get("/api/projects").json()
    assert all(p["id"] != project["id"] for p in listing)
    archived = client.get("/api/projects?status=archived").json()
    assert any(p["id"] == project["id"] for p in archived)

    assert client.post(f"/api/projects/{project['id']}/reactivate").status_code == 200
    listing = client.get("/api/projects").json()
    assert any(p["id"] == project["id"] for p in listing)


def test_task_lands_on_first_stage_and_done_stamps_completion(client, admin):
    project = _project(client, code="PRJ-TEST-KANBAN")
    pending, in_progress, done = project["stages"]

    created = client.post(f"/api/projects/{project['id']}/tasks", json={
        "name": "Analisis inicial", "estimate_hours": "8.00",
    })
    assert created.status_code == 201, created.text
    task = created.json()
    assert task["stage_id"] == pending["id"]   # defaults to the first column
    assert task["completed_at"] is None

    moved = client.post(f"/api/projects/{project['id']}/tasks/{task['id']}/move",
                        json={"stage_id": in_progress["id"], "position": 0})
    assert moved.status_code == 200, moved.text
    assert moved.json()["completed_at"] is None

    finished = client.post(f"/api/projects/{project['id']}/tasks/{task['id']}/move",
                           json={"stage_id": done["id"], "position": 0})
    assert finished.json()["completed_at"] is not None

    # Dragging it back out of the done column reopens it
    back = client.post(f"/api/projects/{project['id']}/tasks/{task['id']}/move",
                       json={"stage_id": pending["id"], "position": 0})
    assert back.json()["completed_at"] is None


def test_task_assignee_must_exist(client, admin):
    project = _project(client, code="PRJ-TEST-ASSIGN")
    employee = _employee(client)

    ok = client.post(f"/api/projects/{project['id']}/tasks", json={
        "name": "Con responsable", "assignee_employee_id": employee["id"],
    })
    assert ok.status_code == 201, ok.text

    bad = client.post(f"/api/projects/{project['id']}/tasks", json={
        "name": "Responsable inventado", "assignee_employee_id": str(uuid.uuid4()),
    })
    assert bad.status_code == 404, bad.text


def test_stage_crud_reorder_and_delete_guard(client, admin):
    project = _project(client, code="PRJ-TEST-STAGES")
    pending = project["stages"][0]

    extra = client.post(f"/api/projects/{project['id']}/stages", json={
        "name": "Revision", "is_done": False,
    })
    assert extra.status_code == 201, extra.text
    assert extra.json()["position"] == 3

    stage_ids = [s["id"] for s in project["stages"]] + [extra.json()["id"]]
    reordered = client.post(f"/api/projects/{project['id']}/stages/reorder",
                            json={"stage_ids": list(reversed(stage_ids))})
    assert reordered.status_code == 200, reordered.text
    assert [s["id"] for s in reordered.json()] == list(reversed(stage_ids))

    # A partial reorder would silently leave columns without a position
    partial = client.post(f"/api/projects/{project['id']}/stages/reorder",
                          json={"stage_ids": stage_ids[:2]})
    assert partial.status_code == 422, partial.text

    client.post(f"/api/projects/{project['id']}/tasks",
                json={"name": "Ocupa la columna", "stage_id": pending["id"]})
    blocked = client.delete(f"/api/projects/{project['id']}/stages/{pending['id']}")
    assert blocked.status_code == 409, blocked.text

    empty = client.delete(f"/api/projects/{project['id']}/stages/{extra.json()['id']}")
    assert empty.status_code == 204, empty.text


def test_flipping_stage_to_done_completes_its_tasks(client, admin):
    project = _project(client, code="PRJ-TEST-FLIP")
    in_progress = project["stages"][1]
    task = client.post(f"/api/projects/{project['id']}/tasks", json={
        "name": "En curso", "stage_id": in_progress["id"],
    }).json()
    assert task["completed_at"] is None

    flipped = client.put(f"/api/projects/{project['id']}/stages/{in_progress['id']}",
                         json={"name": "En curso", "is_done": True})
    assert flipped.status_code == 200, flipped.text

    tasks = client.get(f"/api/projects/{project['id']}/tasks").json()
    assert next(t for t in tasks if t["id"] == task["id"])["completed_at"] is not None


def test_members_crud_and_duplicate_guard(client, admin):
    project = _project(client, code="PRJ-TEST-TEAM")
    employee = _employee(client)

    added = client.post(f"/api/projects/{project['id']}/members", json={
        "employee_id": employee["id"], "role": "Consultor", "hourly_rate": "75.00",
    })
    assert added.status_code == 201, added.text
    member = added.json()
    assert member["employee_name"] == "Empleado Proyectos"

    dup = client.post(f"/api/projects/{project['id']}/members",
                      json={"employee_id": employee["id"]})
    assert dup.status_code == 409, dup.text

    updated = client.put(f"/api/projects/{project['id']}/members/{member['id']}", json={
        "employee_id": employee["id"], "role": "Lead", "hourly_rate": "90.00",
        "hourly_cost": "30.00",
    })
    assert updated.status_code == 200, updated.text
    assert Decimal(updated.json()["hourly_rate"]) == Decimal("90")

    detail = client.get(f"/api/projects/{project['id']}").json()
    assert len(detail["members"]) == 1

    assert client.delete(
        f"/api/projects/{project['id']}/members/{member['id']}"
    ).status_code == 204
    assert client.get(f"/api/projects/{project['id']}").json()["members"] == []


def test_delete_project_removes_its_board(client, admin):
    project = _project(client, code="PRJ-TEST-DEL")
    client.post(f"/api/projects/{project['id']}/tasks", json={"name": "Tarea suelta"})

    assert client.delete(f"/api/projects/{project['id']}").status_code == 204
    assert client.get(f"/api/projects/{project['id']}").status_code == 404
