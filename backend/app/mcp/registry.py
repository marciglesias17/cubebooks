"""Catalogue of MCP tools.

Every tool declares the scope it requires and the minimum role of the acting
member.

**The role gate here is the ONLY one on this path.** Tools call the module
handlers in-process, so FastAPI's dependency injection never runs and the
`Depends(require_role(...))` guarding the twin REST endpoint is bypassed. The
scope ladder is the same one `require_role` uses, and `min_role` is expected to
mirror the twin endpoint's guard — but nothing enforces that at runtime except
the declaration itself, which is why `register()` refuses a mutating tool that
omits it.

Tools call the `app/modules/` handlers in-process, never over HTTP: the MCP
server runs inside the same FastAPI app and therefore inside the same tenant
ContextVar, database session and audit path.
"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from fastapi import Request
from jsonschema import Draft202012Validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.users import User, UserRole


class ToolArgumentError(ValueError):
    """A tool's arguments do not satisfy its `input_schema`."""


@dataclass(frozen=True)
class ToolContext:
    """Everything a tool handler needs.

    `scopes` is the effective set already narrowed by the role ceiling, so a
    tool never has to re-derive it. `organization_id` is pinned by the
    credential, not read from `users.active_organization_id` — that column
    belongs to the human's browser session and an assistant must never move it.
    """

    request: Request
    db: AsyncSession
    current_user: User
    organization_id: uuid.UUID
    role: UserRole
    scopes: frozenset[str]
    api_key_id: uuid.UUID | None = None


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    scope: str
    handler: Callable[..., Awaitable[Any]]
    read_only: bool
    destructive: bool = False
    idempotent: bool = False
    title: str | None = None
    # Minimum membership role, mirroring the `require_role(...)` of the twin
    # endpoint. Kept explicit rather than derived from `read_only`: some reads
    # are privileged (payroll) and some writes are not.
    min_role: UserRole = UserRole.readonly
    _validator: Draft202012Validator | None = field(default=None, repr=False, compare=False)

    def validate_args(self, args: dict[str, Any]) -> None:
        """Check `args` against `input_schema` BEFORE calling the handler.

        The schema travels to the client, but the client is not trustworthy: the
        model can send anything and a hostile client will. Without this check
        `additionalProperties: false` and the declared types are documentation.
        The handler signature catches unknown keys (TypeError) but never the
        type of a declared parameter, and a string where an integer was declared
        reaches the query layer.

        It rejects rather than coerces: turning "5" into 5 hides the mistake
        instead of showing the model it got the call wrong.
        """
        if self._validator is None:
            return
        errors = sorted(self._validator.iter_errors(args), key=lambda e: list(e.path))
        if errors:
            first = errors[0]
            where = "/".join(str(p) for p in first.path) or "(raíz)"
            raise ToolArgumentError(f"Argumento inválido en `{where}`: {first.message}")

    def to_mcp(self) -> dict[str, Any]:
        """Representation returned by `tools/list`."""
        return {
            "name": self.name,
            "title": self.title or self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": {
                "readOnlyHint": self.read_only,
                "destructiveHint": self.destructive,
                "idempotentHint": self.idempotent,
                "openWorldHint": False,
            },
        }


_REGISTRY: dict[str, Tool] = {}

# Sentinel: "the author did not say". Distinguishable from an explicit
# UserRole.readonly, which is a deliberate choice and allowed.
_UNSET = object()

EMPTY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}


def register(
    name: str,
    *,
    description: str,
    scope: str,
    input_schema: dict[str, Any] | None = None,
    read_only: bool = True,
    destructive: bool = False,
    idempotent: bool = False,
    title: str | None = None,
    min_role: UserRole | object = _UNSET,
) -> Callable:
    """Register a tool.

    `description` is written for the model, not for a developer: it must say
    WHEN to call the tool, not only what it does. It is the primary signal
    driving tool selection.

    **`min_role` is mandatory on a mutating tool, and this is load-bearing.**
    Tools call the module handlers *in-process*, which means FastAPI's
    dependency injection never runs — so the `Depends(require_role(...))` on the
    twin endpoint is NOT applied on this path. `min_role` is the only role gate
    the MCP has. A silent `readonly` default would let a forgotten declaration
    hand a read-only member the ability to issue invoices, and nothing
    downstream would catch it. Failing at import time is the cheapest place to
    find that.
    """

    def wrapper(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        if name in _REGISTRY:
            raise RuntimeError(f"duplicate MCP tool: {name}")
        role = min_role
        if role is _UNSET:
            if not read_only:
                raise RuntimeError(
                    f"MCP tool {name!r} muta datos y no declara `min_role`. "
                    "En el camino MCP no corre require_role, así que es la única "
                    "puerta de rol: decláralo explícitamente."
                )
            role = UserRole.readonly
        schema = input_schema or EMPTY_SCHEMA
        # Compiled once here, not per call. check_schema also validates that the
        # schema itself is coherent, so a broken tool fails at import time
        # rather than on its first invocation in production.
        Draft202012Validator.check_schema(schema)
        _REGISTRY[name] = Tool(
            name=name,
            description=description,
            input_schema=schema,
            scope=scope,
            handler=fn,
            read_only=read_only,
            destructive=destructive,
            idempotent=idempotent,
            title=title,
            min_role=role,
            _validator=Draft202012Validator(schema),
        )
        return fn

    return wrapper


def get_tool(name: str) -> Tool | None:
    return _REGISTRY.get(name)


def all_tools() -> list[Tool]:
    return sorted(_REGISTRY.values(), key=lambda t: t.name)


def load_tools() -> None:
    """Import the tool modules so they register themselves.

    Deferred on purpose: `app.mcp.tools.*` import the module routers, which in
    turn import `app.mcp` indirectly through nothing today — but the deferral
    keeps that from becoming a cycle the day a router wants a shaping helper.
    """
    from app.mcp.tools import (  # noqa: F401
        accounting,
        banking,
        contacts,
        expenses,
        meta,
        projects,
        sales,
        writes,
    )


# Keys that must never leave through the MCP even when the REST response
# carries them. This is a SAFETY NET, not the primary defense: it matches key
# names only, so a secret embedded inside another field slips through. The
# primary defense is not exposing the endpoint as a tool at all — which is why
# there is no tool for the SMTP/IMAP settings or for the signing links.
#
# `iban` is here because a supplier IBAN in a model's context is the exact
# vector invoice-redirection fraud uses, and no accounting question needs it.
REDACTED_KEYS = frozenset(
    {
        "iban",
        "bic",
        "swift",
        "password",
        "password_hash",
        "secret",
        "secret_key",
        "api_key",
        "api_token",
        "access_token",
        "refresh_token",
        "token_hash",
        "totp_secret",
        "recovery_code",
        "smtp_password",
        "imap_password",
    }
)


def as_dict(value: object) -> dict[str, Any]:
    """Best-effort plain dict from a handler's return value.

    Calling a route handler in-process **skips FastAPI's serialization layer**,
    so `response_model` does not convert anything: a handler declared
    `-> InvoiceOut` hands back the SQLAlchemy `Invoice`. Code that then does
    `result.get("total")` raises, and `json.dumps(default=str)` turns the object
    into its `repr`. Everything that reads fields off a handler result goes
    through here.
    """
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    table = getattr(type(value), "__table__", None)
    if table is not None:
        return {column.name: getattr(value, column.name, None) for column in table.columns}
    return {}


def scrub(value: object, _depth: int = 0) -> object:
    """Normalize to JSON-safe values and recursively strip sensitive keys.

    Pydantic models AND SQLAlchemy instances are expanded before walking, for
    two reasons and the second
    is the one that bites: a model nested inside a dict would not be walked, so
    a sensitive key inside it escapes the filter; and `json.dumps(default=str)`
    turns anything it does not understand into its `repr`, so a response_model
    under a key comes out as "id=UUID('…') number='F-2026-001'" — a string
    instead of fields, which the model cannot query. Calling the handler
    in-process skips FastAPI's serialization layer, so nothing else converts it.

    Decimal is rendered as a 2-decimal string, matching what the REST API emits.
    Money as a float in a model's context is how you get 1234.5600000000001 in
    an answer about an invoice total.
    """
    if _depth > 12:
        return value
    if hasattr(value, "model_dump"):  # Pydantic model
        return scrub(value.model_dump(mode="json"), _depth + 1)
    if getattr(type(value), "__table__", None) is not None:  # SQLAlchemy row
        return scrub(as_dict(value), _depth + 1)
    if isinstance(value, dict):
        return {k: scrub(v, _depth + 1) for k, v in value.items() if k not in REDACTED_KEYS}
    if isinstance(value, (list, tuple)):
        return [scrub(v, _depth + 1) for v in value]
    if isinstance(value, Decimal):
        return f"{value:.2f}"
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


@dataclass
class ToolResult:
    """A tool's payload plus optional notes appended after the JSON."""

    data: Any
    notes: list[str] = field(default_factory=list)
