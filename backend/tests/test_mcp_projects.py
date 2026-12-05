"""MCP tools for the projects module: reads, writes and the scope gate.

Fiscal year 2090 and its own number series, so the shared database is not
disturbed: 2071 and 2085 already belong to the other MCP files.
"""

import json
import os
import uuid

import pytest

DEV_TOKEN = "test-mcp-dev-token-please-do-not-use-in-prod"
os.environ["CUBEBOOKS_MCP_DEV_TOKEN"] = DEV_TOKEN

MCP_URL = "/api/mcp"
AUTH = {"Authorization": f"Bearer {DEV_TOKEN}"}
YEAR = 2090


def _call(client, name, arguments=None):
    """Parsed payload of a tool call.

    The payload travels as a JSON *string* inside content[0].text, so walking
    the JSON-RPC envelope never reaches the tool's own keys.
    """
    response = client.post(
        MCP_URL,
        json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        },
        headers=AUTH,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert "error" not in body, body["error"]
    result = body["result"]
    assert not result.get("isError"), result["content"][0]["text"]
    return json.loads(result["content"][0]["text"])


def _call_raw(client, name, arguments=None):
    """Same, but for calls expected to fail: returns (isError, text)."""
    response = client.post(
        MCP_URL,
        json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        },
        headers=AUTH,
    )
    result = response.json()["result"]
    return result.get("isError", False), result["content"][0]["text"]


@pytest.fixture(scope="module")
def fixtures(client, admin):
    """A billable project with an employee and approved hours, built by REST."""
    contact = client.post("/api/contacts", json={
        "legal_name": f"Cliente MCP Proyectos {YEAR}", "kind": "customer",
    }).json()
    employee = client.post("/api/payroll/employees", json={
        "name": f"Empleado MCP Proyectos {YEAR}", "gross_monthly": "3000.00",
    }).json()
    # Deactivated straight away: a payroll run makes one payslip per *active*
    # employee and test_payroll asserts those counts against the shared
    # database, so any file that leaves a new active employee behind breaks it.
    # Time tracking does not care about the flag.
    client.post(f"/api/payroll/employees/{employee['id']}/deactivate")
    project = client.post("/api/projects", json={
        "name": f"Proyecto MCP {YEAR}", "code": f"MCP-PRJ-{YEAR}",
        "contact_id": contact["id"], "hourly_rate": "80.00",
        "budget_hours": "50.00",
    }).json()
    task = client.post(f"/api/projects/{project['id']}/tasks", json={
        "name": "Tarea MCP", "hourly_rate": "120.00",
    }).json()
    return {"contact": contact, "employee": employee, "project": project, "task": task}


# --- Read ------------------------------------------------------------------


def test_projects_list_matches_the_rest_endpoint(client, admin, fixtures):
    rest = client.get("/api/projects").json()
    payload = _call(client, "cubebooks_projects_list")
    assert payload["total"] == len(rest)
    row = next(p for p in payload["items"] if p["id"] == fixtures["project"]["id"])
    assert row["contact_name"] == f"Cliente MCP Proyectos {YEAR}"
    # The shaping must not smuggle fields the allowlist never named
    assert set(row) <= set(
        "id code name contact_name status billing_mode currency hourly_rate "
        "budget_amount budget_hours start_date due_date hours_logged open_tasks".split()
    )


def test_project_get_brings_the_board_and_the_team(client, admin, fixtures):
    payload = _call(client, "cubebooks_project_get", {
        "project_id": fixtures["project"]["id"], "include_tasks": True,
    })
    assert payload["name"] == f"Proyecto MCP {YEAR}"
    assert [s["name"] for s in payload["stages"]] == ["Pendiente", "En curso", "Hecho"]
    assert any(t["name"] == "Tarea MCP" for t in payload["tasks"])
    # Tasks are opt-in: a big board should not ride along on every call
    lean = _call(client, "cubebooks_project_get", {"project_id": fixtures["project"]["id"]})
    assert "tasks" not in lean


def test_an_unknown_project_is_a_clean_not_found(client, admin):
    is_error, text = _call_raw(
        client, "cubebooks_project_get", {"project_id": str(uuid.uuid4())}
    )
    assert is_error
    assert "error interno" not in text


# --- Write -----------------------------------------------------------------


def test_log_approve_and_bill_hours_end_to_end(client, admin, fixtures):
    project_id = fixtures["project"]["id"]
    employee_id = fixtures["employee"]["id"]

    inherited = _call(client, "cubebooks_project_time_log", {
        "project_id": project_id, "employee_id": employee_id,
        "entry_date": f"{YEAR}-03-01", "hours": 3, "description": "Analisis",
    })
    assert inherited["status"] == "draft"
    assert float(inherited["hourly_rate"]) == 80.0     # from the project
    assert inherited["rate_source"] == "inherited"

    on_task = _call(client, "cubebooks_project_time_log", {
        "project_id": project_id, "employee_id": employee_id,
        "task_id": fixtures["task"]["id"],
        "entry_date": f"{YEAR}-03-02", "hours": 2,
    })
    assert float(on_task["hourly_rate"]) == 120.0      # the task overrides

    manual = _call(client, "cubebooks_project_time_log", {
        "project_id": project_id, "employee_id": employee_id,
        "entry_date": f"{YEAR}-03-03", "hours": 1, "hourly_rate": 250,
    })
    assert float(manual["hourly_rate"]) == 250.0
    assert manual["rate_source"] == "manual"

    entry_ids = [inherited["id"], on_task["id"], manual["id"]]

    # Nothing is billable until it is approved
    before = _call(client, "cubebooks_project_billable", {"project_id": project_id})
    assert before["lines"] == []

    approved = _call(client, "cubebooks_project_time_approve", {"entry_ids": entry_ids})
    assert approved["approved"] == 3
    assert {e["status"] for e in approved["items"]} == {"approved"}

    preview = _call(client, "cubebooks_project_billable", {
        "project_id": project_id, "group_by": "single",
    })
    # 3*80 + 2*120 + 1*250 = 730
    assert float(preview["subtotal"]) == 730.0
    assert preview["unbillable"] == []

    # Previewing writes nothing: the same numbers a second time
    assert float(_call(client, "cubebooks_project_billable", {
        "project_id": project_id, "group_by": "single",
    })["subtotal"]) == 730.0

    invoice = _call(client, "cubebooks_project_invoice_hours", {
        "project_id": project_id, "group_by": "single",
    })
    assert invoice["status"] == "draft"
    assert float(invoice["subtotal"]) == 730.0
    assert invoice["project_id"] == project_id

    entries = _call(client, "cubebooks_project_time_entries", {
        "project_id": project_id, "status": "invoiced",
    })
    assert entries["total"] == 3
    assert float(entries["sum_hours"]) == 6.0

    # And there is nothing left to bill
    assert _call(client, "cubebooks_project_billable", {"project_id": project_id})["lines"] == []


def test_approving_something_twice_is_refused(client, admin, fixtures):
    entry = _call(client, "cubebooks_project_time_log", {
        "project_id": fixtures["project"]["id"],
        "employee_id": fixtures["employee"]["id"],
        "entry_date": f"{YEAR}-04-01", "hours": 1,
    })
    assert _call(client, "cubebooks_project_time_approve",
                 {"entry_ids": [entry["id"]]})["approved"] == 1
    is_error, text = _call_raw(
        client, "cubebooks_project_time_approve", {"entry_ids": [entry["id"]]}
    )
    assert is_error
    assert "error interno" not in text


def test_time_update_changes_only_what_is_sent(client, admin, fixtures):
    project_id = fixtures["project"]["id"]
    entry = _call(client, "cubebooks_project_time_log", {
        "project_id": project_id, "employee_id": fixtures["employee"]["id"],
        "entry_date": f"{YEAR}-05-01", "hours": 1.5, "description": "Borrador",
    })
    assert float(entry["hourly_rate"]) == 80.0

    updated = _call(client, "cubebooks_project_time_update", {
        "entry_id": entry["id"], "description": "Texto nuevo",
        "task_id": fixtures["task"]["id"],
    })
    assert updated["description"] == "Texto nuevo"
    assert updated["task_name"] == "Tarea MCP"
    # A draft follows the price of the task it now hangs from
    assert float(updated["hourly_rate"]) == 120.0
    # What was not sent is carried over untouched
    assert updated["entry_date"] == f"{YEAR}-05-01"
    assert float(updated["hours"]) == 1.5
    assert updated["billable"] is True
    assert updated["status"] == "draft"

    # An explicit null clears; it is not the same as leaving the field out
    cleared = _call(client, "cubebooks_project_time_update", {
        "entry_id": entry["id"], "task_id": None, "description": None,
    })
    assert cleared["task_id"] is None
    assert cleared["description"] is None
    assert float(cleared["hourly_rate"]) == 80.0


def test_time_update_keeps_a_manual_rate_it_was_not_asked_to_touch(client, admin, fixtures):
    entry = _call(client, "cubebooks_project_time_log", {
        "project_id": fixtures["project"]["id"], "employee_id": fixtures["employee"]["id"],
        "entry_date": f"{YEAR}-05-02", "hours": 1, "hourly_rate": 250,
    })
    updated = _call(client, "cubebooks_project_time_update", {
        "entry_id": entry["id"], "description": "Solo cambia el texto",
        "task_id": fixtures["task"]["id"],
    })
    # The task charges 120, but the typed-in price still wins
    assert float(updated["hourly_rate"]) == 250.0
    assert updated["rate_source"] == "manual"


def test_time_update_refuses_an_empty_string_as_a_task(client, admin, fixtures):
    entry = _call(client, "cubebooks_project_time_log", {
        "project_id": fixtures["project"]["id"], "employee_id": fixtures["employee"]["id"],
        "entry_date": f"{YEAR}-05-03", "hours": 1, "task_id": fixtures["task"]["id"],
    })
    is_error, _text = _call_raw(client, "cubebooks_project_time_update", {
        "entry_id": entry["id"], "task_id": "",
    })
    assert is_error
    rows = _call(client, "cubebooks_project_time_entries", {
        "project_id": fixtures["project"]["id"],
        "date_from": f"{YEAR}-05-03", "date_to": f"{YEAR}-05-03",
    })["items"]
    assert [r["task_id"] for r in rows if r["id"] == entry["id"]] == [fixtures["task"]["id"]]


def test_time_update_on_an_approved_entry_keeps_the_frozen_rate(client, admin, fixtures):
    entry = _call(client, "cubebooks_project_time_log", {
        "project_id": fixtures["project"]["id"], "employee_id": fixtures["employee"]["id"],
        "entry_date": f"{YEAR}-06-01", "hours": 1,
    })
    _call(client, "cubebooks_project_time_approve", {"entry_ids": [entry["id"]]})

    updated = _call(client, "cubebooks_project_time_update", {
        "entry_id": entry["id"], "description": "Aprobada", "task_id": fixtures["task"]["id"],
    })
    assert updated["status"] == "approved"
    assert updated["description"] == "Aprobada"
    assert updated["task_name"] == "Tarea MCP"
    # The task charges 120, but an approved entry keeps the price it froze
    assert float(updated["hourly_rate"]) == 80.0

    # And a new price is refused outright instead of being stored unused
    is_error, text = _call_raw(client, "cubebooks_project_time_update", {
        "entry_id": entry["id"], "hourly_rate": 200,
    })
    assert is_error
    assert "congelada" in text


def test_time_update_refuses_an_absurd_number_of_hours(client, admin, fixtures):
    entry = _call(client, "cubebooks_project_time_log", {
        "project_id": fixtures["project"]["id"], "employee_id": fixtures["employee"]["id"],
        "entry_date": f"{YEAR}-06-02", "hours": 1,
    })
    is_error, text = _call_raw(client, "cubebooks_project_time_update", {
        "entry_id": entry["id"], "hours": 1e30,
    })
    assert is_error
    assert "error interno" not in text


def test_invoiced_hours_cannot_be_edited(client, admin, fixtures):
    # A project of its own, so billing it leaves the shared fixture's numbers alone
    other = client.post("/api/projects", json={
        "name": f"Proyecto MCP facturado {YEAR}", "code": f"MCP-PRJ-INV-{YEAR}",
        "contact_id": fixtures["contact"]["id"], "hourly_rate": "50.00",
    }).json()
    entry = _call(client, "cubebooks_project_time_log", {
        "project_id": other["id"], "employee_id": fixtures["employee"]["id"],
        "entry_date": f"{YEAR}-07-01", "hours": 2,
    })
    _call(client, "cubebooks_project_time_approve", {"entry_ids": [entry["id"]]})
    _call(client, "cubebooks_project_invoice_hours", {"project_id": other["id"]})

    is_error, text = _call_raw(client, "cubebooks_project_time_update", {
        "entry_id": entry["id"], "description": "Demasiado tarde",
    })
    assert is_error
    assert "facturadas" in text


def test_task_upsert_creates_then_edits_partially(client, admin, fixtures):
    project_id = fixtures["project"]["id"]
    stages = {
        s["name"]: s["id"]
        for s in _call(client, "cubebooks_project_get", {"project_id": project_id})["stages"]
    }

    created = _call(client, "cubebooks_project_task_upsert", {
        "project_id": project_id, "name": "Tarea creada por MCP",
        "description": "Inicial", "hourly_rate": 95, "estimate_hours": 6,
        "due_date": f"{YEAR}-09-30", "billable": False,
    })
    assert created["stage_id"] == stages["Pendiente"]   # no stage: the first column
    assert created["completed_at"] is None
    assert float(created["hourly_rate"]) == 95.0

    edited = _call(client, "cubebooks_project_task_upsert", {
        "project_id": project_id, "task_id": created["id"], "description": "Cambiada",
    })
    assert edited["description"] == "Cambiada"
    # The rest survives: the REST twin is a full replace and would have wiped it
    assert edited["name"] == "Tarea creada por MCP"
    assert float(edited["hourly_rate"]) == 95.0
    assert float(edited["estimate_hours"]) == 6.0
    assert edited["due_date"] == f"{YEAR}-09-30"
    assert edited["billable"] is False
    assert edited["stage_id"] == stages["Pendiente"]

    done = _call(client, "cubebooks_project_task_upsert", {
        "project_id": project_id, "task_id": created["id"], "stage_id": stages["Hecho"],
    })
    assert done["completed_at"] is not None

    cleared = _call(client, "cubebooks_project_task_upsert", {
        "project_id": project_id, "task_id": created["id"], "hourly_rate": None,
    })
    assert cleared["hourly_rate"] is None
    assert cleared["stage_id"] == stages["Hecho"]
    # Same stamp, not a fresh one: editing a done task does not re-complete it
    assert cleared["completed_at"] == done["completed_at"]

    reopened = _call(client, "cubebooks_project_task_upsert", {
        "project_id": project_id, "task_id": created["id"], "stage_id": stages["En curso"],
    })
    assert reopened["completed_at"] is None


def test_task_upsert_will_not_take_a_task_off_the_board(client, admin, fixtures):
    """A task with no column is never drawn, so nobody could move it back."""
    project_id = fixtures["project"]["id"]
    task = _call(client, "cubebooks_project_task_upsert", {
        "project_id": project_id, "name": "Tarea que no se va del tablero",
    })
    is_error, text = _call_raw(client, "cubebooks_project_task_upsert", {
        "project_id": project_id, "task_id": task["id"], "stage_id": None,
    })
    assert is_error
    assert "columna" in text


def test_task_upsert_without_a_name_is_refused(client, admin, fixtures):
    for arguments in ({"description": "Sin nombre"}, {"name": "   "}):
        is_error, text = _call_raw(client, "cubebooks_project_task_upsert", {
            "project_id": fixtures["project"]["id"], **arguments,
        })
        assert is_error
        assert "nombre" in text


def test_profitability_and_overview_agree(client, admin, fixtures):
    project_id = fixtures["project"]["id"]
    detail = _call(client, "cubebooks_project_profitability", {"project_id": project_id})
    overview = _call(client, "cubebooks_projects_overview")
    row = next(r for r in overview["items"] if r["project_id"] == project_id)
    assert row["margin"] == detail["margin"]
    assert row["costs"]["total"] == detail["costs"]["total"]
    # Only a draft so far, so nothing counts as revenue yet
    assert float(detail["revenue"]["invoiced"]) == 0.0
    assert float(detail["revenue"]["draft_pending"]) > 0.0


# --- Gates -----------------------------------------------------------------


def test_project_tools_are_invisible_without_the_scope(client):
    """A tool the credential has no scope for must look non-existent, so the
    catalogue cannot be enumerated by probing names."""
    from app.db.models.users import UserRole
    from app.mcp.protocol import _resolve_tool, _visible_tools
    from app.mcp.registry import ToolContext

    ctx = ToolContext(
        request=None, db=None, current_user=None,
        organization_id=uuid.uuid4(), role=UserRole.admin,
        scopes=frozenset({"documents:read"}),
    )
    visible = {t.name for t in _visible_tools(ctx)}
    assert "cubebooks_projects_list" not in visible

    tool, err = _resolve_tool(ctx, "cubebooks_projects_list")
    assert tool is None
    assert "desconocida" in err["content"][0]["text"]


def test_the_edit_tools_are_gated_like_the_other_writes(client):
    """In-process calls skip require_role, so min_role is the only gate."""
    from app.db.models.users import UserRole
    from app.mcp.registry import get_tool

    for name in ("cubebooks_project_time_update", "cubebooks_project_task_upsert"):
        tool = get_tool(name)
        assert tool is not None, name
        assert tool.scope == "projects:write"
        assert not tool.read_only
        assert tool.min_role == UserRole.accountant


def test_the_write_scope_implies_the_read_one(client):
    """Granting only projects:write would let an assistant bill hours it cannot
    read back, which reads to the model as the write having failed."""
    from app.mcp.scopes import expand

    assert expand(["projects:write"]) == frozenset({"projects:write", "projects:read"})


def test_a_readonly_member_cannot_hold_the_project_write_scope(client):
    """The ceiling strips the write and leaves the read half it implies, so a
    read-only member cannot hand an assistant the ability to bill hours by
    ticking a box."""
    from app.db.models.users import UserRole
    from app.mcp.scopes import effective_scopes

    assert effective_scopes(["projects:write"], UserRole.readonly) == {"projects:read"}
    assert effective_scopes(["projects:write"], UserRole.accountant) == {
        "projects:write", "projects:read",
    }
