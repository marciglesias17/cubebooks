"""JSON-RPC 2.0 layer of the MCP server (stateless streamable-HTTP transport).

Stateless on purpose: one POST carrying a JSON-RPC body, one JSON response. No
SSE, no sessions, no `Mcp-Session-Id`. Wrapping an existing REST API needs no
server-initiated messages, and the stateful path is where the SDK's session
manager registers a session before validating the request — a leak this
transport cannot have because there is nothing to leak.

Supported methods: initialize, ping, tools/list, tools/call. Notifications are
accepted and discarded.
"""

import json
import logging
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError as PydanticValidationError

from app.core.audit import audit
from app.core.errors import DomainError
from app.db.models.users import UserRole
from app.mcp.registry import (
    Tool,
    ToolArgumentError,
    ToolContext,
    ToolResult,
    all_tools,
    get_tool,
    scrub,
)

logger = logging.getLogger(__name__)

# Revisions we can serve. The client's requested version is echoed when we know
# it, so a client speaking the 2025 era and one speaking 2026 both work against
# the same server; otherwise we answer with our preferred revision and let the
# client decide whether it can continue.
SUPPORTED_PROTOCOL_VERSIONS = ("2026-07-28", "2025-11-25", "2025-06-18", "2025-03-26")
PREFERRED_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]

SERVER_NAME = "cubebooks"
SERVER_VERSION = "1.0.0"

# Hard cap per tool response. A journal listing or a year of cashflow can wipe
# out the model's context on a single call.
MAX_RESULT_BYTES = 15_000

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

INSTRUCTIONS = (
    "CubeBooks: contabilidad y facturación de una empresa andorrana (IGI, partida doble). "
    "Las herramientas visibles dependen de los permisos que el usuario aprobó. "
    "Los importes son cadenas con dos decimales: trátalos como decimales exactos, nunca como float. "
    "Los identificadores son UUID; resuélvelos con `find` o con las herramientas de listado antes "
    "de llamar a una que pida un id. "
    "Las operaciones irreversibles (emitir una factura, enviarla por email, anularla, contabilizar "
    "un asiento) se llaman primero sin `confirmation_token`: eso no cambia nada y devuelve una "
    "previsualización. Muéstrasela al usuario y espera su aprobación explícita antes de repetir la "
    "llamada con el token."
)

_ROLE_LEVEL = {UserRole.readonly: 0, UserRole.accountant: 1, UserRole.admin: 2}


def _error(req_id: object, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _ok(req_id: object, result: object) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _tool_error(text: str) -> dict[str, Any]:
    """A tool failure travels as a *result*, not as a JSON-RPC error.

    That way the model reads the failure and can correct itself, instead of the
    client treating it as a transport fault and giving up on the session.
    """
    return {"content": [{"type": "text", "text": text}], "isError": True}


def _dumps(payload: object) -> str:
    return json.dumps(payload, default=str, ensure_ascii=False)


def _halve_longest_list(
    payload: object,
) -> tuple[object, tuple[str, int, int] | None]:
    """Halve the longest list in the payload, wherever it sits.

    Returns `(payload, (label, kept, original))`, or `(payload, None)` when
    there is no list left to shrink. Structured rather than pre-formatted so the
    caller can report *every* list it shrank: a payload can need several rounds
    across different lists, and naming only the last one told the model that one
    list was trimmed while others had silently lost items too.
    """
    best: tuple[int, list, object, object] | None = None  # (length, list, container, key)

    def walk(node: object, container: object, key: object, depth: int = 0) -> None:
        nonlocal best
        if depth > 8:
            return
        if isinstance(node, list):
            if len(node) > 1 and (best is None or len(node) > best[0]):
                best = (len(node), node, container, key)
            for index, item in enumerate(node):
                walk(item, node, index, depth + 1)
        elif isinstance(node, dict):
            for dict_key, value in node.items():
                walk(value, node, dict_key, depth + 1)

    walk(payload, None, None)
    if best is None:
        return payload, None

    length, target, container, key = best
    kept = target[: max(1, length // 2)]
    label = f"{key}" if isinstance(key, str) else "elementos"
    if container is None:
        return kept, (label, len(kept), length)
    container[key] = kept  # type: ignore[index]
    return payload, (label, len(kept), length)


def _truncate(payload: object) -> tuple[str, list[str]]:
    """Serialize trimming the excess, **never breaking the JSON**.

    Cutting the serialized string at a byte offset splits an object in half and
    the client receives something that does not parse — worse than returning
    less data, because none of it is usable. So the *structure* is reduced
    instead: the longest list is halved until it fits. If it still does not fit
    (a payload with no lists and long fields), a valid object explaining the
    problem is returned rather than a broken fragment.
    """
    # Measured in bytes, not characters. `ensure_ascii=False` means an accented
    # character serializes to two bytes while `len()` counts it as one, so a
    # payload of Spanish text passed a check it had already exceeded.
    text = _dumps(payload)
    if len(text.encode()) <= MAX_RESULT_BYTES:
        return text, []

    # label -> (kept, original). Keyed by label so repeated halvings of the same
    # list collapse into one entry showing the final count against the real
    # original, while a second list that also shrank still gets its own line.
    trimmed: dict[str, tuple[int, int]] = {}
    for _ in range(40):
        payload, what = _halve_longest_list(payload)
        if what is None:
            break
        label, kept, original = what
        trimmed[label] = (kept, trimmed.get(label, (0, original))[1])
        text = _dumps(payload)
        if len(text.encode()) <= MAX_RESULT_BYTES:
            detail = ", ".join(
                f"{kept} de {original} {label}"
                for label, (kept, original) in trimmed.items()
            )
            return text, [
                f"Truncado: se muestran {detail}. Los totales y las sumas de la respuesta "
                "siguen refiriéndose al conjunto completo, no a lo mostrado. "
                "Filtra o pagina para ver el resto."
            ]

    return (
        _dumps(
            {
                "error": "respuesta_demasiado_grande",
                "detail": (
                    f"La respuesta supera el límite de {MAX_RESULT_BYTES} bytes incluso tras recortarla. "
                    "Acota la consulta: filtra, reduce el rango de fechas o pide menos campos."
                ),
                "approximate_bytes": len(text),
            }
        ),
        ["La respuesta era demasiado grande incluso tras recortarla. Pide un subconjunto menor."],
    )


def _role_ok(ctx: ToolContext, tool: Tool) -> bool:
    return _ROLE_LEVEL.get(ctx.role, 0) >= _ROLE_LEVEL[tool.min_role]


def _tool_allowed(ctx: ToolContext, tool: Tool) -> bool:
    """Both gates, and neither widens the other: the credential must carry the
    scope AND the member's role must reach the tool's floor."""
    return tool.scope in ctx.scopes and _role_ok(ctx, tool)


def _visible_tools(ctx: ToolContext) -> list[Tool]:
    return [tool for tool in all_tools() if _tool_allowed(ctx, tool)]


def _resolve_tool(ctx: ToolContext, name: object) -> tuple[Tool | None, dict[str, Any] | None]:
    if not isinstance(name, str):
        return None, _tool_error("Falta el nombre de la herramienta.")

    tool = get_tool(name)
    # A tool the caller may not use is reported as non-existent: the catalogue
    # behind a scope is not enumerable by probing names.
    if tool is None or not _tool_allowed(ctx, tool):
        return None, _tool_error(f"Herramienta desconocida: {name}")
    return tool, None


async def _run_tool(tool: Tool, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    # Validate against input_schema BEFORE touching the handler. The schema
    # travels to the client and the client is not trustworthy; without this the
    # declared types are decoration.
    try:
        tool.validate_args(args)
    except ToolArgumentError as exc:
        return _tool_error(str(exc))

    try:
        result = await tool.handler(ctx, **args)
    except TypeError as exc:
        # Only a TypeError raised *binding the call* is an argument problem, and
        # its traceback is one frame deep — here. Anything deeper came from
        # inside the handler and is a bug in our code.
        #
        # Catching bare TypeError shipped `contacts_list` doing `dict(row)` on a
        # SQLAlchemy object and telling the model "Argumentos inválidos", so it
        # would retry with different arguments forever while the real fault
        # stayed invisible. Misreporting our bug as the caller's mistake is
        # worse than failing loudly.
        if exc.__traceback__ is not None and exc.__traceback__.tb_next is not None:
            logger.warning("MCP tool %s raised TypeError internally", tool.name, exc_info=True)
            return _tool_error(
                f"La herramienta falló con un error interno ({type(exc).__name__}). "
                "No es un problema de tus argumentos; reinténtalo o avisa al administrador."
            )
        return _tool_error(f"Argumentos inválidos: {exc}")
    except DomainError as exc:
        # DomainError.detail is written for the end user: safe and actionable
        # ("La factura ya está emitida"), and it is exactly what lets the model
        # correct its own call.
        logger.info("MCP tool %s -> %s: %s", tool.name, type(exc).__name__, exc.detail)
        return _tool_error(f"Error {exc.status_code}: {exc.detail}")
    except HTTPException as exc:
        logger.info("MCP tool %s -> HTTP %s: %s", tool.name, exc.status_code, exc.detail)
        return _tool_error(f"Error {exc.status_code}: {exc.detail}")
    except PydanticValidationError as exc:
        # Caught before the `ValueError` branch, which it would otherwise land in
        # (`ValidationError` subclasses `ValueError`). Its `str()` renders each
        # failing field together with `input_value=`, echoing back whatever was
        # fed to the model — and tools like `contact_upsert` build their payload
        # by reading the stored record first, so the echo can carry data that
        # came out of the database rather than out of the caller. Harmless with
        # today's fields; the shape is the same one that leaked elsewhere in this
        # module, so it is closed rather than watched.
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or 'raíz'}: {err['msg']}"
            for err in exc.errors()
        )
        logger.info("MCP tool %s -> validation error: %s", tool.name, problems)
        return _tool_error(f"Argumentos inválidos: {problems}")
    except ValueError as exc:
        # Business validation raised by helpers, with a hand-written message.
        # The dangerous one is SQLAlchemy's DBAPIError — which is NOT a
        # ValueError — carrying `[SQL: ...] [parameters: ...]`; it falls to the
        # branch below.
        return _tool_error(str(exc))
    except Exception as exc:
        # Anything else can drag internals along: a DBAPIError's `parameters`
        # block has held a plaintext password in other codebases, and here it
        # would hold customer data. `str(exc)` is NOT returned to the model.
        logger.warning("MCP tool %s failed: %s", tool.name, exc, exc_info=True)
        return _tool_error(
            f"La herramienta falló con un error interno ({type(exc).__name__}). "
            "No es un problema de tus argumentos; reinténtalo o avisa al administrador."
        )

    # The handler that just ran wrote its own semantic audit row (entity
    # "invoice", action "issue", …) — but nothing in it says the actor was an
    # assistant rather than a person in the panel. This second row is what makes
    # "show me everything the assistant did" answerable from the existing audit
    # viewer. Failing to write it must never fail the operation, which already
    # happened.
    if not tool.read_only:
        try:
            await audit(
                ctx.db,
                user_id=ctx.current_user.id,
                entity="mcp_tool",
                entity_id=tool.name,
                action=tool.name,
                after={
                    "arguments": {k: v for k, v in args.items() if k != "confirmation_token"},
                    "confirmed": bool(args.get("confirmation_token")),
                    "grant_id": str(ctx.api_key_id) if ctx.api_key_id else None,
                },
            )
            await ctx.db.commit()
        except Exception:  # noqa: BLE001
            logger.warning("MCP: could not write the audit row for %s", tool.name, exc_info=True)

    notes: list[str] = []
    if isinstance(result, ToolResult):
        notes = [n for n in result.notes if n]
        result = result.data

    text, trunc_notes = _truncate(scrub(result))
    notes.extend(trunc_notes)
    if notes:
        text = f"{text}\n\n" + "\n".join(notes)
    return {"content": [{"type": "text", "text": text}], "isError": False}


async def _handle_initialize(ctx: ToolContext, params: dict[str, Any]) -> dict[str, Any]:
    requested = params.get("protocolVersion")
    version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else PREFERRED_PROTOCOL_VERSION
    return {
        "protocolVersion": version,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        "instructions": INSTRUCTIONS,
    }


async def _handle_ping(ctx: ToolContext, params: dict[str, Any]) -> dict[str, Any]:
    return {}


async def _handle_tools_list(ctx: ToolContext, params: dict[str, Any]) -> dict[str, Any]:
    return {"tools": [tool.to_mcp() for tool in _visible_tools(ctx)]}


async def _handle_tools_call(ctx: ToolContext, params: dict[str, Any]) -> dict[str, Any]:
    tool, err = _resolve_tool(ctx, params.get("name"))
    if err is not None:
        return err
    # Careful with `or {}`: it would turn [] or "" into {} and the tool would
    # run as if no arguments had been passed. Only absence means "no arguments".
    args = params.get("arguments")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return _tool_error("`arguments` debe ser un objeto.")
    return await _run_tool(tool, ctx, args)


_METHODS = {
    "initialize": _handle_initialize,
    "ping": _handle_ping,
    "tools/list": _handle_tools_list,
    "tools/call": _handle_tools_call,
}


def _validate_call(method: object, params: object) -> tuple[int, str] | None:
    """Return (code, message) when the message is not dispatchable."""
    if not isinstance(method, str):
        return (INVALID_REQUEST, "Falta `method`.")
    if method not in _METHODS:
        return (METHOD_NOT_FOUND, f"Método no soportado: {method}")
    if not isinstance(params, dict):
        return (INVALID_PARAMS, "`params` debe ser un objeto.")
    return None


async def dispatch(ctx: ToolContext, message: object) -> dict[str, Any] | None:
    """Process one JSON-RPC message. Returns None when it was a notification."""
    if not isinstance(message, dict):
        return _error(None, INVALID_REQUEST, "El mensaje debe ser un objeto JSON-RPC.")

    method = message.get("method")
    req_id = message.get("id")
    params = message.get("params")
    if params is None:  # absent = no params; [] or "" are invalid and rejected below
        params = {}
    is_notification = "id" not in message

    # A notification (no `id`) never carries a response, not even an error one.
    # That covers `notifications/initialized`, which is not in _METHODS: it
    # falls through as an unknown method and is dropped here, which is what the
    # spec asks for.
    error = _validate_call(method, params)
    if error is not None:
        return None if is_notification else _error(req_id, *error)
    if is_notification:
        return None

    return _ok(req_id, await _METHODS[method](ctx, params))
