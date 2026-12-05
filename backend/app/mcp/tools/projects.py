"""Projects: work, hours and margins (read surface plus five writes).

The module has 44 endpoints; this exposes eleven. The board chores — stages,
members, milestones, moving cards — are things a human does in the panel, and a
tool for each would bury the ones that matter under noise the model has to read
on every call. What is here is what an assistant is actually asked: how a
project is doing, where the hours went, what is left to bill, and billing it.
Tasks are the exception to the board rule: hours are charged against them, so
fixing an entry's description or task means being able to name the task first.
"""

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from app.core.errors import InvalidStateError, NotFoundError
from app.db.models.projects import ProjectStatus, TimeEntry, TimeEntryStatus
from app.db.models.users import UserRole
from app.mcp.registry import ToolContext, ToolResult, as_dict, register
from app.mcp.shaping import project, truncation_note
from app.modules.projects.billing import BillingInvoiceIn, BillingSelectionIn
from app.modules.projects.billing import invoice_hours as _invoice_hours
from app.modules.projects.billing import preview_billing as _preview_billing
from app.modules.projects.reports import project_profitability as _profitability
from app.modules.projects.reports import projects_overview as _overview
from app.modules.projects.router import TaskIn
from app.modules.projects.router import create_task as _create_task
from app.modules.projects.router import get_project as _get_project
from app.modules.projects.router import list_projects as _list_projects
from app.modules.projects.router import list_tasks as _list_tasks
from app.modules.projects.router import update_task as _update_task
from app.modules.projects.service import load_task
from app.modules.projects.time import ApproveIn, TimeEntryIn
from app.modules.projects.time import approve_time_entries as _approve
from app.modules.projects.time import create_time_entry as _create_entry
from app.modules.projects.time import list_time_entries as _list_entries
from app.modules.projects.time import update_time_entry as _update_entry

# Allowlists. Money and hours only: nothing in this module touches an IBAN or a
# capability token, and it must stay that way as the models grow.
_PROJECT_LIST_FIELDS = (
    "id", "code", "name", "contact_name", "status", "billing_mode", "currency",
    "hourly_rate", "budget_amount", "budget_hours", "start_date", "due_date",
    "hours_logged", "open_tasks",
)

_PROJECT_FIELDS = (
    "id", "code", "name", "description", "contact_id", "contact_name", "status",
    "billing_mode", "currency", "hourly_rate", "budget_amount", "budget_hours",
    "start_date", "due_date", "completed_at", "notes",
)

_TASK_FIELDS = (
    "id", "name", "description", "stage_id", "assignee_employee_id",
    "estimate_hours", "due_date", "billable", "hourly_rate", "completed_at",
)

_TIME_ENTRY_FIELDS = (
    "id", "project_id", "project_name", "task_id", "task_name", "employee_id",
    "employee_name", "entry_date", "hours", "description", "billable", "status",
    "hourly_rate", "rate_source", "invoice_id",
)

_MEMBER_FIELDS = ("id", "employee_id", "employee_name", "role", "hourly_rate")

_STAGE_FIELDS = ("id", "name", "position", "is_done")

_DATE_SCHEMA = {"type": "string", "format": "date", "description": "AAAA-MM-DD"}
_UUID_SCHEMA = {"type": "string", "description": "UUID"}

# Ceilings below the column sizes (minutes INT, rates Numeric(15,4), estimates
# Numeric(10,2)), so an absurd number is refused by the schema instead of
# overflowing the database and surfacing as an internal error.
_MAX_ENTRY_HOURS = 1000
_MAX_RATE = 99_999_999_999
_MAX_ESTIMATE_HOURS = 99_999_999

# Default of the partial-update tools' optional arguments. The REST twins are
# PUTs that replace every field, so "not sent" has to stay distinguishable from
# an explicit null, which is how a caller clears a field.
_KEEP: Any = object()


def _dump(model: object) -> dict[str, Any]:
    """Pydantic out of a handler that never went through FastAPI's serializer."""
    return as_dict(model)


def _actor(ctx: ToolContext) -> Any:
    """The calling user, annotated with its role in the pinned organization.

    Tools call the module handlers in-process, so `get_current_user` never runs
    — and it is what normally stamps `org_role` on the user. The time-tracking
    handlers read that attribute to decide who may log hours for somebody else,
    and without it they raise AttributeError instead of answering. `ctx.role` is
    the same membership role, re-read live on every request.
    """
    ctx.current_user.org_role = ctx.role
    return ctx.current_user


# --- Read ------------------------------------------------------------------


@register(
    "cubebooks_projects_list",
    title="Listar proyectos",
    description=(
        "Proyectos con su cliente, estado, presupuesto y horas dedicadas. Es el punto de "
        "entrada: resuelve aquí el `project_id` antes de llamar a cualquier otra herramienta "
        "de proyectos. Por defecto oculta los archivados. Para saber si un proyecto sale "
        "rentable usa `cubebooks_project_profitability`, no estas cifras."
    ),
    scope="projects:read",
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Texto en el nombre o el código"},
            "status": {
                "type": "string",
                "enum": [s.value for s in ProjectStatus],
            },
            "contact_id": {**_UUID_SCHEMA, "description": "UUID del cliente"},
            "include_archived": {"type": "boolean", "default": False},
        },
        "additionalProperties": False,
    },
)
async def projects_list(
    ctx: ToolContext,
    query: str | None = None,
    status: str | None = None,
    contact_id: str | None = None,
    include_archived: bool = False,
) -> ToolResult:
    rows = await _list_projects(
        q=query,
        status=ProjectStatus(status) if status else None,
        contact_id=uuid.UUID(contact_id) if contact_id else None,
        include_archived=include_archived,
        _=ctx.current_user,
        db=ctx.db,
    )
    items = [project(_dump(row), _PROJECT_LIST_FIELDS) for row in rows]
    return ToolResult({"items": items, "total": len(items)})


@register(
    "cubebooks_project_get",
    title="Ver proyecto",
    description=(
        "Ficha de un proyecto: datos, columnas del tablero, equipo asignado con sus tarifas y, "
        "si lo pides, las tareas. Resuelve antes el `project_id` con `cubebooks_projects_list`."
    ),
    scope="projects:read",
    input_schema={
        "type": "object",
        "properties": {
            "project_id": _UUID_SCHEMA,
            "include_tasks": {
                "type": "boolean",
                "default": False,
                "description": "Añade las tareas; un tablero grande puede traer cientos",
            },
        },
        "required": ["project_id"],
        "additionalProperties": False,
    },
)
async def project_get(
    ctx: ToolContext, project_id: str, include_tasks: bool = False
) -> ToolResult:
    pid = uuid.UUID(project_id)
    detail = _dump(await _get_project(project_id=pid, _=ctx.current_user, db=ctx.db))
    payload: dict[str, Any] = project(detail, _PROJECT_FIELDS)
    payload["stages"] = [project(s, _STAGE_FIELDS) for s in detail.get("stages", [])]
    payload["members"] = [project(m, _MEMBER_FIELDS) for m in detail.get("members", [])]

    notes: list[str] = []
    if include_tasks:
        tasks = await _list_tasks(
            project_id=pid, stage_id=None, _=ctx.current_user, db=ctx.db
        )
        shaped = [project(_dump(t), _TASK_FIELDS) for t in tasks]
        payload["tasks"] = shaped[:100]
        note = truncation_note(len(payload["tasks"]), len(shaped), "tareas")
        if note:
            notes.append(note)
    return ToolResult(payload, notes=notes)


@register(
    "cubebooks_project_time_entries",
    title="Listar horas imputadas",
    description=(
        "Horas imputadas, filtrables por proyecto, persona, fechas y estado. El estado manda: "
        "sólo las `approved` se pueden facturar, las `draft` están sin aprobar y las `invoiced` "
        "ya se cobraron. `hourly_rate` es la tarifa congelada de esa imputación, no la actual "
        "del proyecto."
    ),
    scope="projects:read",
    input_schema={
        "type": "object",
        "properties": {
            "project_id": _UUID_SCHEMA,
            "employee_id": {**_UUID_SCHEMA, "description": "UUID del empleado"},
            "date_from": _DATE_SCHEMA,
            "date_to": _DATE_SCHEMA,
            "status": {"type": "string", "enum": [s.value for s in TimeEntryStatus]},
            "billable": {"type": "boolean"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
        },
        "additionalProperties": False,
    },
)
async def project_time_entries(
    ctx: ToolContext,
    project_id: str | None = None,
    employee_id: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    status: str | None = None,
    billable: bool | None = None,
    limit: int = 50,
) -> ToolResult:
    rows = await _list_entries(
        date_from=date.fromisoformat(date_from) if date_from else None,
        date_to=date.fromisoformat(date_to) if date_to else None,
        project_id=uuid.UUID(project_id) if project_id else None,
        employee_id=uuid.UUID(employee_id) if employee_id else None,
        status=TimeEntryStatus(status) if status else None,
        billable=billable,
        _=ctx.current_user,
        db=ctx.db,
    )
    shaped = [project(_dump(row), _TIME_ENTRY_FIELDS) for row in rows]
    items = shaped[:limit]
    total_hours = sum((Decimal(str(r.get("hours") or 0)) for r in shaped), Decimal("0"))
    note = truncation_note(len(items), len(shaped), "imputaciones")
    return ToolResult(
        {"items": items, "total": len(shaped), "sum_hours": str(total_hours)},
        notes=[note] if note else [],
    )


@register(
    "cubebooks_project_profitability",
    title="Rentabilidad de un proyecto",
    description=(
        "Margen de un proyecto: lo facturado (base, sin IGI) frente al coste de las horas y los "
        "gastos imputados. `margin_pct` es nulo cuando todavía no se ha facturado nada — eso es "
        "«indefinido», no cero. Mira `hours.without_cost`: si no es cero, esas horas no cuentan "
        "en el coste porque a esa persona le falta el sueldo o el coste por hora, y el margen "
        "está inflado."
    ),
    scope="projects:read",
    input_schema={
        "type": "object",
        "properties": {"project_id": _UUID_SCHEMA},
        "required": ["project_id"],
        "additionalProperties": False,
    },
)
async def project_profitability(ctx: ToolContext, project_id: str) -> ToolResult:
    data = await _profitability(
        project_id=uuid.UUID(project_id), _=ctx.current_user, db=ctx.db
    )
    return ToolResult(data)


@register(
    "cubebooks_projects_overview",
    title="Rentabilidad de todos los proyectos",
    description=(
        "Una fila por proyecto con facturado, coste y margen, más los totales. Responde «¿qué "
        "proyectos me están costando dinero?» de una sola llamada. Por defecto excluye los "
        "archivados."
    ),
    scope="projects:read",
    input_schema={
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": [s.value for s in ProjectStatus]},
        },
        "additionalProperties": False,
    },
)
async def projects_overview(ctx: ToolContext, status: str | None = None) -> ToolResult:
    data = await _overview(
        status=ProjectStatus(status) if status else None,
        date_from=None,
        date_to=None,
        _=ctx.current_user,
        db=ctx.db,
    )
    return ToolResult(data)


@register(
    "cubebooks_project_billable",
    title="Ver qué horas quedan por facturar",
    description=(
        "Previsualiza la factura que saldría de las horas aprobadas de un proyecto, agrupadas "
        "como pidas. NO escribe nada: para crear el borrador hay que llamar después a "
        "`cubebooks_project_invoice_hours`. Si `unbillable` no viene vacío, esas imputaciones no "
        "tienen tarifa y bloquean la facturación hasta que se les ponga una."
    ),
    scope="projects:read",
    input_schema={
        "type": "object",
        "properties": {
            "project_id": _UUID_SCHEMA,
            "group_by": {
                "type": "string",
                "enum": ["task", "employee", "single"],
                "default": "task",
                "description": "Una línea de factura por tarea, por persona, o una sola",
            },
            "date_to": {**_DATE_SCHEMA, "description": "Sólo horas hasta esta fecha"},
        },
        "required": ["project_id"],
        "additionalProperties": False,
    },
)
async def project_billable(
    ctx: ToolContext,
    project_id: str,
    group_by: str = "task",
    date_to: str | None = None,
) -> ToolResult:
    result = await _preview_billing(
        project_id=uuid.UUID(project_id),
        body=BillingSelectionIn(
            group_by=group_by,
            date_to=date.fromisoformat(date_to) if date_to else None,
        ),
        _=ctx.current_user,
        db=ctx.db,
    )
    return ToolResult(_dump(result))


# --- Write -----------------------------------------------------------------


@register(
    "cubebooks_project_time_log",
    title="Imputar horas",
    description=(
        "Imputa horas a un proyecto. Nacen en borrador: no son facturables hasta aprobarlas con "
        "`cubebooks_project_time_approve`. La tarifa se hereda de la tarea, del equipo o del "
        "proyecto; pásala sólo si esta imputación va a un precio distinto del habitual. Sin "
        "`employee_id` se imputan al empleado enlazado con el usuario de la credencial."
    ),
    scope="projects:write",
    read_only=False,
    min_role=UserRole.accountant,
    input_schema={
        "type": "object",
        "properties": {
            "project_id": _UUID_SCHEMA,
            "entry_date": _DATE_SCHEMA,
            "hours": {
                "type": "number", "minimum": 0, "maximum": _MAX_ENTRY_HOURS,
                "description": "Horas decimales: 1.5 = 1h30",
            },
            "task_id": {**_UUID_SCHEMA, "description": "UUID de la tarea, opcional"},
            "employee_id": {**_UUID_SCHEMA, "description": "UUID del empleado, opcional"},
            "description": {"type": "string"},
            "billable": {"type": "boolean", "default": True},
            "hourly_rate": {
                "type": "number",
                "minimum": 0,
                "maximum": _MAX_RATE,
                "description": "Tarifa sólo para esta imputación; omítela para heredarla",
            },
        },
        "required": ["project_id", "entry_date", "hours"],
        "additionalProperties": False,
    },
)
async def project_time_log(
    ctx: ToolContext,
    project_id: str,
    entry_date: str,
    hours: float,
    task_id: str | None = None,
    employee_id: str | None = None,
    description: str | None = None,
    billable: bool = True,
    hourly_rate: float | None = None,
) -> ToolResult:
    body = TimeEntryIn(
        project_id=uuid.UUID(project_id),
        task_id=uuid.UUID(task_id) if task_id else None,
        employee_id=uuid.UUID(employee_id) if employee_id else None,
        entry_date=date.fromisoformat(entry_date),
        hours=Decimal(str(hours)),
        description=description,
        billable=billable,
        # Omitted rather than None: sending None would clear an override, and on
        # a brand-new entry it must simply mean "inherit".
        **({"hourly_rate": Decimal(str(hourly_rate))} if hourly_rate is not None else {}),
    )
    entry = await _create_entry(body=body, user=_actor(ctx), db=ctx.db)
    return ToolResult(project(_dump(entry), _TIME_ENTRY_FIELDS))


@register(
    "cubebooks_project_time_update",
    title="Editar horas imputadas",
    description=(
        "Corrige una imputación que ya existe: descripción, tarea, fecha, horas, si es facturable "
        "o su tarifa. Sólo cambia lo que envíes; `null` en `description`, `task_id` u "
        "`hourly_rate` lo borra (sin tarifa propia vuelve a heredar la de la tarea, el equipo o "
        "el proyecto). Las facturadas no se pueden tocar. Una aprobada tiene la tarifa "
        "congelada: no admite `hourly_rate` y cambiar su tarea no cambia su precio, pero cambiar "
        "sus horas sí cambia lo que se facturará. Para imputar horas nuevas usa "
        "`cubebooks_project_time_log`."
    ),
    scope="projects:write",
    read_only=False,
    idempotent=True,
    min_role=UserRole.accountant,
    input_schema={
        "type": "object",
        "properties": {
            "entry_id": {**_UUID_SCHEMA, "description": "UUID de la imputación"},
            "description": {"type": ["string", "null"]},
            "task_id": {
                "type": ["string", "null"],
                "description": "UUID de una tarea del mismo proyecto; null la quita",
            },
            "entry_date": _DATE_SCHEMA,
            "hours": {
                "type": "number", "minimum": 0, "maximum": _MAX_ENTRY_HOURS,
                "description": "Horas decimales: 1.5 = 1h30",
            },
            "billable": {"type": "boolean"},
            "hourly_rate": {
                "type": ["number", "null"],
                "minimum": 0,
                "maximum": _MAX_RATE,
                "description": "Tarifa propia de esta imputación; null vuelve a heredarla",
            },
        },
        "required": ["entry_id"],
        "additionalProperties": False,
    },
)
async def project_time_update(
    ctx: ToolContext,
    entry_id: str,
    description: Any = _KEEP,
    task_id: Any = _KEEP,
    entry_date: Any = _KEEP,
    hours: Any = _KEEP,
    billable: Any = _KEEP,
    hourly_rate: Any = _KEEP,
) -> ToolResult:
    eid = uuid.UUID(entry_id)
    entry = await ctx.db.get(TimeEntry, eid)
    if entry is None:
        raise NotFoundError("Time entry not found")
    if hourly_rate is not _KEEP and entry.status == TimeEntryStatus.approved:
        # The handler would store the override but never apply it: an approved
        # entry's price is frozen and nothing turns it back into a draft. Saying
        # so beats answering as if the new price had taken.
        raise InvalidStateError(
            "Las horas aprobadas tienen la tarifa congelada; no se puede cambiar su precio"
        )
    # The REST handler is a full replace, so every field the caller left out is
    # carried over from the stored entry. The minutes round-trip exactly:
    # minutes/60 goes back through the handler's half-up rounding to the same
    # whole minute.
    fields: dict[str, Any] = {
        "project_id": entry.project_id,
        "employee_id": entry.employee_id,
        "task_id": (
            entry.task_id if task_id is _KEEP
            else None if task_id is None
            else uuid.UUID(task_id)
        ),
        "entry_date": entry.entry_date if entry_date is _KEEP else date.fromisoformat(entry_date),
        "hours": Decimal(entry.minutes) / 60 if hours is _KEEP else Decimal(str(hours)),
        "description": entry.description if description is _KEEP else description,
        "billable": entry.billable if billable is _KEEP else billable,
    }
    # The handler only touches the price override when the field is present,
    # so leaving it out of the model keeps whatever rate the entry had.
    if hourly_rate is not _KEEP:
        fields["hourly_rate"] = None if hourly_rate is None else Decimal(str(hourly_rate))
    updated = await _update_entry(
        entry_id=eid, body=TimeEntryIn(**fields), user=_actor(ctx), db=ctx.db
    )
    return ToolResult(project(_dump(updated), _TIME_ENTRY_FIELDS))


@register(
    "cubebooks_project_task_upsert",
    title="Crear o editar una tarea",
    description=(
        "Crea una tarea en un proyecto o, pasando `task_id`, edita una existente. Al editar sólo "
        "cambia lo que envíes; `null` borra los campos opcionales salvo la columna. La columna "
        "(`stage_id`, que sale de `cubebooks_project_get`) es el estado: una columna de hecho la "
        "da por completada. Una tarea nueva sin columna entra en la primera; una existente no "
        "puede quedarse sin columna, sólo moverse a otra. Úsala para tener la tarea "
        "a la que imputar horas con `cubebooks_project_time_log` o "
        "`cubebooks_project_time_update`. Cambiar la tarifa de una tarea no toca las horas ya "
        "aprobadas."
    ),
    scope="projects:write",
    read_only=False,
    min_role=UserRole.accountant,
    input_schema={
        "type": "object",
        "properties": {
            "project_id": _UUID_SCHEMA,
            "task_id": {**_UUID_SCHEMA, "description": "UUID de la tarea a editar; omítelo para crear"},
            "name": {"type": "string", "minLength": 1},
            "description": {"type": ["string", "null"]},
            "stage_id": {
                "type": ["string", "null"],
                "description": "UUID de la columna; al crear, null la pone en la primera",
            },
            "assignee_employee_id": {"type": ["string", "null"], "description": "UUID del empleado"},
            "estimate_hours": {
                "type": ["number", "null"], "minimum": 0, "maximum": _MAX_ESTIMATE_HOURS,
            },
            "due_date": {"type": ["string", "null"], "format": "date", "description": "AAAA-MM-DD"},
            "billable": {"type": "boolean"},
            "hourly_rate": {
                "type": ["number", "null"],
                "minimum": 0,
                "maximum": _MAX_RATE,
                "description": "Tarifa de la tarea; null hereda la del equipo o el proyecto",
            },
        },
        "required": ["project_id"],
        "additionalProperties": False,
    },
)
async def project_task_upsert(
    ctx: ToolContext,
    project_id: str,
    task_id: str | None = None,
    name: Any = _KEEP,
    description: Any = _KEEP,
    stage_id: Any = _KEEP,
    assignee_employee_id: Any = _KEEP,
    estimate_hours: Any = _KEEP,
    due_date: Any = _KEEP,
    billable: Any = _KEEP,
    hourly_rate: Any = _KEEP,
) -> ToolResult:
    pid = uuid.UUID(project_id)

    # Only None means "clear": an empty string is a malformed id or date and
    # must fail as one rather than silently wiping the field.
    def _uuid(value: Any) -> uuid.UUID | None:
        return None if value is None else uuid.UUID(value)

    def _decimal(value: Any) -> Decimal | None:
        return None if value is None else Decimal(str(value))

    converters = {
        "name": lambda v: v.strip(),
        "description": lambda v: v,
        "stage_id": _uuid,
        "assignee_employee_id": _uuid,
        "estimate_hours": _decimal,
        "due_date": lambda v: None if v is None else date.fromisoformat(v),
        "billable": lambda v: v,
        "hourly_rate": _decimal,
    }
    given = {
        "name": name, "description": description, "stage_id": stage_id,
        "assignee_employee_id": assignee_employee_id, "estimate_hours": estimate_hours,
        "due_date": due_date, "billable": billable, "hourly_rate": hourly_rate,
    }
    sent = {k: converters[k](v) for k, v in given.items() if v is not _KEEP}

    if task_id is None:
        if not sent.get("name"):
            raise InvalidStateError("Para crear una tarea hace falta su nombre")
        task = await _create_task(
            project_id=pid, body=TaskIn(**sent), user=_actor(ctx), db=ctx.db
        )
    else:
        if "stage_id" in sent and sent["stage_id"] is None:
            # A task with no column is never drawn on the board (both views
            # group by column), so nobody could move it back from the panel.
            raise InvalidStateError(
                "Una tarea tiene que estar en una columna; muévela a otra en vez de quitarla"
            )
        tid = uuid.UUID(task_id)
        current = await load_task(ctx.db, pid, tid)
        # Same full-replace twin as the time entries: an omitted stage_id would
        # otherwise drop the card off the board and clear its completion.
        merged = {field: getattr(current, field) for field in TaskIn.model_fields}
        merged.update(sent)
        if not merged.get("name"):
            raise InvalidStateError("La tarea no puede quedarse sin nombre")
        task = await _update_task(
            project_id=pid, task_id=tid, body=TaskIn(**merged), user=_actor(ctx), db=ctx.db
        )
    return ToolResult(project(_dump(task), _TASK_FIELDS))


@register(
    "cubebooks_project_time_approve",
    title="Aprobar horas imputadas",
    description=(
        "Aprueba imputaciones en borrador y congela su tarifa y su coste, dejándolas listas para "
        "facturar. Falla entera si alguna ya no está en borrador. Lista antes las candidatas con "
        "`cubebooks_project_time_entries` filtrando por `status='draft'`."
    ),
    scope="projects:write",
    read_only=False,
    min_role=UserRole.accountant,
    input_schema={
        "type": "object",
        "properties": {
            "entry_ids": {
                "type": "array",
                "items": _UUID_SCHEMA,
                "minItems": 1,
                "description": "UUID de cada imputación a aprobar",
            },
        },
        "required": ["entry_ids"],
        "additionalProperties": False,
    },
)
async def project_time_approve(ctx: ToolContext, entry_ids: list[str]) -> ToolResult:
    rows = await _approve(
        body=ApproveIn(entry_ids=[uuid.UUID(e) for e in entry_ids]),
        user=_actor(ctx),
        db=ctx.db,
    )
    items = [project(_dump(r), _TIME_ENTRY_FIELDS) for r in rows]
    return ToolResult({"approved": len(items), "items": items})


@register(
    "cubebooks_project_invoice_hours",
    title="Facturar horas de un proyecto",
    description=(
        "Crea un BORRADOR de factura con las horas aprobadas de un proyecto y las marca como "
        "facturadas. No consume número de serie, no contabiliza y no envía nada: hay que emitirlo "
        "después con `cubebooks_invoice_issue`. Borrar el borrador devuelve las horas a "
        "aprobadas. Previsualiza antes con `cubebooks_project_billable`: los importes de esa "
        "llamada son los que se van a facturar."
    ),
    scope="projects:write",
    read_only=False,
    min_role=UserRole.accountant,
    input_schema={
        "type": "object",
        "properties": {
            "project_id": _UUID_SCHEMA,
            "group_by": {
                "type": "string",
                "enum": ["task", "employee", "single"],
                "default": "task",
            },
            "date_to": {**_DATE_SCHEMA, "description": "Sólo horas hasta esta fecha"},
            "contact_id": {
                **_UUID_SCHEMA,
                "description": "Cliente a facturar; por defecto el del proyecto",
            },
            "notes": {"type": "string"},
        },
        "required": ["project_id"],
        "additionalProperties": False,
    },
)
async def project_invoice_hours(
    ctx: ToolContext,
    project_id: str,
    group_by: str = "task",
    date_to: str | None = None,
    contact_id: str | None = None,
    notes: str | None = None,
) -> Any:
    invoice = await _invoice_hours(
        project_id=uuid.UUID(project_id),
        body=BillingInvoiceIn(
            group_by=group_by,
            date_to=date.fromisoformat(date_to) if date_to else None,
            contact_id=uuid.UUID(contact_id) if contact_id else None,
            notes=notes,
        ),
        user=_actor(ctx),
        db=ctx.db,
    )
    data = _dump(invoice)
    return {
        "invoice_id": data.get("id"),
        "status": data.get("status"),
        "subtotal": data.get("subtotal"),
        "tax_total": data.get("tax_total"),
        "total": data.get("total"),
        "contact_id": data.get("contact_id"),
        "project_id": data.get("project_id"),
        "lines": len(data.get("lines") or []),
    }
