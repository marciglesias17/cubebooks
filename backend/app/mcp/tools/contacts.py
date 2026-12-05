"""Contacts and catalog: the master data the rest of the tools resolve against."""

import uuid
from typing import Any

from app.db.models.catalog import CategoryKind
from app.db.models.contacts import ContactKind
from app.mcp.registry import ToolContext, as_dict, register
from app.mcp.shaping import project
from app.modules.catalog.router import list_categories as _list_categories
from app.modules.catalog.router import list_payment_methods as _list_payment_methods
from app.modules.catalog.router import list_series as _list_series
from app.modules.catalog.router import list_taxes as _list_taxes
from app.modules.contacts.router import contact_summary as _contact_summary
from app.modules.contacts.router import get_contact as _get_contact
from app.modules.contacts.router import list_contacts as _list_contacts

_CONTACT_FIELDS = (
    "id", "kind", "legal_name", "trade_name", "tax_id", "email", "phone",
    "country", "city", "archived_at", "payment_terms_days",
)

_PAYMENT_METHOD_FIELDS = ("id", "name", "kind", "is_default", "active")


@register(
    "cubebooks_contacts_list",
    title="Listar contactos",
    description=(
        "Clientes y proveedores, filtrables por tipo o por texto en el nombre o el NRT. Es la vía "
        "para convertir un nombre («Acme SL») en el UUID que piden las demás herramientas. Nunca "
        "devuelve datos bancarios."
    ),
    scope="contacts:read",
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Texto en el nombre o el NRT"},
            "kind": {"type": "string", "enum": [k.value for k in ContactKind]},
            "include_archived": {"type": "boolean", "default": False},
        },
        "additionalProperties": False,
    },
)
async def contacts_list(
    ctx: ToolContext,
    query: str | None = None,
    kind: str | None = None,
    include_archived: bool = False,
) -> list[dict[str, Any]]:
    rows = await _list_contacts(
        kind=ContactKind(kind) if kind else None,
        q=query,
        include_archived=include_archived,
        _=ctx.current_user,
        db=ctx.db,
    )
    out = []
    for row in rows:
        data = as_dict(row)
        out.append({k: v for k, v in data.items() if k in _CONTACT_FIELDS and v is not None})
    return out


@register(
    "cubebooks_contact_get",
    title="Ficha de contacto",
    description=(
        "Ficha de un cliente o proveedor más su panel de facturación: total vendido, total "
        "comprado, pendiente de cobro o pago y sus últimos documentos. Úsala ante preguntas del "
        "tipo «¿cuánto me debe X?» o «¿cuánto le he comprado a Y este año?»."
    ),
    scope="contacts:read",
    input_schema={
        "type": "object",
        "properties": {"contact_id": {"type": "string", "description": "UUID del contacto"}},
        "required": ["contact_id"],
        "additionalProperties": False,
    },
)
async def contact_get(ctx: ToolContext, contact_id: str) -> dict[str, Any]:
    cid = uuid.UUID(contact_id)
    contact = await _get_contact(contact_id=cid, _=ctx.current_user, db=ctx.db)
    summary = await _contact_summary(contact_id=cid, _=ctx.current_user, db=ctx.db)
    data = as_dict(contact)
    return {
        "contact": {k: v for k, v in data.items() if k in _CONTACT_FIELDS and v is not None},
        "summary": summary,
    }


@register(
    "cubebooks_catalog_list",
    title="Catálogo",
    description=(
        "Datos maestros de configuración: impuestos (tipos de IGI), categorías contables, series "
        "de numeración y métodos de pago. Consúltalo antes de crear un documento, para usar el "
        "identificador correcto de impuesto o de categoría en lugar de inventarlo."
    ),
    scope="contacts:read",
    input_schema={
        "type": "object",
        "properties": {
            "kind": {
                "type": "string",
                "enum": ["taxes", "categories", "series", "payment_methods"],
            },
            "category_kind": {
                "type": "string",
                "enum": [k.value for k in CategoryKind],
                "description": "Sólo cuando kind=categories",
            },
        },
        "required": ["kind"],
        "additionalProperties": False,
    },
)
async def catalog_list(ctx: ToolContext, kind: str, category_kind: str | None = None) -> Any:
    if kind == "taxes":
        return await _list_taxes(_=ctx.current_user, db=ctx.db)
    if kind == "categories":
        return await _list_categories(
            kind=CategoryKind(category_kind) if category_kind else None,
            _=ctx.current_user,
            db=ctx.db,
        )
    if kind == "series":
        return await _list_series(_=ctx.current_user, db=ctx.db)
    # `instructions` is free text documented as holding the IBAN, BIC and account
    # holder that get printed on the invoice — a secret living inside another
    # field, which is precisely the shape `scrub` cannot detect. The model needs
    # to know which payment methods exist in order to set one on a document; it
    # does not need to read the bank details back out.
    rows = await _list_payment_methods(active=None, _=ctx.current_user, db=ctx.db)
    return [project(row, _PAYMENT_METHOD_FIELDS) for row in rows]
