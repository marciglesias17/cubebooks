"""Multi-tenancy core: automatic organization scoping at the ORM layer.

Every tenant-scoped model inherits TenantMixin. A ContextVar holds the active
organization for the current request/worker task, and a `do_orm_execute`
listener injects `WHERE organization_id = :current` into every ORM SELECT that
touches a tenant model — so routers don't need (and can't forget) the filter.
Inserts default organization_id from the same ContextVar.

Workers iterate organizations explicitly with `tenant_context(org_id)`.
Bootstrap/maintenance code can bypass scoping with `untenanted()`, which is
deliberately loud in the name — every use is a security-review point.
"""

import uuid
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import event
from sqlalchemy.orm import Mapped, Session, mapped_column, with_loader_criteria

from app.db.base import GUID

_current_org: ContextVar[uuid.UUID | None] = ContextVar("current_org", default=None)
_bypass: ContextVar[bool] = ContextVar("tenant_bypass", default=False)


class TenantMixin:
    organization_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), default=lambda: require_current_org(), index=True, nullable=False
    )


def current_org() -> uuid.UUID | None:
    return _current_org.get()


def require_current_org() -> uuid.UUID:
    org = _current_org.get()
    if org is None:
        raise RuntimeError(
            "No organization in context — set it via tenant_context()/set_current_org()"
        )
    return org


def set_current_org(org_id: uuid.UUID | None) -> None:
    _current_org.set(org_id)


@contextmanager
def tenant_context(org_id: uuid.UUID):
    token = _current_org.set(org_id)
    try:
        yield
    finally:
        _current_org.reset(token)


@contextmanager
def untenanted():
    """Bypass tenant filtering (bootstrap, cross-org worker sweeps). Loud on purpose."""
    token = _bypass.set(True)
    try:
        yield
    finally:
        _bypass.reset(token)


def register_tenant_listener() -> None:
    """Attach the global WHERE-injection listener (idempotent)."""

    @event.listens_for(Session, "do_orm_execute")
    def _add_tenant_criteria(execute_state):
        if not execute_state.is_select or _bypass.get():
            return
        org = _current_org.get()
        if org is None:
            return
        execute_state.statement = execute_state.statement.options(
            with_loader_criteria(
                TenantMixin,
                lambda cls: cls.organization_id == org,
                include_aliases=True,
            )
        )


register_tenant_listener()
