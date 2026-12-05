"""Purchases: supplier invoices and the AI inbox of documents pending review."""

import uuid
from datetime import date
from typing import Any

from app.db.models.expenses import ExpenseDocStatus, ExpenseStatus
from app.mcp.registry import ToolContext, ToolResult, as_dict, register
from app.mcp.shaping import project, truncation_note
from app.modules.expenses.router import get_expense as _get_expense
from app.modules.expenses.router import list_documents as _list_documents
from app.modules.expenses.router import list_expenses as _list_expenses

_EXPENSE_FIELDS = (
    "id", "internal_number", "status", "issue_date", "due_date", "merchant",
    "supplier_invoice_number", "contact_id", "category_id", "currency",
    "subtotal", "tax_total", "total", "tags",
)

_DOC_FIELDS = (
    "id", "source", "document_id", "received_at", "status",
    "ai_confidence", "review_flags", "from_addr",
)

# What the model gets to see of the AI extraction — deliberately not all of it.
# `InvoiceExtraction` carries `supplier_iban`, lifted by the extractor from a
# document that **nobody has reviewed yet**, including anything a stranger mailed
# to the ingest inbox. Handed to a model under the most basic read scope, it
# becomes "pay AD99…" spoken with the authority of the company's own books.
# The bank account of an unapproved supplier is not something an assistant needs
# to answer "what is pending review?", so it never leaves the database.
#
# A denylist would not close this: the leak was `supplier_iban` nested inside an
# opaque JSON column, which `scrub` cannot see into by design. An allowlist is
# what makes the next field added to the extractor safe by default.
_EXTRACTION_FIELDS = (
    "is_invoice", "supplier_name", "supplier_tax_id", "invoice_number",
    "issue_date", "due_date", "currency", "subtotal", "tax_amount", "tax_rate",
    "total", "suggested_category", "human_summary", "confidence",
)

_DATE_SCHEMA = {"type": "string", "format": "date", "description": "AAAA-MM-DD"}


@register(
    "cubebooks_expenses_list",
    title="Listar gastos",
    description=(
        "Facturas de proveedor filtradas por estado, fechas, proveedor, etiqueta o texto, con las "
        "sumas de base, IGI soportado y total de todo el conjunto filtrado. Úsala para «¿cuánto "
        "he gastado este trimestre?» o «¿qué facturas de proveedor tengo pendientes de pagar?»."
    ),
    scope="documents:read",
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "status": {"type": "string", "enum": [s.value for s in ExpenseStatus]},
            "date_from": _DATE_SCHEMA,
            "date_to": _DATE_SCHEMA,
            "contact_id": {"type": "string", "description": "UUID del proveedor"},
            "tag": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
        },
        "additionalProperties": False,
    },
)
async def expenses_list(
    ctx: ToolContext,
    query: str | None = None,
    status: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    contact_id: str | None = None,
    tag: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> ToolResult:
    result = await _list_expenses(
        q=query,
        status=ExpenseStatus(status) if status else None,
        date_from=date.fromisoformat(date_from) if date_from else None,
        date_to=date.fromisoformat(date_to) if date_to else None,
        tag=tag,
        contact_id=uuid.UUID(contact_id) if contact_id else None,
        limit=limit,
        offset=offset,
        _=ctx.current_user,
        db=ctx.db,
    )
    payload = as_dict(result)
    items = [
        {k: v for k, v in item.items() if k in _EXPENSE_FIELDS and v is not None}
        for item in payload.get("items", [])
    ]
    note = truncation_note(len(items), payload.get("total", len(items)), "gastos")
    return ToolResult({**payload, "items": items}, notes=[note] if note else [])


@register(
    "cubebooks_expense_get",
    title="Ver gasto",
    description="Detalle completo de una factura de proveedor por su UUID, con líneas e impuestos.",
    scope="documents:read",
    input_schema={
        "type": "object",
        "properties": {"expense_id": {"type": "string"}},
        "required": ["expense_id"],
        "additionalProperties": False,
    },
)
async def expense_get(ctx: ToolContext, expense_id: str) -> Any:
    return await _get_expense(
        expense_id=uuid.UUID(expense_id), _=ctx.current_user, db=ctx.db
    )


@register(
    "cubebooks_expense_documents_pending",
    title="Bandeja de documentos",
    description=(
        "Documentos de gasto recibidos (subidos o llegados por email) que aún no se han "
        "convertido en gasto, con lo que la IA extrajo de cada uno y su nivel de confianza. "
        "Consúltala ante «¿tengo algo pendiente de revisar?». Un documento sigue aquí hasta que "
        "alguien lo aprueba: aprobarlo crea el gasto, consume número de serie y contabiliza."
    ),
    scope="documents:read",
    input_schema={
        "type": "object",
        "properties": {
            "status": {
                "type": "string",
                "enum": [s.value for s in ExpenseDocStatus],
                "description": (
                    "Por defecto sólo los pendientes de revisar. Pasa un estado "
                    "concreto para ver los ya aprobados, rechazados o duplicados."
                ),
            }
        },
        "additionalProperties": False,
    },
)
async def expense_documents_pending(ctx: ToolContext, status: str | None = None) -> Any:
    # Defaults to `pending_review`, not to everything. The endpoint's own default
    # is "no filter", which is right for a UI screen with tabs and wrong here:
    # this tool answers "do I have anything to review?", and with 414 documents
    # in the tray — almost all of them approved migration backfills — the honest
    # answer was buried under a truncated wall of noise. A model reading the
    # first page saw `status: approved` rows and had no way to tell that the
    # handful of genuinely pending ones were further down.
    rows = await _list_documents(
        status_filter=ExpenseDocStatus(status) if status else ExpenseDocStatus.pending_review,
        _=ctx.current_user,
        db=ctx.db,
    )
    out = []
    for row in rows:
        doc = project(row, _DOC_FIELDS)
        extraction = getattr(row, "ai_extraction", None)
        if isinstance(extraction, dict):
            doc["ai_extraction"] = {
                k: v for k, v in extraction.items() if k in _EXTRACTION_FIELDS
            }
        out.append(doc)
    return out
