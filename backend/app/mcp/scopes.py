"""Scope catalogue for the MCP surface and the OAuth consent screen.

Two independent limits decide what an assistant can do, and neither can widen
the other:

1. The **scopes** the user ticked on the consent screen (or minted into an API
   key). This is the credential's ceiling and the customer owns it.
2. The **role** of that member in the pinned organization, re-read live from
   `organization_members` on every request. A `readonly` member cannot hand an
   assistant write access by ticking a write scope.

`effective_scopes()` is the intersection, never the union. Writing it as a union
is the bug that makes a read-only member's assistant able to issue invoices.
"""

from app.db.models.users import UserRole

# scope -> (group shown on the consent screen, label in Spanish, writes?)
SCOPE_CATALOGUE: dict[str, dict[str, object]] = {
    "documents:read": {
        "group": "Facturación",
        "label": "Ver facturas, abonos, presupuestos y gastos",
        "writes": False,
    },
    "documents:write": {
        "group": "Facturación",
        "label": "Crear y modificar borradores, emitir y enviar documentos",
        "writes": True,
    },
    "contacts:read": {
        "group": "Contactos y catálogo",
        "label": "Ver clientes, proveedores, servicios e impuestos",
        "writes": False,
    },
    "contacts:write": {
        "group": "Contactos y catálogo",
        "label": "Crear y modificar clientes, proveedores y servicios",
        "writes": True,
    },
    "banking:read": {
        "group": "Banca y tesorería",
        "label": "Ver movimientos bancarios, saldos y conciliación",
        "writes": False,
    },
    "banking:write": {
        "group": "Banca y tesorería",
        "label": "Categorizar movimientos y conciliarlos con documentos",
        "writes": True,
    },
    "accounting:read": {
        "group": "Contabilidad",
        "label": "Ver diario, mayor, balances e informes fiscales",
        "writes": False,
    },
    "accounting:write": {
        "group": "Contabilidad",
        "label": "Crear asientos manuales en el diario",
        "writes": True,
    },
    "projects:read": {
        "group": "Proyectos",
        "label": "Ver proyectos, horas dedicadas y rentabilidad",
        "writes": False,
    },
    "projects:write": {
        "group": "Proyectos",
        "label": "Imputar y aprobar horas, y facturarlas",
        "writes": True,
    },
}

# `payroll:read` used to be offered here and granted nothing: no tool reads it,
# so the consent screen asked for a permission with no effect. A checkbox that
# does nothing is worse than no checkbox — it is the one screen where a click
# hands an assistant the books, and padding it with inert entries teaches people
# to approve it without reading. Put it back together with the tools that need
# it, not before, and note that payroll is the one area where per-employee
# amounts exist: the ledger only carries the aggregate ("Nóminas MM/AAAA" with
# totals per account), which is why nothing nominative reaches a model today.

# A write scope implies its read half. Without this, an assistant granted
# `documents:write` could create an invoice it is not allowed to read back,
# which reads to the model as the write having failed.
_IMPLIES: dict[str, tuple[str, ...]] = {
    "documents:write": ("documents:read",),
    "contacts:write": ("contacts:read",),
    "banking:write": ("banking:read",),
    "accounting:write": ("accounting:read",),
    "projects:write": ("projects:read",),
}

# What each membership role may ever hold, whatever the credential says.
# `readonly` is the load-bearing entry: it is the one role for which the
# ceiling actually removes something.
_READ_SCOPES = frozenset(s for s, meta in SCOPE_CATALOGUE.items() if not meta["writes"])
_ALL_SCOPES = frozenset(SCOPE_CATALOGUE)

_ROLE_CEILING: dict[UserRole, frozenset[str]] = {
    UserRole.readonly: _READ_SCOPES,
    UserRole.accountant: _ALL_SCOPES,
    UserRole.admin: _ALL_SCOPES,
}


def known_scopes() -> frozenset[str]:
    return _ALL_SCOPES


def read_only_scopes() -> list[str]:
    """The default selection on the consent screen when the client expressed no
    preference. A generic MCP client cannot know this API's vocabulary, so it
    asks for everything; granting everything by default is not the answer."""
    return sorted(_READ_SCOPES)


def expand(scopes: object) -> frozenset[str]:
    """Add the read half implied by every write scope, dropping unknowns."""
    granted = {s for s in (scopes or []) if isinstance(s, str) and s in SCOPE_CATALOGUE}
    for scope in list(granted):
        granted.update(_IMPLIES.get(scope, ()))
    return frozenset(granted)


def ceiling_for(role: UserRole) -> frozenset[str]:
    return _ROLE_CEILING.get(role, _READ_SCOPES)


def effective_scopes(granted: object, role: UserRole) -> frozenset[str]:
    """Intersection of what the credential carries and what the role permits.

    Deliberately not a union. A `readonly` member whose token somehow carries
    `documents:write` — because the role changed after consent, or because a
    grant predates a demotion — gets the read half and nothing more.
    """
    return expand(granted) & ceiling_for(role)


def normalize_requested(raw: str | None) -> tuple[list[str], list[str]]:
    """Parse a space-delimited `scope` parameter.

    Returns `(known, unknown)` preserving the client's order and de-duplicating,
    because the consent screen renders scopes in the order they were asked for.
    """
    seen: set[str] = set()
    known: list[str] = []
    unknown: list[str] = []
    for item in (raw or "").split():
        if item in seen:
            continue
        seen.add(item)
        (known if item in SCOPE_CATALOGUE else unknown).append(item)
    return known, unknown


def is_whole_catalogue(scopes: object) -> bool:
    """True when the offered set is the entire catalogue, i.e. the client
    expressed no preference. The consent screen uses it to pre-select only the
    read scopes, and the decision handler uses it as the server-side floor."""
    return set(scopes or []) == _ALL_SCOPES
