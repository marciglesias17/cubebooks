"""Banking, treasury and reconciliation (read surface)."""

import uuid
from datetime import date
from typing import Any

from app.db.models.banking import TxStatus
from app.mcp.registry import ToolContext, ToolResult, as_dict, register
from app.mcp.shaping import summarize_series, truncation_note
from app.modules.banking.router import list_transactions as _list_transactions
from app.modules.treasury.router import treasury_cashflow as _cashflow
from app.modules.treasury.router import treasury_payments as _payments

# `counterparty_name`, not `counterparty`: the field on `TxOut` is the former,
# and for as long as this said the latter the tool silently returned every
# movement with no counterparty at all — the model could see 1.210,00 € leaving
# the account on a date and had no way to say who got it. `counterparty_iban` is
# left out deliberately.
_TX_FIELDS = (
    "id", "booking_date", "amount", "currency", "description",
    "counterparty_name", "structured_ref", "status", "category_id",
    "category_name", "bank_account_id",
)

_DATE_SCHEMA = {"type": "string", "format": "date", "description": "AAAA-MM-DD"}


@register(
    "cubebooks_bank_transactions_list",
    title="Movimientos bancarios",
    description=(
        "Movimientos bancarios filtrados por cuenta, estado de conciliación, categoría, fechas o "
        "texto en el concepto. Para «¿qué me queda por conciliar?» filtra por status='unmatched'. "
        "Los importes negativos son cargos y los positivos abonos."
    ),
    scope="banking:read",
    input_schema={
        "type": "object",
        "properties": {
            "account_id": {"type": "string", "description": "UUID de la cuenta bancaria"},
            "status": {"type": "string", "enum": [s.value for s in TxStatus]},
            "category_id": {"type": "string"},
            "query": {"type": "string", "description": "Texto en el concepto o la contraparte"},
            "date_from": _DATE_SCHEMA,
            "date_to": _DATE_SCHEMA,
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
        },
        "additionalProperties": False,
    },
)
async def bank_transactions_list(
    ctx: ToolContext,
    account_id: str | None = None,
    status: str | None = None,
    category_id: str | None = None,
    query: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> ToolResult:
    result = await _list_transactions(
        account_id=uuid.UUID(account_id) if account_id else None,
        status=TxStatus(status) if status else None,
        category_id=uuid.UUID(category_id) if category_id else None,
        q=query,
        date_from=date.fromisoformat(date_from) if date_from else None,
        date_to=date.fromisoformat(date_to) if date_to else None,
        limit=limit,
        offset=offset,
        _=ctx.current_user,
        db=ctx.db,
    )
    payload = as_dict(result)
    items = [
        {k: v for k, v in item.items() if k in _TX_FIELDS and v is not None}
        for item in payload.get("items", [])
    ]
    note = truncation_note(len(items), payload.get("total", len(items)), "movimientos")
    return ToolResult({**payload, "items": items}, notes=[note] if note else [])


@register(
    "cubebooks_treasury_cashflow",
    title="Flujo de caja",
    description=(
        "Entradas, salidas y neto por mes, con el saldo acumulado. Responde «¿cómo ha ido la caja "
        "este año?» o «¿qué meses cerré en negativo?». La serie viene resumida con estadísticas y "
        "una curva reducida; pide menos meses si necesitas todos los puntos."
    ),
    scope="banking:read",
    input_schema={
        "type": "object",
        "properties": {
            "months": {"type": "integer", "minimum": 1, "maximum": 60, "default": 12},
            "year": {"type": "integer", "minimum": 2000, "maximum": 2100},
            "account_id": {"type": "string"},
        },
        "additionalProperties": False,
    },
)
async def treasury_cashflow(
    ctx: ToolContext,
    months: int = 12,
    year: int | None = None,
    account_id: str | None = None,
) -> Any:
    result = await _cashflow(
        months=months,
        year=year,
        account_id=uuid.UUID(account_id) if account_id else None,
        _=ctx.current_user,
        db=ctx.db,
    )
    if isinstance(result, dict) and isinstance(result.get("months"), list):
        series = result["months"]
        if len(series) > 24:
            return {**result, "months": summarize_series(series, "net")}
    return result


@register(
    "cubebooks_treasury_payments",
    title="Cobros y pagos",
    description=(
        "Libro de cobros y pagos: todos los movimientos bancarios en un rango de fechas, "
        "conciliados o no, filtrable por dirección y por estado de conciliación (`status`: "
        "matched, suggested, unmatched, excluded). Un movimiento conciliado da una fila por "
        "documento, con el importe aplicado a ese documento; uno sin conciliar da una sola fila "
        "con su importe, su concepto y su cuenta, sin documento. Pasa `status: matched` para ver "
        "solo lo conciliado. Úsalo cuando la pregunta sea sobre dinero que se movió de verdad, no "
        "sobre facturas emitidas: una factura emitida y no cobrada no aparece aquí."
    ),
    scope="banking:read",
    input_schema={
        "type": "object",
        "properties": {
            "date_from": _DATE_SCHEMA,
            "date_to": _DATE_SCHEMA,
            "direction": {"type": "string", "enum": ["in", "out"]},
            "status": {
                "type": "string",
                "enum": ["matched", "suggested", "unmatched", "excluded"],
            },
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
        },
        "additionalProperties": False,
    },
)
async def treasury_payments(
    ctx: ToolContext,
    date_from: str | None = None,
    date_to: str | None = None,
    direction: str | None = None,
    status: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> Any:
    return await _payments(
        date_from=date.fromisoformat(date_from) if date_from else None,
        date_to=date.fromisoformat(date_to) if date_to else None,
        direction=direction,
        status=status,
        limit=limit,
        offset=offset,
        _=ctx.current_user,
        db=ctx.db,
    )
