"""OAuth 2.1 authorization server for MCP clients.

CubeBooks is both the resource server (`/api/mcp`) and its authorization
server. They are separate roles and the code keeps them separate: nothing here
authenticates an MCP call, and nothing in `app/mcp/` issues a token.

Two error shapes, on purpose — which one you get says who the response is for:

* RFC 6749 objects `{"error": ..., "error_description": ...}` on `/register`,
  `/authorize`, `/token` and `/revoke`. Parsed by an OAuth client, never
  rendered to a human.
* A 302 back to the validated `redirect_uri` for every `/authorize` failure that
  happens *after* `client_id` and `redirect_uri` are known good. Returning JSON
  there would strand the user's browser on an API response.
* `{"detail": ...}` for the three endpoints the frontend calls with a session
  cookie, which go through the app's normal handler.

CSRF: the cookie is `SameSite=Lax`, so a cross-site POST does not carry it.
That is the app-wide posture and it covers the decision endpoint, which is the
one endpoint here that acts on the caller's session.
"""

import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit
from app.core.config import get_infra
from app.core.deps import get_current_user_optional_org
from app.core.errors import NotFoundError
from app.core.ratelimit import rate_limit
from app.db.base import utcnow
from app.db.models.oauth import OAuthAuthorizationRequest, OAuthClient, OAuthGrant
from app.db.models.orgs import Organization, OrganizationMember
from app.db.models.users import User
from app.db.session import get_db
from app.mcp import scopes as scope_lib
from app.modules.oauth import service as svc

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/oauth", tags=["OAuth"], include_in_schema=False)


# One message for every way a code can be refused. See _exchange_code.
_CODE_REJECTED = "El código de autorización no es válido o ha caducado."


def _oauth_error(code: str, description: str, status: int = 400) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": code, "error_description": description})


def _redirect_error(redirect_uri: str, code: str, description: str, state: str | None):
    from urllib.parse import urlencode

    params = {"error": code, "error_description": description}
    if state:
        params["state"] = state
    # RFC 9207: name ourselves in the response so the client can detect a mix-up.
    params["iss"] = get_infra().oauth_issuer_url
    joiner = "&" if "?" in redirect_uri else "?"
    return RedirectResponse(f"{redirect_uri}{joiner}{urlencode(params)}", status_code=302)


def build_authorization_server_metadata() -> dict[str, Any]:
    """RFC 8414. The route lives on the app (the RFC fixes the path at the
    issuer root); the payload lives here so it has one owner."""
    issuer = get_infra().oauth_issuer_url
    return {
        "issuer": issuer,
        "authorization_endpoint": f"{issuer}/api/oauth/authorize",
        "token_endpoint": f"{issuer}/api/oauth/token",
        "registration_endpoint": f"{issuer}/api/oauth/register",
        "revocation_endpoint": f"{issuer}/api/oauth/revoke",
        "scopes_supported": sorted(scope_lib.known_scopes()),
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        # Every client here is public and authenticates with PKCE. A secret in a
        # CLI's config directory protects nothing.
        "token_endpoint_auth_methods_supported": ["none"],
        "revocation_endpoint_auth_methods_supported": ["none"],
        "authorization_response_iss_parameter_supported": True,
    }


def build_protected_resource_metadata() -> dict[str, Any]:
    """RFC 9728: which authorization server issues tokens for the MCP endpoint."""
    infra = get_infra()
    return {
        "resource": infra.mcp_public_url.rstrip("/"),
        "authorization_servers": [infra.oauth_issuer_url],
        "scopes_supported": sorted(scope_lib.known_scopes()),
        "bearer_methods_supported": ["header"],
    }


# ---------------------------------------------------------------------------
# Client registration
# ---------------------------------------------------------------------------


class ClientRegistrationIn(BaseModel):
    # RFC 7591 says to ignore unsupported metadata rather than reject it.
    model_config = {"extra": "ignore"}

    redirect_uris: list[str]
    client_name: str | None = Field(default=None, max_length=120)
    client_uri: str | None = Field(default=None, max_length=500)
    grant_types: list[str] | None = None
    response_types: list[str] | None = None
    token_endpoint_auth_method: str | None = None
    scope: str | None = None  # accepted and ignored; scopes are per-request


@router.post("/register", dependencies=[Depends(rate_limit("oauth_register", 10, 3600))])
async def register_client(body: ClientRegistrationIn, request: Request,
                          db: AsyncSession = Depends(get_db)):
    """Anonymous dynamic registration, **loopback and private-use targets only**.

    Unauthenticated is what RFC 7591 requires, and it is safe exactly here: an
    authorization code delivered to loopback or to a private-use scheme reaches
    the machine of the person who consented and nobody else, so not knowing who
    registered the client costs nothing. Everything else is bounded rather than
    trusted — 10/hour/IP, at most 5 redirect URIs, shapes validated, and no
    client secret is ever issued. An https redirect target needs an owner and
    therefore an account: see POST /oauth/clients.
    """
    infra = get_infra()
    if not infra.oauth_dcr_enabled:
        return _oauth_error("not_found", "El registro dinámico está desactivado.", 404)

    if not 1 <= len(body.redirect_uris) <= svc.MAX_REDIRECT_URIS:
        return _oauth_error(
            "invalid_redirect_uri", f"Indica entre 1 y {svc.MAX_REDIRECT_URIS} redirect_uris."
        )

    target, error = svc.classify_redirect_uris(body.redirect_uris)
    if error is not None:
        return _oauth_error("invalid_redirect_uri", error)
    if target == svc.REMOTE:
        return _oauth_error(
            "invalid_redirect_uri",
            "El registro anónimo sólo acepta redirect URIs de loopback o de esquema privado. "
            "Una aplicación con redirect https debe registrarse desde una cuenta de CubeBooks.",
        )

    uri_error = svc.validate_client_uri(body.client_uri)
    if uri_error is not None:
        return _oauth_error("invalid_client_metadata", uri_error)

    # Sanitize first, then reject: the value that must hold no URL is the one
    # that gets stored, and the sanitizer deletes exactly the characters that
    # break a naive check on the raw body.
    name = svc.sanitize_display_text(body.client_name) or "Cliente MCP sin nombre"
    if svc.contains_linkifiable_target(name):
        return _oauth_error(
            "invalid_client_metadata", "client_name no puede contener una URL ni un email."
        )

    if body.grant_types and set(body.grant_types) - {"authorization_code", "refresh_token"}:
        return _oauth_error("invalid_client_metadata", "grant_types no soportados.")
    if body.response_types and set(body.response_types) - {"code"}:
        return _oauth_error("invalid_client_metadata", "Sólo se soporta el response type 'code'.")
    if body.token_endpoint_auth_method and body.token_endpoint_auth_method != "none":
        return _oauth_error(
            "invalid_client_metadata",
            "Los clientes son públicos: token_endpoint_auth_method debe ser 'none'.",
        )

    client = OAuthClient(
        client_id=svc.new_handle(),
        client_name=name,
        client_uri=body.client_uri,
        redirect_uris=list(body.redirect_uris),
        is_seeded=False,
        created_ip=svc.client_ip(request),
    )
    db.add(client)
    await db.commit()
    logger.info("OAuth client registered anonymously: %s (%s)", client.client_id, name)

    return JSONResponse(
        status_code=201,
        content={
            "client_id": client.client_id,
            "client_name": client.client_name,
            "redirect_uris": client.redirect_uris,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
            "client_id_issued_at": int(client.created_at.timestamp()),
        },
    )


class ClientCreateIn(BaseModel):
    # A form, not RFC 7591 metadata: unknown keys are a mistake worth surfacing.
    model_config = {"extra": "forbid"}

    client_name: str = Field(min_length=1, max_length=120)
    redirect_uris: list[str] = Field(min_length=1)
    client_uri: str | None = Field(default=None, max_length=500)


@router.post("/clients", dependencies=[Depends(rate_limit("oauth_client_create", 10, 3600))])
async def create_client(
    body: ClientCreateIn,
    request: Request,
    user: User = Depends(get_current_user_optional_org),
    db: AsyncSession = Depends(get_db),
):
    """The authenticated half of registration: the only way to register a client
    that receives authorization codes at a remote address.

    A separate endpoint rather than a flag on /register, which would be unsafe:
    teaching an endpoint designed to be called without credentials to read the
    session cookie means the owner column records somebody who registered
    nothing.
    """
    if len(body.redirect_uris) > svc.MAX_REDIRECT_URIS:
        return _oauth_error(
            "invalid_redirect_uri", f"Como máximo {svc.MAX_REDIRECT_URIS} redirect_uris."
        )
    _, error = svc.classify_redirect_uris(body.redirect_uris)
    if error is not None:
        return _oauth_error("invalid_redirect_uri", error)

    uri_error = svc.validate_client_uri(body.client_uri)
    if uri_error is not None:
        return _oauth_error("invalid_client_metadata", uri_error)

    name = svc.sanitize_display_text(body.client_name)
    if not name or svc.contains_linkifiable_target(name):
        return _oauth_error(
            "invalid_client_metadata", "client_name no puede estar vacío ni contener una URL."
        )

    existing = (
        await db.execute(
            select(OAuthClient).where(OAuthClient.owner_user_id == user.id)
        )
    ).scalars().all()
    if len(existing) >= svc.MAX_CLIENTS_PER_USER:
        return _oauth_error(
            "invalid_client_metadata",
            f"Puedes registrar hasta {svc.MAX_CLIENTS_PER_USER} aplicaciones. Elimina una primero.",
        )

    client = OAuthClient(
        client_id=svc.new_handle(),
        client_name=name,
        client_uri=body.client_uri,
        redirect_uris=list(body.redirect_uris),
        is_seeded=False,
        owner_user_id=user.id,
        owner_organization_id=user.active_organization_id,
        created_ip=svc.client_ip(request),
    )
    db.add(client)
    # entity_id is String(40) and an OAuth client_id is 43 chars, so the opaque
    # id goes in the JSON and this column gets the row's own UUID (36). Putting
    # the client_id here raises "Data too long" on MySQL — and NOT on the SQLite
    # the tests run against, which ignores VARCHAR lengths entirely.
    await audit(
        db, user_id=user.id, entity="oauth_client", entity_id=str(client.id),
        action="create", after={"client_name": name, "client_id": client.client_id},
    )
    await db.commit()

    return JSONResponse(
        status_code=201,
        content={"detail": "Aplicación registrada", "client_id": client.client_id,
                 "client_name": client.client_name},
    )


@router.get("/clients")
async def list_clients(
    user: User = Depends(get_current_user_optional_org), db: AsyncSession = Depends(get_db)
):
    rows = (
        await db.execute(
            select(OAuthClient)
            .where(OAuthClient.owner_user_id == user.id)
            .order_by(OAuthClient.created_at.desc())
        )
    ).scalars().all()
    return [
        {
            "client_id": c.client_id,
            "client_name": c.client_name,
            "client_uri": c.client_uri,
            "redirect_uris": c.redirect_uris,
            "created_at": c.created_at,
        }
        for c in rows
    ]


@router.post("/clients/{client_id}/delete")
async def delete_client(
    client_id: str,
    user: User = Depends(get_current_user_optional_org),
    db: AsyncSession = Depends(get_db),
):
    """Revoke every live grant explicitly, then delete the client.

    The explicit revoke is not redundant with a cascade: the resource server
    authenticates on `oauth_grants` alone, with no join to `oauth_clients`, so a
    grant that outlived its client would keep working until it expired. It also
    leaves a `revoked_at`, which is what an audit of "when did this stop" reads.

    A client the caller does not own answers 404, not 403: a 403 for a row that
    exists and a 404 for one that does not turns this into a lookup oracle.
    """
    client = (
        await db.execute(
            select(OAuthClient).where(
                OAuthClient.client_id == client_id,
                OAuthClient.owner_user_id == user.id,
            )
        )
    ).scalar_one_or_none()
    if client is None:
        raise NotFoundError("Aplicación no encontrada")

    await db.execute(
        update(OAuthGrant)
        .where(OAuthGrant.client_id == client_id, OAuthGrant.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )
    row_id = str(client.id)
    await db.delete(client)
    await audit(
        db, user_id=user.id, entity="oauth_client", entity_id=row_id, action="delete",
        after={"client_id": client_id},
    )
    await db.commit()
    return {"detail": "Aplicación eliminada"}


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------


@router.get("/authorize", dependencies=[Depends(rate_limit("oauth_authorize", 60, 300))])
async def authorize(
    request: Request,
    response_type: str = Query(default=""),
    client_id: str = Query(default=""),
    redirect_uri: str = Query(default=""),
    scope: str = Query(default=""),
    state: str | None = Query(default=None),
    code_challenge: str = Query(default=""),
    code_challenge_method: str = Query(default=""),
    resource: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    """Validate an authorization request and redirect to the consent screen.

    **The order below is the security-relevant part.** `client_id` and
    `redirect_uri` are checked first and their failure is reported as JSON, not
    by redirecting: every later error is delivered by redirecting to that URI,
    so validating it late — or reporting its failure by redirecting — turns this
    endpoint into an open redirector, and then into one carrying a code.
    """
    if not client_id:
        return _oauth_error("invalid_request", "client_id es obligatorio.")

    client = (
        await db.execute(select(OAuthClient).where(OAuthClient.client_id == client_id))
    ).scalar_one_or_none()
    if client is None:
        return _oauth_error("invalid_client", "client_id desconocido.")

    if not svc.redirect_uri_allowed(client.redirect_uris, redirect_uri):
        return _oauth_error("invalid_request", "redirect_uri no coincide con los registrados.")

    # Also deliberately not redirected, even though the URI has just matched the
    # registered list: reporting this by redirecting would mean delivering the
    # request to the exact destination the check exists to refuse.
    if not svc.client_may_use_redirect(client, redirect_uri):
        logger.warning(
            "OAuth: unowned client %s tried a remote redirect to %s",
            client_id, svc.redirect_host(redirect_uri),
        )
        return _oauth_error(
            "invalid_client",
            "Este cliente no está registrado en una cuenta de CubeBooks y no puede recibir "
            "códigos de autorización en una dirección remota.",
        )

    # From here every error is a 302 back to the validated redirect_uri.
    if response_type != "code":
        return _redirect_error(redirect_uri, "unsupported_response_type", "Sólo se soporta 'code'.", state)
    if code_challenge_method != "S256" or not code_challenge:
        return _redirect_error(
            redirect_uri, "invalid_request", "Se requiere PKCE con code_challenge_method=S256.", state
        )
    if not 43 <= len(code_challenge) <= 128:
        return _redirect_error(redirect_uri, "invalid_request", "code_challenge mal formado.", state)
    # `state` is opaque and client-controlled, and it is stored in a String(500).
    # Unbounded, a longer value reaches the INSERT and MySQL answers "Data too
    # long" — a 500 on an unauthenticated endpoint, and invisible to the test
    # suite because SQLite ignores VARCHAR lengths. Rejected cleanly instead, so
    # a client that sends an oversized state gets an error it can act on.
    # `redirect_uri` needs no equivalent check: it must exactly match a
    # registered value, and registration already bounds it at 500.
    if state is not None and len(state) > svc.MAX_STATE_LENGTH:
        return _redirect_error(
            redirect_uri,
            "invalid_request",
            f"`state` supera los {svc.MAX_STATE_LENGTH} caracteres.",
            None,  # echoing the oversized value back would defeat the check
        )

    expected_resource = get_infra().mcp_public_url.rstrip("/")
    if resource is not None and resource.rstrip("/") != expected_resource:
        return _redirect_error(redirect_uri, "invalid_target", "Recurso desconocido.", state)
    # Exactly one resource is configured, so omitting it is unambiguous and it
    # is defaulted — clients that predate RFC 8707 still work and the grant is
    # still audience-bound.
    resource = expected_resource

    requested, unknown = scope_lib.normalize_requested(scope)
    if unknown:
        return _redirect_error(
            redirect_uri, "invalid_scope", f"Permisos desconocidos: {', '.join(unknown)}.", state
        )
    if len(requested) > svc.MAX_SCOPES_PER_REQUEST:
        return _redirect_error(redirect_uri, "invalid_scope", "Demasiados permisos solicitados.", state)
    if not requested:
        # A generic MCP client cannot know this API's vocabulary, so it asks for
        # nothing. Offer the catalogue; what gets *granted* when the user
        # expresses no preference is decided at the consent step, not here.
        requested = sorted(scope_lib.known_scopes())

    pending = await svc.put_request(
        db,
        client_id=client_id,
        redirect_uri=redirect_uri,
        scopes=requested,
        state=state,
        code_challenge=code_challenge,
        code_challenge_method=code_challenge_method,
        resource=resource,
        created_ip=svc.client_ip(request),
    )
    await db.commit()

    return RedirectResponse(
        f"{get_infra().oauth_consent_url}?request={pending.handle}", status_code=302
    )


@router.get("/authorization-request/{handle}")
async def read_authorization_request(
    handle: str,
    user: User = Depends(get_current_user_optional_org),
    db: AsyncSession = Depends(get_db),
):
    """Everything the consent screen renders.

    `get_current_user_optional_org` and not `get_current_user`: picking an
    organization is part of consenting, so a user without an active one must
    still reach this screen.
    """
    pending = await svc.get_request(db, handle)
    if pending is None:
        raise NotFoundError("Esta solicitud de autorización ha caducado")
    client = (
        await db.execute(
            select(OAuthClient).where(OAuthClient.client_id == pending.client_id)
        )
    ).scalar_one_or_none()
    if client is None:
        raise NotFoundError("Esta solicitud de autorización ha caducado")

    memberships = (
        await db.execute(
            select(OrganizationMember, Organization)
            .join(Organization, Organization.id == OrganizationMember.organization_id)
            .where(OrganizationMember.user_id == user.id)
            .order_by(Organization.name)
        )
    ).all()

    defaulted = scope_lib.is_whole_catalogue(pending.scopes)
    return {
        "scopes_defaulted": defaulted,
        "client": {
            "name": client.client_name,
            "uri": client.client_uri,
            "redirect_host": svc.redirect_host(pending.redirect_uri),
            # The two honest signals this screen has. `name` is free text
            # anyone can register.
            "verified": bool(client.is_seeded),
        },
        "resource": pending.resource,
        "scopes": [
            {
                "scope": s,
                "group": scope_lib.SCOPE_CATALOGUE[s]["group"],
                "label": scope_lib.SCOPE_CATALOGUE[s]["label"],
                "writes": scope_lib.SCOPE_CATALOGUE[s]["writes"],
            }
            for s in pending.scopes
            if s in scope_lib.SCOPE_CATALOGUE
        ],
        "organizations": [
            {"id": str(org.id), "name": org.name, "role": member.role.value}
            for member, org in memberships
        ],
        "active_organization_id": (
            str(user.active_organization_id) if user.active_organization_id else None
        ),
    }


class DecisionIn(BaseModel):
    approve: bool
    organization_id: uuid.UUID | None = None
    # None means "no preference expressed"; [] means "none" and is rejected.
    scopes: list[str] | None = None


@router.post(
    "/authorization-request/{handle}/decision",
    dependencies=[Depends(rate_limit("oauth_decision", 30, 300))],
)
async def decide_authorization_request(
    handle: str,
    body: DecisionIn,
    request: Request,
    user: User = Depends(get_current_user_optional_org),
    db: AsyncSession = Depends(get_db),
):
    """Approve or deny. Returns `redirect_to` rather than a 302, because the
    frontend navigates itself: a fetch() following a redirect to a private-use
    scheme (cursor://) goes nowhere useful."""
    from urllib.parse import urlencode

    pending = await svc.get_request(db, handle)
    if pending is None:
        if await svc.was_decided(db, handle):
            return JSONResponse(
                status_code=409,
                content={"detail": "Esta solicitud de autorización ya fue respondida"},
            )
        raise NotFoundError("Esta solicitud de autorización ha caducado")

    # Fast path only. The atomic claim below is the guarantee.
    if pending.decided_at is not None:
        return JSONResponse(
            status_code=409,
            content={"detail": "Esta solicitud de autorización ya fue respondida"},
        )

    # Deny is handled before any other check: an account that cannot approve
    # must still be able to refuse, and refusing is the safe direction.
    if not body.approve:
        if not await svc.claim_request(db, handle, approved=False, user_id=user.id):
            return JSONResponse(
                status_code=409,
                content={"detail": "Esta solicitud de autorización ya fue respondida"},
            )
        await db.commit()
        params = {
            "error": "access_denied",
            "error_description": "El usuario denegó la solicitud.",
            "iss": get_infra().oauth_issuer_url,
        }
        if pending.state:
            params["state"] = pending.state
        joiner = "&" if "?" in pending.redirect_uri else "?"
        return {"redirect_to": f"{pending.redirect_uri}{joiner}{urlencode(params)}"}

    # Not trusted from the body: this single value decides whose books the
    # assistant can touch.
    if body.organization_id is None:
        return JSONResponse(
            status_code=403, content={"detail": "Elige una organización"}
        )
    membership = (
        await db.execute(
            select(OrganizationMember).where(
                OrganizationMember.user_id == user.id,
                OrganizationMember.organization_id == body.organization_id,
            )
        )
    ).scalar_one_or_none()
    if membership is None:
        return JSONResponse(
            status_code=403, content={"detail": "No eres miembro de esa organización"}
        )

    offered = [s for s in pending.scopes if s in scope_lib.SCOPE_CATALOGUE]
    if body.scopes is None:
        # The read-only floor: the client expressed no preference, so it is
        # offered everything, and silence grants only reads.
        chosen = (
            scope_lib.read_only_scopes()
            if scope_lib.is_whole_catalogue(offered)
            else offered
        )
    else:
        # Intersection only: a user can narrow, never widen.
        wanted = set(body.scopes)
        chosen = [s for s in offered if s in wanted]
    # And never above what this member's role could exercise anyway.
    chosen = sorted(scope_lib.effective_scopes(chosen, membership.role))
    if not chosen:
        return JSONResponse(
            status_code=400, content={"detail": "Selecciona al menos un permiso"}
        )

    # Claimed after the checks that can legitimately fail, so those stay
    # retryable instead of burning the request on a 403.
    if not await svc.claim_request(
        db, handle, approved=True, user_id=user.id, organization_id=body.organization_id
    ):
        return JSONResponse(
            status_code=409,
            content={"detail": "Esta solicitud de autorización ya fue respondida"},
        )

    # The row IS the record of what the user approved; the token endpoint
    # reads the scopes from here and never from the client's request.
    await db.execute(
        update(OAuthAuthorizationRequest)
        .where(OAuthAuthorizationRequest.handle == handle)
        .values(scopes=chosen)
    )
    code = svc.new_handle()
    await svc.attach_code(db, handle, code)
    await audit(
        db, user_id=user.id, entity="oauth_grant", entity_id=str(pending.id),
        action="authorize",
        after={
            "client_id": pending.client_id,
            "organization_id": str(body.organization_id),
            "scopes": chosen,
        },
    )
    await db.commit()

    params = {"code": code, "iss": get_infra().oauth_issuer_url}
    if pending.state:
        params["state"] = pending.state
    joiner = "&" if "?" in pending.redirect_uri else "?"
    return {"redirect_to": f"{pending.redirect_uri}{joiner}{urlencode(params)}"}


# ---------------------------------------------------------------------------
# Token
# ---------------------------------------------------------------------------


@router.post("/token", dependencies=[Depends(rate_limit("oauth_token", 60, 300))])
async def token(
    request: Request,
    grant_type: str = Form(default=""),
    code: str = Form(default=""),
    redirect_uri: str = Form(default=""),
    client_id: str = Form(default=""),
    code_verifier: str = Form(default=""),
    refresh_token: str = Form(default=""),
    resource: str | None = Form(default=None),
    db: AsyncSession = Depends(get_db),
):
    if grant_type == "authorization_code":
        return await _exchange_code(request, db, code, redirect_uri, client_id, code_verifier, resource)
    if grant_type == "refresh_token":
        return await _refresh(request, db, refresh_token, client_id, resource)
    return _oauth_error("unsupported_grant_type", "Usa authorization_code o refresh_token.")


def _token_response(access: str, refresh: str, scopes: list[str]) -> dict[str, Any]:
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": get_infra().oauth_access_token_ttl_seconds,
        "refresh_token": refresh,
        "scope": " ".join(scopes),
    }


async def _exchange_code(request, db, code, redirect_uri, client_id, code_verifier, resource):
    if not code or not code_verifier:
        return _oauth_error("invalid_request", "code y code_verifier son obligatorios.")

    # Atomic single-use. The code is burnt even when a later check fails,
    # which is what the spec wants.
    pending = await svc.consume_code(db, code)
    await db.commit()
    if pending is None:
        return _oauth_error("invalid_grant", "El código de autorización no es válido o ha caducado.")
    # Both are *required*, not "checked if present": treating them as optional
    # lets a caller skip two checks by omitting the fields.
    #
    # All three answer with the SAME message consume_code uses for invalid /
    # expired / already-redeemed. A distinct "PKCE does not match" would confirm
    # to whoever holds a stolen code that the code itself was genuine and
    # unspent — the one bit they cannot otherwise get. The specific reason goes
    # to the log, where it helps us and not them.
    if not client_id or client_id != pending.client_id:
        logger.info("OAuth code exchange: client_id mismatch for %s", pending.client_id)
        return _oauth_error("invalid_grant", _CODE_REJECTED)
    if not redirect_uri or redirect_uri != pending.redirect_uri:
        logger.info("OAuth code exchange: redirect_uri mismatch for %s", pending.client_id)
        return _oauth_error("invalid_grant", _CODE_REJECTED)
    if not svc.verify_pkce(code_verifier, pending.code_challenge, pending.code_challenge_method):
        logger.warning("OAuth code exchange: PKCE verification failed for %s", pending.client_id)
        return _oauth_error("invalid_grant", _CODE_REJECTED)
    if resource is not None and resource.rstrip("/") != (pending.resource or "").rstrip("/"):
        return _oauth_error("invalid_target", "resource no coincide con la solicitud.")

    user = await db.get(User, pending.user_id)
    if user is None or not user.is_active:
        return _oauth_error("invalid_grant", "La cuenta ya no está activa.")
    membership = (
        await db.execute(
            select(OrganizationMember).where(
                OrganizationMember.user_id == user.id,
                OrganizationMember.organization_id == pending.organization_id,
            )
        )
    ).scalar_one_or_none()
    if membership is None:
        return _oauth_error("invalid_grant", "La cuenta ya no es miembro de esa organización.")

    client = (
        await db.execute(select(OAuthClient).where(OAuthClient.client_id == client_id))
    ).scalar_one_or_none()
    if client is None:
        return _oauth_error("invalid_grant", "El cliente ya no existe.")

    # Supersede: a client that re-runs the flow whenever a refresh fails is
    # behaving normally, and without this the user sees the same app three
    # times in their connected list and disconnecting the one they
    # recognise leaves the others alive. Keyed on the organization too, so
    # the same client authorized for a second organization survives.
    await db.execute(
        update(OAuthGrant)
        .where(
            OAuthGrant.client_id == client_id,
            OAuthGrant.user_id == user.id,
            OAuthGrant.organization_id == pending.organization_id,
            OAuthGrant.revoked_at.is_(None),
        )
        .values(revoked_at=utcnow())
    )

    access, access_hash = svc.mint_access_token()
    refresh, refresh_hash = svc.mint_refresh_token()
    infra = get_infra()
    db.add(
        OAuthGrant(
            client_id=client_id,
            user_id=user.id,
            organization_id=pending.organization_id,
            scopes=list(pending.scopes),
            resource=pending.resource,
            access_token_hash=access_hash,
            access_expires_at=svc.token_expiry(infra.oauth_access_token_ttl_seconds),
            refresh_token_hash=refresh_hash,
            refresh_expires_at=svc.token_expiry(
                infra.oauth_refresh_token_ttl_days * 86400
            ),
        )
    )
    await db.execute(
        update(OAuthClient)
        .where(OAuthClient.client_id == client_id)
        .values(last_used_at=utcnow())
    )
    await db.commit()

    logger.info(
        "OAuth grant issued: client=%s user=%s org=%s scopes=%s",
        client_id, user.id, pending.organization_id, pending.scopes,
    )
    return _token_response(access, refresh, list(pending.scopes))


async def _refresh(request, db, refresh_token, client_id, resource):
    if not refresh_token:
        return _oauth_error("invalid_request", "refresh_token es obligatorio.")

    presented = svc.hash_token(refresh_token)
    grant = (
        await db.execute(select(OAuthGrant).where(OAuthGrant.refresh_token_hash == presented))
    ).scalar_one_or_none()

    if grant is None:
        # Reuse detection (RFC 9700): a token that was already rotated away
        # is a sign the old one leaked, so the whole grant dies. Without
        # this, replaying a stolen refresh token is indistinguishable from
        # garbage — the lookup simply misses.
        replayed = (
            await db.execute(
                select(OAuthGrant).where(
                    OAuthGrant.previous_refresh_token_hash == presented
                )
            )
        ).scalar_one_or_none()
        if replayed is not None and replayed.revoked_at is None:
            await db.execute(
                update(OAuthGrant)
                .where(OAuthGrant.id == replayed.id)
                .values(revoked_at=utcnow())
            )
            await db.commit()
            logger.warning("OAuth refresh token reuse detected, grant revoked: %s", replayed.id)
        return _oauth_error("invalid_grant", "El refresh token no es válido o ha caducado.")

    if grant.revoked_at is not None:
        return _oauth_error("invalid_grant", "Esta autorización fue revocada.")
    if grant.refresh_expires_at is None or grant.refresh_expires_at <= utcnow():
        return _oauth_error("invalid_grant", "El refresh token no es válido o ha caducado.")
    if not client_id or client_id != grant.client_id:
        return _oauth_error("invalid_grant", "El refresh token no se emitió para este cliente.")
    if resource is not None and grant.resource and resource.rstrip("/") != grant.resource.rstrip("/"):
        return _oauth_error("invalid_target", "resource no coincide con esta autorización.")

    client = (
        await db.execute(select(OAuthClient).where(OAuthClient.client_id == grant.client_id))
    ).scalar_one_or_none()
    # Revoked rather than merely refused: the grant should not have existed,
    # and leaving it live keeps it in the user's connected apps.
    if client is None or svc.client_holds_an_unowned_remote_redirect(client):
        await db.execute(
            update(OAuthGrant).where(OAuthGrant.id == grant.id).values(revoked_at=utcnow())
        )
        await db.commit()
        return _oauth_error("invalid_grant", "Esta autorización ya no es válida.")

    user = await db.get(User, grant.user_id)
    membership = (
        await db.execute(
            select(OrganizationMember).where(
                OrganizationMember.user_id == grant.user_id,
                OrganizationMember.organization_id == grant.organization_id,
            )
        )
    ).scalar_one_or_none()
    if user is None or not user.is_active or membership is None:
        await db.execute(
            update(OAuthGrant).where(OAuthGrant.id == grant.id).values(revoked_at=utcnow())
        )
        await db.commit()
        return _oauth_error("invalid_grant", "Esta autorización ya no es válida.")

    access, access_hash = svc.mint_access_token()
    new_refresh, new_refresh_hash = svc.mint_refresh_token()
    infra = get_infra()
    # Conditional on the hash we read, and the rowcount is checked below.
    # Unconditional (`WHERE id = ...`) two concurrent refreshes of the SAME
    # token both succeed — neither lookup missed, so reuse detection never
    # fires. That is precisely the signal rotation exists to produce, and its
    # absence is silent: whoever ends up holding the orphaned token later gets a
    # plain invalid_grant with no revocation and no alarm, while the other party
    # keeps rotating.
    result = await db.execute(
        update(OAuthGrant)
        .where(
            OAuthGrant.id == grant.id,
            OAuthGrant.refresh_token_hash == presented,
        )
        .values(
            previous_refresh_token_hash=grant.refresh_token_hash,
            access_token_hash=access_hash,
            access_expires_at=svc.token_expiry(infra.oauth_access_token_ttl_seconds),
            refresh_token_hash=new_refresh_hash,
            # Sliding window: an assistant in daily use keeps working, one
            # abandoned for a month has to be authorized again.
            refresh_expires_at=svc.token_expiry(infra.oauth_refresh_token_ttl_days * 86400),
            last_used_at=utcnow(),
            last_used_ip=svc.client_ip(request),
        )
    )
    if (result.rowcount or 0) == 0:
        # Someone else rotated this exact token between our read and our write.
        # The loser must not walk away with a valid pair: it is now presenting a
        # token that has already been replaced, which is the reuse case. Revoke
        # the grant and say nothing more specific, exactly as the miss path does.
        await db.execute(
            update(OAuthGrant).where(OAuthGrant.id == grant.id).values(revoked_at=utcnow())
        )
        await db.commit()
        logger.warning(
            "OAuth refresh rotation lost a race, grant revoked as reuse: %s", grant.id
        )
        return _oauth_error("invalid_grant", "El refresh token no es válido o ha caducado.")
    await db.commit()
    scopes = list(grant.scopes)

    return _token_response(access, new_refresh, scopes)


@router.post("/revoke", dependencies=[Depends(rate_limit("oauth_revoke", 60, 300))])
async def revoke(
    token: str = Form(default=""),
    token_type_hint: str = Form(default=""),  # accepted and ignored (RFC 7009)
    client_id: str = Form(default=""),
    db: AsyncSession = Depends(get_db),
):
    """Always 200, including for an empty, unknown or already-revoked token:
    telling a caller which tokens exist turns this into an existence oracle.

    Revoking either token of a grant revokes the whole grant, because the user's
    mental model is "disconnect this app", not "invalidate one string".
    """
    if token:
        digest = svc.hash_token(token)
        grant = (
            await db.execute(
                select(OAuthGrant).where(
                    (OAuthGrant.access_token_hash == digest)
                    | (OAuthGrant.refresh_token_hash == digest)
                )
            )
        ).scalar_one_or_none()
        if grant is not None and grant.revoked_at is None:
            if not client_id or client_id == grant.client_id:
                await db.execute(
                    update(OAuthGrant)
                    .where(OAuthGrant.id == grant.id)
                    .values(revoked_at=utcnow())
                )
                await db.commit()
    return {}


# ---------------------------------------------------------------------------
# Connected applications
# ---------------------------------------------------------------------------


@router.get("/connections")
async def list_connections(
    user: User = Depends(get_current_user_optional_org), db: AsyncSession = Depends(get_db)
):
    rows = (
        await db.execute(
            select(OAuthGrant, OAuthClient, Organization)
            .join(OAuthClient, OAuthClient.client_id == OAuthGrant.client_id)
            .outerjoin(Organization, Organization.id == OAuthGrant.organization_id)
            .where(OAuthGrant.user_id == user.id, OAuthGrant.revoked_at.is_(None))
            .order_by(OAuthGrant.created_at.desc())
        )
    ).all()
    return [
        {
            "id": str(grant.id),
            "client_name": client.client_name,
            "organization_id": str(grant.organization_id),
            "organization_name": getattr(org, "name", None),
            "scopes": grant.scopes,
            "created_at": grant.created_at,
            "last_used_at": grant.last_used_at,
        }
        for grant, client, org in rows
    ]


@router.post("/connections/{grant_id}/revoke")
async def revoke_connection(
    grant_id: uuid.UUID,
    user: User = Depends(get_current_user_optional_org),
    db: AsyncSession = Depends(get_db),
):
    """Idempotent. A grant belonging to another user answers the same 404 as one
    that does not exist, so this is not an enumeration oracle."""
    grant = (
        await db.execute(
            select(OAuthGrant).where(
                OAuthGrant.id == grant_id, OAuthGrant.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    if grant is None:
        raise NotFoundError("Conexión no encontrada")
    if grant.revoked_at is None:
        await db.execute(
            update(OAuthGrant).where(OAuthGrant.id == grant.id).values(revoked_at=utcnow())
        )
        await audit(
            db, user_id=user.id, entity="oauth_grant", entity_id=str(grant.id),
            action="revoke",
        )
        await db.commit()
    return {"detail": "Conexión revocada"}
