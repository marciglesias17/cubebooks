"""Accounting and reporting: journal, ledger, balances and the IGI settlement."""

from datetime import date
from typing import Any

from app.db.models.accounting import JournalSource
from app.mcp.registry import ToolContext, ToolResult, as_dict, register
from app.mcp.shaping import truncation_note
from app.modules.accounting.router import account_ledger as _ledger
from app.modules.accounting.router import list_journal as _list_journal
from app.modules.accounting.router import trial_balance as _trial_balance
from app.modules.reports.finance import balance_sheet as _balance_sheet
from app.modules.reports.finance import pnl_detail as _pnl_detail
from app.modules.reports.router import profit_and_loss as _pnl
from app.modules.reports.router import spending as _spending
from app.modules.reports.router import tax_summary as _tax_summary

_DATE_SCHEMA = {"type": "string", "format": "date", "description": "AAAA-MM-DD"}


@register(
    "cubebooks_report_tax_igi",
    title="Liquidación de IGI",
    description=(
        "IGI repercutido (ventas) contra IGI soportado (compras) y el neto a liquidar, por año o "
        "por trimestre. Es LA herramienta para cualquier pregunta sobre impuestos indirectos. "
        "Andorra usa IGI, no IVA: no traduzcas el término ni compares con tipos españoles."
    ),
    scope="accounting:read",
    input_schema={
        "type": "object",
        "properties": {
            "year": {"type": "integer", "minimum": 2000, "maximum": 2100},
            "quarter": {"type": "integer", "minimum": 1, "maximum": 4},
        },
        "required": ["year"],
        "additionalProperties": False,
    },
)
async def report_tax_igi(ctx: ToolContext, year: int, quarter: int | None = None) -> Any:
    return await _tax_summary(year=year, quarter=quarter, _=ctx.current_user, db=ctx.db)


@register(
    "cubebooks_report_pnl",
    title="Pérdidas y ganancias",
    description=(
        "Cuenta de resultados de un ejercicio. Con `granularity` la desglosa por mes o trimestre "
        "(base contable, a partir de los asientos); sin ella devuelve el resumen anual calculado "
        "sobre documentos. Si el usuario pregunta «¿gané dinero?», ésta es la herramienta."
    ),
    scope="accounting:read",
    input_schema={
        "type": "object",
        "properties": {
            "year": {"type": "integer", "minimum": 2000, "maximum": 2100},
            "granularity": {"type": "string", "enum": ["year", "quarter", "month"]},
        },
        "required": ["year"],
        "additionalProperties": False,
    },
)
async def report_pnl(ctx: ToolContext, year: int, granularity: str | None = None) -> Any:
    if granularity:
        return await _pnl_detail(
            year=year, granularity=granularity, _=ctx.current_user, db=ctx.db
        )
    return await _pnl(year=year, _=ctx.current_user, db=ctx.db)


@register(
    "cubebooks_report_balance_sheet",
    title="Balance de situación",
    description=(
        "Activo, pasivo y patrimonio neto a una fecha, con el resultado del ejercicio ya plegado "
        "en patrimonio. Sin fecha usa hoy."
    ),
    scope="accounting:read",
    input_schema={
        "type": "object",
        "properties": {"as_of": _DATE_SCHEMA},
        "additionalProperties": False,
    },
)
async def report_balance_sheet(ctx: ToolContext, as_of: str | None = None) -> Any:
    return await _balance_sheet(
        as_of=date.fromisoformat(as_of) if as_of else None, _=ctx.current_user, db=ctx.db
    )


@register(
    "cubebooks_report_spending",
    title="Gasto por proveedor y categoría",
    description=(
        "Reparto del gasto por proveedor y por categoría contable en un rango de fechas. Úsalo "
        "para «¿en qué se me va el dinero?» o «¿quién es mi mayor proveedor?»."
    ),
    scope="accounting:read",
    input_schema={
        "type": "object",
        "properties": {"date_from": _DATE_SCHEMA, "date_to": _DATE_SCHEMA},
        "additionalProperties": False,
    },
)
async def report_spending(
    ctx: ToolContext, date_from: str | None = None, date_to: str | None = None
) -> Any:
    return await _spending(
        date_from=date.fromisoformat(date_from) if date_from else None,
        date_to=date.fromisoformat(date_to) if date_to else None,
        _=ctx.current_user,
        db=ctx.db,
    )


@register(
    "cubebooks_accounting_journal",
    title="Libro diario",
    description=(
        "Asientos del diario filtrados por fechas, origen o texto, con sus líneas de cargo y "
        "abono. Para entender POR QUÉ una cuenta tiene el saldo que tiene, usa antes "
        "`cubebooks_accounting_ledger`: el diario es cronológico, no por cuenta."
    ),
    scope="accounting:read",
    input_schema={
        "type": "object",
        "properties": {
            "date_from": _DATE_SCHEMA,
            "date_to": _DATE_SCHEMA,
            "source": {"type": "string", "enum": [s.value for s in JournalSource]},
            "query": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
        },
        "additionalProperties": False,
    },
)
async def accounting_journal(
    ctx: ToolContext,
    date_from: str | None = None,
    date_to: str | None = None,
    source: str | None = None,
    query: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> ToolResult:
    result = await _list_journal(
        date_from=date.fromisoformat(date_from) if date_from else None,
        date_to=date.fromisoformat(date_to) if date_to else None,
        source=JournalSource(source) if source else None,
        q=query,
        limit=limit,
        offset=offset,
        _=ctx.current_user,
        db=ctx.db,
    )
    payload = as_dict(result)
    shown = len(payload.get("items", []))
    note = truncation_note(shown, payload.get("total", shown), "asientos")
    return ToolResult(payload, notes=[note] if note else [])


@register(
    "cubebooks_accounting_ledger",
    title="Libro mayor",
    description=(
        "Movimientos de UNA cuenta contable del PGC con su saldo de apertura y el acumulado. "
        "El código va en formato PGC (430 clientes, 400 proveedores, 472/477 IGI, 465 remuneraciones "
        "pendientes, 570/572 caja y bancos). Consulta `cubebooks_catalog_list` si no conoces el código."
    ),
    scope="accounting:read",
    input_schema={
        "type": "object",
        "properties": {
            "account_code": {"type": "string", "description": "Código de cuenta del PGC, p.ej. 430"},
            "date_from": _DATE_SCHEMA,
            "date_to": _DATE_SCHEMA,
        },
        "required": ["account_code"],
        "additionalProperties": False,
    },
)
async def accounting_ledger(
    ctx: ToolContext,
    account_code: str,
    date_from: str | None = None,
    date_to: str | None = None,
) -> Any:
    return await _ledger(
        account_code=account_code,
        date_from=date.fromisoformat(date_from) if date_from else None,
        date_to=date.fromisoformat(date_to) if date_to else None,
        _=ctx.current_user,
        db=ctx.db,
    )


@register(
    "cubebooks_accounting_trial_balance",
    title="Balance de sumas y saldos",
    description=(
        "Sumas y saldos de todas las cuentas de un ejercicio. Es la vista para comprobar que la "
        "contabilidad cuadra: el total del debe debe igualar al del haber."
    ),
    scope="accounting:read",
    input_schema={
        "type": "object",
        "properties": {"year": {"type": "integer", "minimum": 2000, "maximum": 2100}},
        "required": ["year"],
        "additionalProperties": False,
    },
)
async def accounting_trial_balance(ctx: ToolContext, year: int) -> Any:
    return await _trial_balance(year=year, _=ctx.current_user, db=ctx.db)
