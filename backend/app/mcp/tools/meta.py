"""Orientation tools: who am I, find things, and the one-call financial picture.

These three are what an assistant reaches for first in almost any session, so
their descriptions are written to be selected early and cheaply.
"""

from datetime import date
from typing import Any

from app.db.models.orgs import Organization
from app.mcp.registry import ToolContext, register
from app.mcp.shaping import money
from app.modules.reports.router import dashboard as _dashboard
from app.modules.search.router import unified_search as _unified_search
from app.modules.treasury.router import treasury_summary as _treasury_summary


@register(
    "cubebooks_whoami",
    title="Contexto de la sesión",
    description=(
        "Devuelve la organización activa, el rol del usuario, la moneda y la fecha de hoy. "
        "Llámala UNA VEZ al principio de la conversación, antes de cualquier otra herramienta: "
        "el resto de respuestas se interpretan en función de esta organización, y sin la fecha "
        "de hoy no puedes resolver expresiones como «este trimestre» o «el mes pasado»."
    ),
    scope="documents:read",
)
async def whoami(ctx: ToolContext) -> dict[str, Any]:
    org = await ctx.db.get(Organization, ctx.organization_id)
    return {
        "organization": {
            "id": str(ctx.organization_id),
            "name": getattr(org, "name", None),
            "kind": getattr(getattr(org, "kind", None), "value", None),
            "tax_id": getattr(org, "tax_id", None),
        },
        "user": {"email": ctx.current_user.email, "role": ctx.role.value},
        "permissions": sorted(ctx.scopes),
        "today": date.today().isoformat(),
        "currency": "EUR",
        "notes": (
            "Los importes llegan como cadenas con dos decimales. El IGI es el impuesto "
            "indirecto andorrano; no lo llames IVA."
        ),
    }


@register(
    "cubebooks_find",
    title="Buscar",
    description=(
        "Busca por texto en facturas, presupuestos, abonos, gastos, contactos, servicios y "
        "movimientos bancarios, y devuelve sus identificadores. Úsala SIEMPRE que el usuario "
        "mencione algo por su nombre o número («la factura de Acme», «el movimiento de Andbank») "
        "y necesites el id para otra herramienta. Mínimo 2 caracteres."
    ),
    scope="documents:read",
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string", "minLength": 2, "description": "Texto a buscar"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8},
        },
        "required": ["query"],
        "additionalProperties": False,
    },
)
async def find(ctx: ToolContext, query: str, limit: int = 8) -> Any:
    return await _unified_search(q=query, limit=limit, _=ctx.current_user, db=ctx.db)


@register(
    "cubebooks_finance_overview",
    title="Situación financiera",
    description=(
        "Foto completa en una sola llamada: pendiente de cobro y de pago, facturación y gasto "
        "del mes en curso, saldos por cuenta bancaria y cuántos movimientos quedan sin conciliar. "
        "Es la primera herramienta que debes usar ante preguntas generales del tipo «¿cómo vamos?», "
        "«¿cuánto me deben?» o «¿cuánto tengo en el banco?», en lugar de encadenar listados."
    ),
    scope="accounting:read",
)
async def finance_overview(ctx: ToolContext) -> dict[str, Any]:
    # NOTE: treasury_summary persists the recomputed balance into
    # BankAccount.current_balance — a derived-cache refresh, not a business
    # mutation, but it means this tool is not strictly side-effect free. It is
    # still annotated read-only because nothing a user would recognise as their
    # data changes; do not call it in a loop.
    overview = await _dashboard(_=ctx.current_user, db=ctx.db)
    treasury = await _treasury_summary(_=ctx.current_user, db=ctx.db)

    # Only the fields an accounting question needs. The full account record
    # carries the IBAN and the ledger code; `scrub` would drop the IBAN anyway,
    # but not sending it at all is the defense that does not depend on a
    # key-name list staying complete.
    accounts = [
        {
            "id": a["id"],
            "name": a["name"],
            "currency": a["currency"],
            "balance": money(a["balance"]),
            "unmatched_count": a["unmatched_count"],
        }
        for a in treasury.get("accounts", [])
    ]
    pending = sum(a["unmatched_count"] for a in accounts)

    return {
        "dashboard": overview,
        "total_balance_eur": treasury.get("total_balance_eur"),
        "bank_accounts": accounts,
        "pending_reconciliation": pending,
    }
