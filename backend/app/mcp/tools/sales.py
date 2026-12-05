"""Sales: invoices, credit notes and quotes (read surface)."""

import uuid
from datetime import date
from typing import Any

from app.db.models.invoicing import InvoiceKind, InvoiceStatus
from app.mcp.fields import document
from app.mcp.registry import ToolContext, ToolResult, as_dict, register
from app.mcp.shaping import project, truncation_note
from app.modules.invoicing.router import get_invoice as _get_invoice
from app.modules.invoicing.router import list_invoice_emails as _list_invoice_emails
from app.modules.invoicing.router import list_invoices as _list_invoices
from app.modules.quotes.router import get_quote as _get_quote
from app.modules.quotes.router import list_quotes as _list_quotes

_LIST_FIELDS = (
    "id", "full_number", "kind", "status", "effective_status", "issue_date",
    "due_date", "contact_name", "total", "currency", "tags",
)

# Send history. `track_token` is the open-tracking pixel token, resolved
# untenanted by the public endpoint: with it, anyone can forge "the customer
# opened your invoice" — the exact signal this tool tells the model to use when
# deciding whether to chase a late payment. `error` is the raw SMTP failure.
_EMAIL_FIELDS = (
    "id", "to_addr", "cc_addr", "subject", "status", "sent_at",
    "open_count", "opened_at", "last_opened_at",
)

_DATE_SCHEMA = {"type": "string", "format": "date", "description": "AAAA-MM-DD"}


@register(
    "cubebooks_invoices_list",
    title="Listar facturas",
    description=(
        "Facturas y abonos filtrados por estado, fechas, cliente, etiqueta o texto. Devuelve "
        "también las sumas (base, impuestos y total) de TODO el conjunto filtrado, no sólo de la "
        "página, así que sirve para responder «¿cuánto facturé en el primer trimestre?» de una "
        "sola llamada. `effective_status` ya marca las vencidas: úsalo en lugar de comparar "
        "`due_date` con la fecha de hoy."
    ),
    scope="documents:read",
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Texto en el número o el nombre del cliente"},
            "status": {
                "type": "string",
                "enum": [s.value for s in InvoiceStatus],
                "description": "Estado almacenado; para vencidas filtra por 'issued' y mira effective_status",
            },
            "kind": {"type": "string", "enum": ["invoice", "credit_note"]},
            "date_from": _DATE_SCHEMA,
            "date_to": _DATE_SCHEMA,
            "contact_id": {"type": "string", "description": "UUID del cliente"},
            "tag": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
        },
        "additionalProperties": False,
    },
)
async def invoices_list(
    ctx: ToolContext,
    query: str | None = None,
    status: str | None = None,
    kind: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    contact_id: str | None = None,
    tag: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> ToolResult:
    result = await _list_invoices(
        q=query,
        status=InvoiceStatus(status) if status else None,
        kind=InvoiceKind(kind) if kind else None,
        date_from=date.fromisoformat(date_from) if date_from else None,
        date_to=date.fromisoformat(date_to) if date_to else None,
        tag=tag,
        contact_id=uuid.UUID(contact_id) if contact_id else None,
        limit=limit,
        offset=offset,
        _=ctx.current_user,
        db=ctx.db,
    )
    payload = result.model_dump(mode="json")
    items = [
        {k: v for k, v in item.items() if k in _LIST_FIELDS and v is not None}
        for item in payload.get("items", [])
    ]
    note = truncation_note(len(items), payload.get("total", len(items)), "documentos")
    return ToolResult(
        {
            "items": items,
            "total": payload.get("total"),
            "sum_subtotal": payload.get("sum_subtotal"),
            "sum_tax": payload.get("sum_tax"),
            "sum_total": payload.get("sum_total"),
        },
        notes=[note] if note else [],
    )


@register(
    "cubebooks_invoice_get",
    title="Ver factura",
    description=(
        "Detalle completo de una factura, abono o presupuesto por su UUID, con sus líneas si las "
        "pides. Si el usuario la mencionó por número o por cliente, resuelve antes el id con "
        "`cubebooks_find` o `cubebooks_invoices_list`."
    ),
    scope="documents:read",
    input_schema={
        "type": "object",
        "properties": {
            "invoice_id": {"type": "string", "description": "UUID del documento"},
            "include_lines": {"type": "boolean", "default": True},
        },
        "required": ["invoice_id"],
        "additionalProperties": False,
    },
)
async def invoice_get(ctx: ToolContext, invoice_id: str, include_lines: bool = True) -> Any:
    invoice = await _get_invoice(
        invoice_id=uuid.UUID(invoice_id), _=ctx.current_user, db=ctx.db
    )
    # `include_lines` used to be dead: the previous code popped a "lines" key
    # that `as_dict` never produced (it walks `__table__.columns`, and lines are
    # a relationship), so the model always got a total with no breakdown and no
    # sign that anything was missing.
    return document(invoice, include_lines=include_lines)


@register(
    "cubebooks_invoice_emails",
    title="Envíos de una factura",
    description=(
        "Historial de envíos por email de una factura: a quién se mandó, cuándo y si el "
        "destinatario la abrió. Consúltalo ANTES de sugerir una reclamación de impago: si la "
        "factura nunca se envió, o rebotó, el problema no es que el cliente no pague."
    ),
    scope="documents:read",
    input_schema={
        "type": "object",
        "properties": {"invoice_id": {"type": "string"}},
        "required": ["invoice_id"],
        "additionalProperties": False,
    },
)
async def invoice_emails(ctx: ToolContext, invoice_id: str) -> Any:
    # The endpoint's `response_model` already omits `track_token` on purpose,
    # but an in-process call skips FastAPI's serialization entirely — so the
    # response model protects the HTTP caller and nothing protects this one.
    # Project explicitly rather than trusting a decorator that does not run.
    rows = await _list_invoice_emails(
        invoice_id=uuid.UUID(invoice_id), _=ctx.current_user, db=ctx.db
    )
    return [project(row, _EMAIL_FIELDS) for row in rows]


@register(
    "cubebooks_quotes_list",
    title="Listar presupuestos",
    description=(
        "Presupuestos filtrados por estado, fechas o texto, con sus sumas. Los presupuestos no "
        "aparecen en `cubebooks_invoices_list`: viven en su propio módulo y no contabilizan hasta "
        "que se convierten en factura."
    ),
    scope="documents:read",
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "status": {"type": "string", "enum": [s.value for s in InvoiceStatus]},
            "date_from": _DATE_SCHEMA,
            "date_to": _DATE_SCHEMA,
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
        },
        "additionalProperties": False,
    },
)
async def quotes_list(
    ctx: ToolContext,
    query: str | None = None,
    status: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> ToolResult:
    result = await _list_quotes(
        q=query,
        status=InvoiceStatus(status) if status else None,
        date_from=date.fromisoformat(date_from) if date_from else None,
        date_to=date.fromisoformat(date_to) if date_to else None,
        limit=limit,
        offset=offset,
        _=ctx.current_user,
        db=ctx.db,
    )
    payload = as_dict(result)
    items = [
        {k: v for k, v in item.items() if k in _LIST_FIELDS and v is not None}
        for item in payload.get("items", [])
    ]
    note = truncation_note(len(items), payload.get("total", len(items)), "presupuestos")
    return ToolResult({**payload, "items": items}, notes=[note] if note else [])


@register(
    "cubebooks_quote_get",
    title="Ver presupuesto",
    description="Detalle completo de un presupuesto por su UUID, con sus líneas.",
    scope="documents:read",
    input_schema={
        "type": "object",
        "properties": {"quote_id": {"type": "string"}},
        "required": ["quote_id"],
        "additionalProperties": False,
    },
)
async def quote_get(ctx: ToolContext, quote_id: str) -> Any:
    # Same table as an invoice, so the same `share_token` applies.
    quote = await _get_quote(quote_id=uuid.UUID(quote_id), _=ctx.current_user, db=ctx.db)
    return document(quote)
