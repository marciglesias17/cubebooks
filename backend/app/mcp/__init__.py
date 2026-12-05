"""MCP server: a single JSON-RPC endpoint dispatching to a registry of tools.

Not a REST module. `POST /api/mcp` takes a JSON-RPC 2.0 body and answers with
one JSON response; `GET` is 405 because the transport is stateless and there is
no server-to-client stream. Hidden from the OpenAPI schema: these are not
endpoints for API consumers and listing them in Scalar would be misleading.
"""

import json
import logging

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_infra
from app.core.ratelimit import rate_limit
from app.db.session import get_db
from app.mcp import protocol
from app.mcp.principal import AuthError, build_context
from app.mcp.registry import load_tools

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/mcp", tags=["MCP"], include_in_schema=False)

load_tools()


def _resource_metadata_url() -> str:
    """Where the 401 points a client so it can discover the authorization
    server. This header is the entire discovery trigger: it is what turns
    `claude mcp add --transport http cubebooks <url>` with no token into a
    browser consent screen."""
    return f"{get_infra().oauth_issuer_url}/.well-known/oauth-protected-resource/api/mcp"


def _unauthorized(detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=401,
        content={"detail": detail},
        headers={
            "WWW-Authenticate": (
                f'Bearer resource_metadata="{_resource_metadata_url()}"'
            )
        },
    )


@router.get("")
async def mcp_get() -> Response:
    """No server-to-client stream in stateless mode.

    No auth dependency: there is nothing to authorize on a 405, and requiring a
    credential to learn the method is unsupported only obscures the answer.
    """
    return Response(status_code=405, headers={"Allow": "POST"})


@router.post("", dependencies=[Depends(rate_limit("mcp", 120, 60))])
async def mcp_post(request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    infra = get_infra()
    if not infra.mcp_enabled:
        return JSONResponse(status_code=404, content={"detail": "Not found"})

    raw = await request.body()
    try:
        message = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JSONResponse(
            status_code=200,
            content=protocol._error(None, protocol.PARSE_ERROR, "JSON mal formado."),
        )

    try:
        ctx = await build_context(request, db)
    except AuthError as exc:
        return _unauthorized(exc.detail)

    # A batch is a JSON array. A batch of only notifications produces no
    # responses at all, which is a 202 with no body rather than an empty array.
    if isinstance(message, list):
        if not message:
            return JSONResponse(
                status_code=200,
                content=protocol._error(None, protocol.INVALID_REQUEST, "Lote vacío."),
            )
        responses = []
        for item in message:
            reply = await protocol.dispatch(ctx, item)
            if reply is not None:
                responses.append(reply)
        if not responses:
            return Response(status_code=202)
        return JSONResponse(status_code=200, content=responses)

    reply = await protocol.dispatch(ctx, message)
    if reply is None:
        return Response(status_code=202)
    return JSONResponse(status_code=200, content=reply)
