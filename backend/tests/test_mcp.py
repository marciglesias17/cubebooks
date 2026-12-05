"""MCP endpoint: transport, authentication, the tenant pin and the scope gate.

The test that matters most here is `test_credential_org_does_not_move_the_users_active_org`:
it fixes the design decision that an assistant operates on the organization
pinned in its credential and never touches `users.active_organization_id`,
which is the column the human's browser session reads. Moving it would silently
change the view of whoever has the panel open.
"""

import os
import uuid

import pytest
from sqlalchemy import select

DEV_TOKEN = "test-mcp-dev-token-please-do-not-use-in-prod"
os.environ["CUBEBOOKS_MCP_DEV_TOKEN"] = DEV_TOKEN

MCP_URL = "/api/mcp"
AUTH = {"Authorization": f"Bearer {DEV_TOKEN}"}


def _rpc(client, method, params=None, req_id=1, headers=None):
    body = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        body["params"] = params
    return client.post(MCP_URL, json=body, headers=AUTH if headers is None else headers)


# --------------------------------------------------------------------------
# Transport
# --------------------------------------------------------------------------


def test_get_is_405_because_the_transport_is_stateless(client):
    response = client.get(MCP_URL)
    assert response.status_code == 405
    assert response.headers.get("allow") == "POST"


def test_missing_credential_is_401_with_the_discovery_challenge(client):
    """The WWW-Authenticate header is the entire discovery trigger: it is what
    turns `claude mcp add` with no token into a consent screen."""
    response = client.post(MCP_URL, json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert response.status_code == 401
    challenge = response.headers.get("www-authenticate", "")
    assert challenge.startswith("Bearer ")
    assert "resource_metadata=" in challenge
    assert "/.well-known/oauth-protected-resource" in challenge


def test_unknown_token_is_401(client):
    response = client.post(
        MCP_URL,
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        headers={"Authorization": "Bearer cbk_oat_nope"},
    )
    assert response.status_code == 401


def test_malformed_json_is_a_parse_error_not_a_500(client):
    response = client.post(MCP_URL, content=b"{not json", headers=AUTH)
    assert response.status_code == 200
    assert response.json()["error"]["code"] == -32700


def test_initialize_negotiates_the_protocol_version(client):
    response = _rpc(client, "initialize", {"protocolVersion": "2025-06-18"})
    result = response.json()["result"]
    # A version we know is echoed back rather than overridden.
    assert result["protocolVersion"] == "2025-06-18"
    assert result["capabilities"]["tools"] == {"listChanged": False}
    assert "instructions" in result

    unknown = _rpc(client, "initialize", {"protocolVersion": "1999-01-01"})
    assert unknown.json()["result"]["protocolVersion"] == "2026-07-28"


def test_notification_gets_202_and_no_body(client):
    """A message with no `id` never carries a response, not even an error one —
    which covers notifications/initialized, absent from the method table."""
    response = client.post(
        MCP_URL, json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=AUTH
    )
    assert response.status_code == 202
    assert response.content == b""


def test_unknown_method_is_method_not_found(client):
    response = _rpc(client, "tools/nope")
    assert response.json()["error"]["code"] == -32601


def test_batch_returns_one_response_per_request(client):
    response = client.post(
        MCP_URL,
        json=[
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        ],
        headers=AUTH,
    )
    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [1, 2]


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------


def test_tools_list_is_non_empty_and_well_formed(client):
    tools = _rpc(client, "tools/list").json()["result"]["tools"]
    assert tools
    names = {t["name"] for t in tools}
    assert "cubebooks_whoami" in names
    for tool in tools:
        assert tool["inputSchema"]["type"] == "object"
        assert set(tool["annotations"]) >= {
            "readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"
        }
        # An irreversible tool must never claim to be read-only: the annotation
        # is what a client uses to decide whether to prompt.
        if tool["annotations"]["destructiveHint"]:
            assert tool["annotations"]["readOnlyHint"] is False


def test_whoami_reports_the_pinned_organization(client):
    response = _rpc(client, "tools/call", {"name": "cubebooks_whoami", "arguments": {}})
    payload = response.json()["result"]
    assert payload["isError"] is False
    text = payload["content"][0]["text"]
    assert "organization" in text
    assert "today" in text


def test_unknown_tool_is_a_result_not_a_transport_error(client):
    """A tool failure must reach the model as content it can react to, not as a
    JSON-RPC error the client treats as a broken connection."""
    payload = _rpc(client, "tools/call", {"name": "nope", "arguments": {}}).json()["result"]
    assert payload["isError"] is True
    assert "desconocida" in payload["content"][0]["text"]


def test_arguments_are_validated_against_the_schema_before_the_handler(client):
    """`limit` is declared integer. A string must be rejected here, not coerced
    and not passed through to the query layer."""
    payload = _rpc(
        client,
        "tools/call",
        {"name": "cubebooks_invoices_list", "arguments": {"limit": "50"}},
    ).json()["result"]
    assert payload["isError"] is True
    assert "Argumento inválido" in payload["content"][0]["text"]


def test_unknown_argument_is_rejected(client):
    payload = _rpc(
        client,
        "tools/call",
        {"name": "cubebooks_invoices_list", "arguments": {"nonexistent": 1}},
    ).json()["result"]
    assert payload["isError"] is True


def test_invoices_list_matches_the_rest_endpoint(client, admin):
    """The tool must not disagree with the API it wraps: same filtered total.

    `admin` logs the shared session client in, which the REST half needs; the
    MCP half authenticates with its own bearer and ignores the cookie.
    """
    rest = client.get("/api/invoices?limit=1").json()
    payload = _rpc(
        client, "tools/call", {"name": "cubebooks_invoices_list", "arguments": {"limit": 1}}
    ).json()["result"]
    assert payload["isError"] is False
    assert f'"total": {rest["total"]}' in payload["content"][0]["text"]


# --------------------------------------------------------------------------
# Scope and role gates
# --------------------------------------------------------------------------


def test_scope_gate_hides_tools_and_refuses_them_identically(client):
    """A tool the caller lacks the scope for is reported as non-existent, so the
    catalogue behind a scope cannot be enumerated by probing names."""
    from app.db.models.users import UserRole
    from app.mcp.protocol import _resolve_tool, _visible_tools
    from app.mcp.registry import ToolContext

    ctx = ToolContext(
        request=None,
        db=None,
        current_user=None,
        organization_id=uuid.uuid4(),
        role=UserRole.admin,
        scopes=frozenset({"documents:read"}),
    )
    visible = {t.name for t in _visible_tools(ctx)}
    assert "cubebooks_invoices_list" in visible
    assert "cubebooks_accounting_journal" not in visible

    tool, err = _resolve_tool(ctx, "cubebooks_accounting_journal")
    assert tool is None
    assert "desconocida" in err["content"][0]["text"]


def test_readonly_role_cannot_hold_a_write_scope(client):
    """The ceiling is an intersection, not a union: a readonly member whose
    credential carries a write scope gets the read half and nothing more."""
    from app.db.models.users import UserRole
    from app.mcp.scopes import effective_scopes

    granted = ["documents:write", "accounting:write"]
    assert effective_scopes(granted, UserRole.readonly) == frozenset(
        {"documents:read", "accounting:read"}
    )
    accountant = effective_scopes(granted, UserRole.accountant)
    assert "documents:write" in accountant
    assert "documents:read" in accountant  # the write scope implies its read half


# --------------------------------------------------------------------------
# The design invariant
# --------------------------------------------------------------------------


@pytest.mark.anyio
async def test_credential_org_does_not_move_the_users_active_org(client):
    """An MCP call must never write `users.active_organization_id`.

    That column is the human's browser state. An assistant that moved it would
    change the view of whoever has the panel open — the failure that once looked
    like data loss in this system.
    """
    from app.db.models.users import User
    from app.db.session import async_session
    from app.db.tenancy import untenanted

    async with async_session() as db:
        with untenanted():
            user = (await db.execute(select(User))).scalars().first()
            before = user.active_organization_id

    _rpc(client, "tools/call", {"name": "cubebooks_whoami", "arguments": {}})
    _rpc(client, "tools/call", {"name": "cubebooks_invoices_list", "arguments": {"limit": 1}})

    async with async_session() as db:
        with untenanted():
            user = (await db.execute(select(User).where(User.id == user.id))).scalars().first()
            assert user.active_organization_id == before


def test_sensitive_keys_never_leave_through_a_tool(client):
    """`scrub` is a safety net over the shaping that already omits these, but it
    is the one that keeps holding when a handler grows a new field."""
    from app.mcp.registry import scrub

    cleaned = scrub(
        {
            "legal_name": "Acme SL",
            "iban": "AD1200012030200359100100",
            "nested": [{"smtp_password": "hunter2", "ok": 1}],
        }
    )
    assert cleaned == {"legal_name": "Acme SL", "nested": [{"ok": 1}]}


def test_decimals_are_rendered_as_two_decimal_strings(client):
    """Money as a float is how an answer about an invoice total ends up wrong in
    the second decimal."""
    from decimal import Decimal

    from app.mcp.registry import scrub

    assert scrub({"total": Decimal("1234.5")}) == {"total": "1234.50"}


def test_a_browser_session_cookie_does_not_authenticate_the_mcp(client, admin):
    """The MCP executes accounting operations from a JSON body. If the session
    cookie worked here, any page the user visits could drive their books —
    CSRF with the whole ledger as the target. Only the Authorization header is
    accepted, and `admin` has already logged this shared client in."""
    response = client.post(MCP_URL, json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert response.status_code == 401


def test_the_dev_token_is_refused_in_production(client, monkeypatch):
    """The static development token exists so the tool surface can be exercised
    before OAuth. It must be inert in prod regardless of the env var."""
    import app.core.config as config_module
    from app.mcp import principal

    infra = config_module.get_infra()
    monkeypatch.setattr(infra, "environment", "prod")
    try:
        response = client.post(
            MCP_URL, json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=AUTH
        )
        assert response.status_code == 401
    finally:
        monkeypatch.undo()
    assert principal.DEV_TOKEN_ENV == "CUBEBOOKS_MCP_DEV_TOKEN"


def test_every_tool_name_fits_the_audit_column(client):
    """The MCP layer writes `entity_id=tool.name`. A name longer than the column
    would only fail on MySQL, so the bound is asserted here instead."""
    from app.db.models.documents import AuditLog
    from app.mcp.registry import all_tools

    limit = AuditLog.__table__.columns["entity_id"].type.length
    for tool in all_tools():
        assert len(tool.name) <= limit, f"{tool.name} ({len(tool.name)}) > String({limit})"


def test_every_read_tool_survives_being_called(client, admin):
    """Call EVERY read-only tool once and assert none blows up internally.

    This exists because four tools were smoke-tested by hand and the other
    twenty were assumed to work. Two of them did not: `contacts_list` and
    `contact_get` did `dict(row)` on a SQLAlchemy object and raised
    "'Contact' object is not iterable" the first time anyone called them in
    production.

    A domain error (404 on a made-up id, 422 on an impossible filter) is a fine
    outcome — that is the tool answering. An *internal* error is not, and its
    message is distinctive, so this asserts on that and stays useful as tools
    are added.
    """
    # Seed one row of each kind the listing tools iterate. Without this the test
    # is worthless: a list tool over an empty table never enters its loop, so
    # the very bug this exists for (`dict(row)` on the ORM object inside that
    # loop) is never reached. The first version of this test passed against the
    # broken code for exactly that reason.
    client.post(
        "/api/contacts",
        json={"kind": "customer", "legal_name": "Contacto sonda MCP", "country": "AD"},
    )

    from app.mcp.registry import all_tools

    # Minimal plausible values, by argument name. A random UUID is expected to
    # produce a clean 404, which is a pass.
    samples = {
        "year": 2026,
        "invoice_id": str(uuid.uuid4()),
        "quote_id": str(uuid.uuid4()),
        "expense_id": str(uuid.uuid4()),
        "contact_id": str(uuid.uuid4()),
        "project_id": str(uuid.uuid4()),
        "account_code": "430",
        "query": "a",
        "kind": None,  # filled from the schema's enum below
    }

    failures = []
    for tool in all_tools():
        if not tool.read_only:
            continue
        schema = tool.input_schema
        args = {}
        for name in schema.get("required", []):
            spec = schema.get("properties", {}).get(name, {})
            if "enum" in spec:
                args[name] = spec["enum"][0]
            elif name in samples and samples[name] is not None:
                args[name] = samples[name]
            elif spec.get("type") == "integer":
                args[name] = 1
            else:
                args[name] = "a"

        payload = _rpc(
            client, "tools/call", {"name": tool.name, "arguments": args}
        ).json()["result"]
        text = payload["content"][0]["text"]
        if payload["isError"] and "error interno" in text:
            failures.append(f"{tool.name}: {text[:160]}")

    assert not failures, "herramientas que fallan internamente:\n" + "\n".join(failures)
