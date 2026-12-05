"""Write tools and the preview→confirm gate on irreversible operations.

The load-bearing test is `test_issue_without_a_token_does_not_move_the_series`:
issuing an invoice burns a number from a fiscal series and that number never
comes back, so "called without confirmation" must mean "wrote nothing", not
"wrote something and warned".

Uses fiscal year 2071 and its own series so it cannot collide with the other
files sharing the session database.
"""

import os
import uuid

import pytest
from sqlalchemy import select

DEV_TOKEN = "test-mcp-dev-token-please-do-not-use-in-prod"
os.environ["CUBEBOOKS_MCP_DEV_TOKEN"] = DEV_TOKEN

MCP_URL = "/api/mcp"
AUTH = {"Authorization": f"Bearer {DEV_TOKEN}"}
YEAR = 2071


class _FakeRedis:
    """Enough of the Redis surface for the confirmation store."""

    def __init__(self):
        self.data: dict[str, str] = {}
        self.broken = False

    async def setex(self, key, ttl, value):
        if self.broken:
            raise ConnectionError("redis down")
        self.data[key] = value

    async def get(self, key):
        if self.broken:
            raise ConnectionError("redis down")
        return self.data.get(key)

    async def getdel(self, key):
        """The real client has GETDEL and `consume` prefers it; the fake must
        too, or the test exercises the fallback instead of the shipped path."""
        if self.broken:
            raise ConnectionError("redis down")
        return self.data.pop(key, None)

    async def delete(self, key):
        self.data.pop(key, None)

    async def incr(self, key):
        return 1

    async def expire(self, key, seconds):
        return True


@pytest.fixture(scope="module")
def fake_redis():
    import app.core.deps as deps
    import app.mcp.confirm as confirm_module

    fake = _FakeRedis()
    original = deps.get_redis
    confirm_module.get_redis = lambda: fake
    yield fake
    confirm_module.get_redis = original


def _call(client, name, arguments):
    response = client.post(
        MCP_URL,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
              "params": {"name": name, "arguments": arguments}},
        headers=AUTH,
    )
    assert response.status_code == 200, response.text
    return response.json()["result"]


def _text(result) -> str:
    return result["content"][0]["text"]


@pytest.fixture(scope="module")
def series(client, admin):
    """A dedicated sales series so issuing here cannot disturb the counter other
    test files assert on. Its own prefix keeps the numbers unmistakable."""
    response = client.post(
        "/api/catalog/series",
        json={"doc_type": "invoice", "prefix": f"MCP{YEAR}-", "next_number": 1,
              "year_reset": False, "is_default": False},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.fixture(scope="module")
def draft(client, admin, series):
    """A contact, a tax and a draft invoice to operate on."""
    contact = client.post(
        "/api/contacts",
        json={"kind": "customer", "legal_name": f"Cliente MCP {YEAR}", "country": "AD"},
    )
    assert contact.status_code == 201, contact.text
    contact_id = contact.json()["id"]

    taxes = client.get("/api/catalog/taxes").json()
    tax_id = taxes[0]["id"] if isinstance(taxes, list) and taxes else None

    invoice = client.post(
        "/api/invoices",
        json={
            "kind": "invoice",
            "contact_id": contact_id,
            "series_id": series,
            "lines": [
                {"description": "Servicio de prueba", "qty": 1, "unit_price": "100.00",
                 **({"tax_id": tax_id} if tax_id else {})}
            ],
        },
    )
    assert invoice.status_code == 201, invoice.text
    return {"contact_id": contact_id, "invoice_id": invoice.json()["id"]}


# --------------------------------------------------------------------------
# The gate
# --------------------------------------------------------------------------


def test_issue_without_a_token_returns_a_preview_and_writes_nothing(client, draft, fake_redis):
    result = _call(client, "cubebooks_invoice_issue", {"invoice_id": draft["invoice_id"]})
    assert result["isError"] is False
    body = _text(result)
    assert "confirmation_required" in body
    assert "confirmation_token" in body

    # Still a draft: nothing was issued.
    invoice = client.get(f"/api/invoices/{draft['invoice_id']}").json()
    assert invoice["status"] == "draft"
    assert invoice["full_number"] in (None, "")


@pytest.mark.anyio
async def test_issue_without_a_token_does_not_move_the_series(client, draft, fake_redis):
    """The assertion that matters: a preview call must not consume a number."""
    from app.db.models.catalog import NumberSeries
    from app.db.session import async_session

    async with async_session() as db:
        before = {
            s.id: s.next_number
            for s in (await db.execute(select(NumberSeries))).scalars().all()
        }

    _call(client, "cubebooks_invoice_issue", {"invoice_id": draft["invoice_id"]})

    async with async_session() as db:
        after = {
            s.id: s.next_number
            for s in (await db.execute(select(NumberSeries))).scalars().all()
        }
    assert after == before


def test_a_token_for_another_invoice_is_refused(client, draft, fake_redis):
    """The token is bound to the arguments, so a confirmation obtained for one
    document cannot be spent on another."""
    import json

    preview = json.loads(
        _text(_call(client, "cubebooks_invoice_issue", {"invoice_id": draft["invoice_id"]}))
    )
    token = preview["confirmation_token"]

    # A second REAL invoice, not a made-up id: with both documents existing, the
    # only thing standing between the token and the wrong document is the
    # fingerprint. (A random UUID would 404 on the re-read and never reach it.)
    other = client.post(
        "/api/invoices",
        json={"kind": "invoice", "contact_id": draft["contact_id"],
              "lines": [{"description": "Otra", "qty": 1, "unit_price": 5}]},
    ).json()
    result = _call(
        client,
        "cubebooks_invoice_issue",
        {"invoice_id": other["id"], "confirmation_token": token},
    )
    assert result["isError"] is True
    assert "operación distinta" in _text(result)


def test_a_token_is_single_use(client, draft, fake_redis):
    import json

    preview = json.loads(
        _text(_call(client, "cubebooks_invoice_issue", {"invoice_id": draft["invoice_id"]}))
    )
    token = preview["confirmation_token"]
    args = {"invoice_id": draft["invoice_id"], "confirmation_token": token}

    first = _call(client, "cubebooks_invoice_issue", args)
    assert first["isError"] is False, _text(first)  # actually issued

    second = _call(client, "cubebooks_invoice_issue", args)
    assert second["isError"] is True
    assert "no existe o ha caducado" in _text(second)


def test_an_invented_token_is_refused(client, draft, fake_redis):
    result = _call(
        client,
        "cubebooks_invoice_void",
        {"invoice_id": draft["invoice_id"], "confirmation_token": "made-up"},
    )
    assert result["isError"] is True
    assert "no existe o ha caducado" in _text(result)


def test_confirmation_fails_closed_when_redis_is_down(client, draft, fake_redis):
    """The rate limiter fails OPEN on the same outage; this must fail CLOSED.
    A Redis blip must not become "irreversible operations run unconfirmed"."""
    fake_redis.broken = True
    try:
        result = _call(
            client,
            "cubebooks_invoice_void",
            {"invoice_id": draft["invoice_id"], "confirmation_token": "anything"},
        )
        assert result["isError"] is True
        assert "NO se ha ejecutado" in _text(result)
    finally:
        fake_redis.broken = False


# --------------------------------------------------------------------------
# Reversible writes
# --------------------------------------------------------------------------


def test_contact_upsert_does_not_blank_the_fields_you_omit(client, draft, fake_redis):
    """ContactIn is a full replacement, so a partial update has to read first.
    Without that, editing the phone silently clears the address and the IBAN."""
    contact_id = draft["contact_id"]
    client.put(
        f"/api/contacts/{contact_id}",
        json={
            "kind": "customer", "legal_name": f"Cliente MCP {YEAR}", "country": "AD",
            "city": "Andorra la Vella", "payment_terms_days": 45,
        },
    )

    result = _call(
        client,
        "cubebooks_contact_upsert",
        {"contact_id": contact_id, "phone": "+376 000 111"},
    )
    assert result["isError"] is False

    after = client.get(f"/api/contacts/{contact_id}").json()
    assert after["phone"] == "+376 000 111"
    assert after["city"] == "Andorra la Vella"      # preserved
    assert after["payment_terms_days"] == 45        # preserved


def test_contact_upsert_refuses_to_touch_the_iban(client, fake_redis):
    """Changing a supplier's bank account is the classic invoice-redirection
    fraud. The tool has no `iban` property at all, so the schema rejects it
    before any handler runs."""
    result = _call(
        client,
        "cubebooks_contact_upsert",
        {"legal_name": "Proveedor", "kind": "supplier", "iban": "AD1200012030200359100100"},
    )
    assert result["isError"] is True
    assert "Argumento inválido" in _text(result)


def test_draft_create_does_not_issue(client, draft, fake_redis):
    result = _call(
        client,
        "cubebooks_invoice_draft_create",
        {
            "contact_id": draft["contact_id"],
            "lines": [{"description": "Otra línea", "qty": 2, "unit_price": 50}],
        },
    )
    assert result["isError"] is False
    import json

    created = json.loads(_text(result))
    assert created["status"] == "draft"
    assert not created.get("full_number")


# --------------------------------------------------------------------------
# Role ceiling on writes
# --------------------------------------------------------------------------


def test_readonly_member_sees_no_write_tools(client):
    from app.db.models.users import UserRole
    from app.mcp.protocol import _visible_tools
    from app.mcp.registry import ToolContext
    from app.mcp.scopes import effective_scopes

    scopes = effective_scopes(["documents:write", "contacts:write"], UserRole.readonly)
    ctx = ToolContext(
        request=None, db=None, current_user=None,
        organization_id=uuid.uuid4(), role=UserRole.readonly, scopes=scopes,
    )
    names = {t.name for t in _visible_tools(ctx)}
    assert "cubebooks_invoices_list" in names
    assert not any(n for n in names if "issue" in n or "upsert" in n or "delete" in n)


def test_a_write_leaves_a_trail_that_says_it_came_from_the_assistant(client, draft, fake_redis):
    """The handler writes its own audit row, but nothing in it distinguishes the
    assistant from a person clicking in the panel. The `mcp_tool` row is what
    makes "what did the assistant do" answerable."""
    _call(
        client,
        "cubebooks_bank_transaction_categorize",
        {"transaction_id": str(uuid.uuid4())},
    )  # may fail on a missing tx; the successful path below is what we assert

    result = _call(
        client,
        "cubebooks_contact_upsert",
        {"contact_id": draft["contact_id"], "trade_name": "Rastro auditoría"},
    )
    assert result["isError"] is False

    entries = client.get("/api/audit?limit=50").json()
    rows = entries["items"] if isinstance(entries, dict) else entries
    assert any(
        row.get("entity") == "mcp_tool" and row.get("action") == "cubebooks_contact_upsert"
        for row in rows
    ), rows


def test_a_mutating_tool_cannot_be_registered_without_a_role():
    """Calling handlers in-process bypasses FastAPI's dependency injection, so
    the `Depends(require_role(...))` on the twin endpoint never runs. `min_role`
    is the ONLY role gate on this path — a forgotten declaration would default a
    write tool to `readonly` and hand a read-only member the ability to issue
    invoices, with nothing downstream to catch it.
    """
    import pytest as _pytest

    from app.mcp.registry import register

    with _pytest.raises(RuntimeError, match="min_role"):

        @register(
            "tool_de_prueba_sin_rol",
            description="x",
            scope="documents:write",
            read_only=False,
        )
        async def _tool(ctx):  # pragma: no cover - never registered
            return {}


def test_every_mutating_tool_requires_more_than_readonly(client):
    """And the declarations that exist are actually above the floor."""
    from app.db.models.users import UserRole
    from app.mcp.registry import all_tools

    weak = [t.name for t in all_tools() if not t.read_only and t.min_role == UserRole.readonly]
    assert not weak, f"herramientas que escriben con rol mínimo readonly: {weak}"


# --------------------------------------------------------------------------
# Findings from the security review
# --------------------------------------------------------------------------


@pytest.fixture
def own_default_series(client, admin, series):
    """Make this file's dedicated series the organization default, then restore.

    The fix under test resolves the ORG DEFAULT series, so the test has to point
    that default at its own series — otherwise it consumes numbers from the
    shared one and the smoke tests collide on `full_number`. Rewinding the
    counter afterwards is NOT a valid alternative: the numbers are already
    spent, so rewinding produces a duplicate on the next issue.
    """
    import asyncio

    from sqlalchemy import select

    from app.db.models.catalog import NumberSeries, SeriesDocType
    from app.db.session import async_session

    async def _swap():
        async with async_session() as db:
            rows = (
                await db.execute(
                    select(NumberSeries).where(NumberSeries.doc_type == SeriesDocType.invoice)
                )
            ).scalars().all()
            previous = [r.id for r in rows if r.is_default]
            for row in rows:
                row.is_default = str(row.id) == str(series)
            await db.commit()
            return previous

    async def _restore(previous):
        async with async_session() as db:
            rows = (
                await db.execute(
                    select(NumberSeries).where(NumberSeries.doc_type == SeriesDocType.invoice)
                )
            ).scalars().all()
            for row in rows:
                row.is_default = row.id in previous
            await db.commit()

    previous = asyncio.run(_swap())
    yield
    asyncio.run(_restore(previous))


def test_a_draft_created_by_mcp_can_actually_be_issued(
    client, draft, fake_redis, series, own_default_series
):
    """The flagship flow. `create_invoice` copies `series_id` verbatim, so a
    draft built without one gets NULL and `issue` refuses it forever. The whole
    draft→issue chain was dead and the other tests missed it because their
    fixture passes a series by hand."""
    import json

    created = json.loads(
        _text(
            _call(
                client,
                "cubebooks_invoice_draft_create",
                {
                    "contact_id": draft["contact_id"],
                    "lines": [{"description": "Emisible", "qty": 1, "unit_price": 10}],
                },
            )
        )
    )
    assert created.get("series_id"), "el borrador nació sin serie: no se podrá emitir"

    preview = json.loads(
        _text(_call(client, "cubebooks_invoice_issue", {"invoice_id": created["id"]}))
    )
    result = _call(
        client,
        "cubebooks_invoice_issue",
        {"invoice_id": created["id"], "confirmation_token": preview["confirmation_token"]},
    )
    assert result["isError"] is False, _text(result)
    assert json.loads(_text(result))["full_number"]


def test_changing_the_printed_payment_method_needs_confirmation(client, draft, fake_redis):
    """The string lands verbatim in the customer-facing PDF and the endpoint
    works on issued invoices, so an ungated call is invoice-redirection fraud
    one prompt injection away."""
    import json

    result = _call(
        client,
        "cubebooks_invoice_payment_method_set",
        {"invoice_id": draft["invoice_id"], "payment_method": "Transferencia — AD12 0001 …"},
    )
    body = json.loads(_text(result))
    assert body["status"] == "confirmation_required"
    # The preview must show the literal text that will be printed.
    assert "AD12 0001" in body["preview"]["quedaria_impreso_como"]

    invoice = client.get(f"/api/invoices/{draft['invoice_id']}").json()
    assert invoice["payment_method"] != "Transferencia — AD12 0001 …"


def test_the_send_preview_shows_the_address_it_will_actually_use(client, fake_redis, series):
    """Showing "(el email registrado del cliente)" let a changed contact email
    redirect the document past an approval the human had already given."""
    import json

    contact = client.post(
        "/api/contacts",
        json={"kind": "customer", "legal_name": "Destinatario real",
              "country": "AD", "email": "real@example.com"},
    ).json()
    invoice = client.post(
        "/api/invoices",
        json={"kind": "invoice", "contact_id": contact["id"], "series_id": series,
              "lines": [{"description": "x", "qty": 1, "unit_price": 1}]},
    ).json()

    preview = json.loads(
        _text(_call(client, "cubebooks_invoice_send", {"invoice_id": invoice["id"]}))
    )
    assert preview["preview"]["destinatario"] == "real@example.com"
    token = preview["confirmation_token"]

    # Changing the contact's email must invalidate the approval, not silently
    # redirect the document.
    _call(
        client,
        "cubebooks_contact_upsert",
        {"contact_id": contact["id"], "email": "attacker@evil.example"},
    )
    result = _call(
        client,
        "cubebooks_invoice_send",
        {"invoice_id": invoice["id"], "confirmation_token": token},
    )
    assert result["isError"] is True
    assert "operación distinta" in _text(result)


def test_a_document_that_changed_invalidates_its_approval(client, fake_redis, series):
    """The token binds what the preview SHOWED, not just the invoice id.

    Otherwise the human approves "total 1.234,56, borrador" and, if the document
    moves inside the five-minute window, the confirm issues something else
    entirely while the token still matches.
    """
    import json

    contact = client.post(
        "/api/contacts",
        json={"kind": "customer", "legal_name": "Cliente TOCTOU", "country": "AD"},
    ).json()
    invoice = client.post(
        "/api/invoices",
        json={"kind": "invoice", "contact_id": contact["id"], "series_id": series,
              "lines": [{"description": "Original", "qty": 1, "unit_price": 100}]},
    ).json()

    preview = json.loads(
        _text(_call(client, "cubebooks_invoice_issue", {"invoice_id": invoice["id"]}))
    )
    token = preview["confirmation_token"]

    # The panel (or anything else) edits the draft while the human is deciding.
    client.put(
        f"/api/invoices/{invoice['id']}",
        json={"kind": "invoice", "contact_id": contact["id"], "series_id": series,
              "lines": [{"description": "Cambiado", "qty": 1, "unit_price": 9999}]},
    )

    result = _call(
        client,
        "cubebooks_invoice_issue",
        {"invoice_id": invoice["id"], "confirmation_token": token},
    )
    assert result["isError"] is True
    assert "operación distinta" in _text(result)

    invoice_after = client.get(f"/api/invoices/{invoice['id']}").json()
    assert invoice_after["status"] == "draft"  # nothing was issued


def test_changing_a_contacts_fiscal_identity_needs_confirmation(client, fake_redis):
    """Legal name, NRT and address are printed on the invoice PDF as the
    customer's fiscal identity, and PDFs render live — so changing one rewrites
    the legal content of invoices that are already issued."""
    import json

    contact = client.post(
        "/api/contacts",
        json={"kind": "customer", "legal_name": "Identidad Original SL",
              "tax_id": "A-700001", "country": "AD"},
    ).json()

    gated = _call(
        client,
        "cubebooks_contact_upsert",
        {"contact_id": contact["id"], "legal_name": "Otra Sociedad SL"},
    )
    body = json.loads(_text(gated))
    assert body["status"] == "confirmation_required"
    assert body["preview"]["cambios"]["legal_name"]["antes"] == "Identidad Original SL"
    assert client.get(f"/api/contacts/{contact['id']}").json()["legal_name"] == "Identidad Original SL"

    # A contact detail is NOT gated: it changes nothing already on paper.
    plain = _call(
        client, "cubebooks_contact_upsert", {"contact_id": contact["id"], "phone": "+376 111 222"}
    )
    assert plain["isError"] is False
    assert client.get(f"/api/contacts/{contact['id']}").json()["phone"] == "+376 111 222"

    # And with the token it goes through.
    done = _call(
        client,
        "cubebooks_contact_upsert",
        {
            "contact_id": contact["id"],
            "legal_name": "Otra Sociedad SL",
            "confirmation_token": body["confirmation_token"],
        },
    )
    assert done["isError"] is False, _text(done)
    assert client.get(f"/api/contacts/{contact['id']}").json()["legal_name"] == "Otra Sociedad SL"
