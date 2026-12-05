"""CubeBooks API entrypoint."""

import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

from app.core.config import get_infra
from app.core.errors import DomainError, domain_error_handler
from app.db.base import Base
from app.db.session import engine
from app.mcp import router as mcp_router
from app.modules.accounting.router import router as accounting_router
from app.modules.admin.router import router as admin_router
from app.modules.ai.router import router as ai_router
from app.modules.audit.router import router as audit_router
from app.modules.auth.router import router as auth_router
from app.modules.auth.router import users_router
from app.modules.banking.router import router as banking_router
from app.modules.banking.wizard import router as banking_wizard_router
from app.modules.catalog.router import router as catalog_router
from app.modules.communications.router import router as communications_router
from app.modules.contacts.router import router as contacts_router
from app.modules.contracts.public import router as contracts_public_router
from app.modules.contracts.router import router as contracts_router
from app.modules.expenses.router import router as expenses_router
from app.modules.exports.router import router as exports_router
from app.modules.invoicing.router import router as invoicing_router
from app.modules.invoicing.share import router as share_router
from app.modules.oauth.router import (
    build_authorization_server_metadata,
    build_protected_resource_metadata,
)
from app.modules.oauth.router import router as oauth_router
from app.modules.orgs.router import router as orgs_router
from app.modules.payroll.router import router as payroll_router
from app.modules.projects.billing import router as project_billing_router
from app.modules.projects.reports import router as project_reports_router
from app.modules.projects.router import router as projects_router
from app.modules.projects.time import router as project_time_router
from app.modules.quotes.router import router as quotes_router
from app.modules.recon.router import router as recon_router
from app.modules.recurring.router import router as recurring_router
from app.modules.reports.commercial import router as analytics_commercial_router
from app.modules.reports.finance import router as analytics_finance_router
from app.modules.reports.router import router as reports_router
from app.modules.search.router import router as search_router
from app.modules.services.router import router as services_router
from app.modules.settings.router import router as settings_router
from app.modules.treasury.router import router as treasury_router
from app.seeds import run_seeds


@asynccontextmanager
async def lifespan(app: FastAPI):
    # MySQL schema belongs to the migrations (python -m app.db.migrate runs before
    # the API starts). SQLite (local dev, tests) keeps creating its tables on boot.
    if engine.dialect.name == "sqlite":
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    await run_seeds()
    yield


# Swagger UI replaced by Scalar at /api/docs (same OpenAPI schema)
app = FastAPI(
    title="CubeBooks", version="0.1.0", lifespan=lifespan,
    docs_url=None, redoc_url=None, openapi_url="/api/openapi.json",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_infra().cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_exception_handler(DomainError, domain_error_handler)


@app.exception_handler(IntegrityError)
async def integrity_error_handler(_: Request, __: IntegrityError):
    """DB constraint races (duplicate unique key inserted between a pre-check and
    the commit) surface as a clean 409 instead of a 500."""
    return JSONResponse(status_code=409, content={"detail": "Conflict: resource already exists"})


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """Defense-in-depth headers on every response. nosniff stops browsers from
    MIME-sniffing a stored document (e.g. an uploaded SVG) into active content."""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


@app.middleware("http")
async def audit_writes(request: Request, call_next):
    """Structural audit trail: record EVERY mutating request (method + route +
    actor + org + status) so no write endpoint can escape the log. Semantic
    audit() calls inside endpoints still provide rich before/after detail.

    Runs in a copied context, so the tenant ContextVar and request-scoped session
    are gone after call_next — the actor is decoded from the cookie and the org
    is read from request.state (stashed by get_current_user)."""
    response = await call_next(request)
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return response
    # The MCP endpoint is exempt: every JSON-RPC call is a POST, so this would
    # write one row per message saying only "POST /api/mcp" — no actor before
    # the credential is resolved and no clue what was done. The tools call the
    # module handlers in-process, so the semantic audit() inside each mutating
    # handler still fires with the real entity and the real action.
    if request.url.path.startswith("/api/mcp"):
        return response
    try:
        import jwt as _pyjwt

        from app.core.security import decode_token
        from app.db.models.documents import AuditLog
        from app.db.session import async_session
        from app.db.tenancy import tenant_context

        user_id = None
        token = request.cookies.get("access_token")
        if token:
            try:
                user_id = uuid.UUID(decode_token(token, "access")["sub"])
            except (_pyjwt.PyJWTError, KeyError, ValueError):
                user_id = None
        org_id = getattr(request.state, "org_id", None)
        route = request.scope.get("route")
        path = getattr(route, "path", None) or request.url.path

        async with async_session() as db:
            with tenant_context(org_id):
                db.add(AuditLog(
                    user_id=user_id, entity="http", entity_id=None,
                    action=request.method,
                    after={"path": path, "status": response.status_code},
                ))
                await db.commit()
    except Exception:
        # Auditing must never break the actual response.
        pass
    return response


api_prefix = "/api"
for router in (
    auth_router, users_router, admin_router, orgs_router, settings_router, catalog_router, contacts_router,
    invoicing_router, share_router, expenses_router, exports_router, ai_router, banking_router,
    banking_wizard_router, recon_router,
    reports_router, analytics_finance_router, analytics_commercial_router, accounting_router,
    treasury_router, recurring_router, payroll_router, project_time_router, project_billing_router,
    project_reports_router, projects_router, services_router, quotes_router,
    contracts_router, contracts_public_router,
    search_router, audit_router, communications_router,
    mcp_router, oauth_router,
):
    app.include_router(router, prefix=api_prefix)


# The two discovery documents sit at the HOST root, not under /api: RFC 9728 and
# RFC 8414 fix their paths there, and a client that cannot find them cannot
# learn that an authorization flow exists. Registered on the app rather than on
# the router for the same reason — the router carries the /api prefix.
#
# Caddy needs a matching rule (see Caddyfile): without it these paths fall into
# the catch-all and are served by Next.js as a 404.
@app.get("/.well-known/oauth-protected-resource/api/mcp", include_in_schema=False)
@app.get("/.well-known/oauth-protected-resource", include_in_schema=False)
async def oauth_protected_resource():
    return build_protected_resource_metadata()


@app.get("/.well-known/oauth-authorization-server", include_in_schema=False)
@app.get("/.well-known/openid-configuration", include_in_schema=False)
async def oauth_authorization_server():
    """The OIDC-named alias serves the same document: some clients only look for
    that path. This is NOT an OpenID provider — no id_token, no userinfo."""
    return build_authorization_server_metadata()


@app.get("/api/health")
async def health():
    return {"status": "ok"}


@app.get("/api/docs", include_in_schema=False)
async def scalar_docs():
    from scalar_fastapi import get_scalar_api_reference

    return get_scalar_api_reference(
        openapi_url=app.openapi_url,
        title="CubeBooks API",
    )
