"""Payments ledger (GET /treasury/payments) lists every bank movement, not
only the reconciled ones.

Isolated in March 2083 on a dedicated account: every assertion filters by that
date range, so the counts are exact no matter what the rest of the suite put in
the shared database.
"""

import asyncio
import io
import uuid

import pytest

from tests.test_mcp import _rpc

DATE_FROM = "2083-03-01"
DATE_TO = "2083-03-31"
ACCOUNT_NAME = "Cuenta Libro Completo"

_ROWS = [
    ("03/03/2083", "COMISION LIBRO COMPLETO", "-12,30"),
    ("05/03/2083", "COBRO PENDIENTE LIBRO COMPLETO", "900,00"),
    ("05/03/2083", "PAGO PENDIENTE LIBRO COMPLETO", "-310,40"),
    ("07/03/2083", "COBRO SUGERIDO LIBRO COMPLETO", "75,00"),
    ("09/03/2083", "TRASPASO EXCLUIDO LIBRO COMPLETO", "-60,00"),
    ("11/03/2083", "MOVIMIENTO BORRADO LIBRO COMPLETO", "-5,00"),
]


def _force_status(tx_id: str, status: str) -> None:
    """Put a movement in a state only the engine/rules produce (suggested,
    excluded) without depending on what the engine decides for it."""
    from app.db.models.banking import BankTransaction, TxStatus
    from app.db.session import async_session

    async def _update():
        async with async_session() as db:
            tx = await db.get(BankTransaction, uuid.UUID(tx_id))
            tx.status = TxStatus(status)
            await db.commit()

    asyncio.run(_update())


def _ledger(client, **params) -> dict:
    response = client.get("/api/treasury/payments", params={
        "date_from": DATE_FROM, "date_to": DATE_TO, "limit": 200, **params,
    })
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture(scope="module")
def ledger_txs(client, admin):
    """Six movements: one written off (matched), two untouched (unmatched, same
    day), one suggested, one excluded and one soft-deleted."""
    profiles = client.get("/api/banking/profiles").json()
    generic = next(p for p in profiles if p["name"].startswith("Genérico"))
    account = client.post("/api/banking/accounts", json={
        "name": ACCOUNT_NAME, "currency": "EUR",
    }).json()
    body = "".join(f"{day};{concept};{amount}\n" for day, concept, amount in _ROWS)
    result = client.post(
        f"/api/banking/accounts/{account['id']}/import",
        params={"profile_id": generic["id"]},
        files={"file": (
            "libro-completo.csv",
            io.BytesIO(("Fecha;Concepto;Importe\n" + body).encode()),
            "text/csv",
        )},
    )
    assert result.status_code == 200, result.text
    assert result.json()["rows_imported"] == len(_ROWS)

    txs = client.get(
        "/api/banking/transactions", params={"account_id": account["id"], "limit": 100}
    ).json()["items"]
    by_amount = {t["amount"]: t for t in txs}

    writeoff = client.post(
        f"/api/recon/transactions/{by_amount['-12.30']['id']}/match",
        json={"target_type": "writeoff", "writeoff_kind": "bank_fee"},
    )
    assert writeoff.status_code == 200, writeoff.text
    _force_status(by_amount["75.00"]["id"], "suggested")
    _force_status(by_amount["-60.00"]["id"], "excluded")
    deleted = client.delete(f"/api/banking/transactions/{by_amount['-5.00']['id']}")
    assert deleted.status_code == 200, deleted.text
    return by_amount


def test_ledger_lists_unreconciled_movements(client, admin, ledger_txs):
    data = _ledger(client)
    items = data["items"]
    # Five live movements, one row each (the soft-deleted one is gone)
    assert data["total"] == 5
    assert len(items) == 5
    assert all(i["account_name"] == ACCOUNT_NAME for i in items)
    assert "MOVIMIENTO BORRADO LIBRO COMPLETO" not in {i["description"] for i in items}

    pending = next(i for i in items if i["description"] == "COBRO PENDIENTE LIBRO COMPLETO")
    assert pending["id"] == ledger_txs["900.00"]["id"]
    assert pending["transaction_id"] == ledger_txs["900.00"]["id"]
    assert pending["status"] == "unmatched"
    assert pending["tx_status"] == "unmatched"
    assert pending["amount"] == "900.00"
    assert pending["direction"] == "in"
    assert pending["currency"] == "EUR"
    assert pending["target_type"] is None
    assert pending["target_label"] is None
    assert pending["matched_by"] is None
    assert pending["explanation"] is None

    # An outgoing movement without a link reports its amount unsigned, like the
    # applied amount of a reconciled row; the sign lives in `direction`.
    outgoing = next(i for i in items if i["description"] == "PAGO PENDIENTE LIBRO COMPLETO")
    assert (outgoing["amount"], outgoing["direction"]) == ("310.40", "out")

    # The reconciled movement keeps its document row exactly as before
    fee = next(i for i in items if i["description"] == "COMISION LIBRO COMPLETO")
    assert fee["id"] != fee["transaction_id"]  # row id is the link's
    assert fee["transaction_id"] == ledger_txs["-12.30"]["id"]
    assert fee["status"] == "matched"
    assert fee["tx_status"] == "matched_manual"
    assert fee["target_type"] == "writeoff"
    assert fee["target_label"] == "bank_fee"
    assert fee["matched_by"] == "manual"
    assert (fee["amount"], fee["direction"]) == ("12.30", "out")


def test_ledger_status_filter(client, admin, ledger_txs):
    expected = {
        "matched": ["COMISION LIBRO COMPLETO"],
        "suggested": ["COBRO SUGERIDO LIBRO COMPLETO"],
        "unmatched": ["COBRO PENDIENTE LIBRO COMPLETO", "PAGO PENDIENTE LIBRO COMPLETO"],
        "excluded": ["TRASPASO EXCLUIDO LIBRO COMPLETO"],
    }
    for status, concepts in expected.items():
        data = _ledger(client, status=status)
        assert sorted(i["description"] for i in data["items"]) == concepts, status
        assert data["total"] == len(concepts), status
        assert all(i["status"] == status for i in data["items"]), status

    invalid = client.get("/api/treasury/payments", params={"status": "matched_auto"})
    assert invalid.status_code == 422


def test_ledger_direction_filter_and_total(client, admin, ledger_txs):
    incoming = _ledger(client, direction="in")
    assert incoming["total"] == 2
    assert sorted(i["amount"] for i in incoming["items"]) == ["75.00", "900.00"]
    assert all(i["direction"] == "in" for i in incoming["items"])

    outgoing = _ledger(client, direction="out")
    assert outgoing["total"] == 3
    assert sorted(i["amount"] for i in outgoing["items"]) == ["12.30", "310.40", "60.00"]

    # Filters combine, and the total counts the filtered rows
    combined = _ledger(client, direction="out", status="unmatched")
    assert combined["total"] == 1
    assert [i["amount"] for i in combined["items"]] == ["310.40"]


def test_ledger_order_is_stable_across_pages(client, admin, ledger_txs):
    full = _ledger(client)["items"]
    assert [i["date"] for i in full] == sorted((i["date"] for i in full), reverse=True)

    paged = []
    for offset in range(0, 5, 2):
        page = _ledger(client, limit=2, offset=offset)
        assert page["total"] == 5
        paged.extend(page["items"])
    # Two movements share 2083-03-05: paging must neither repeat nor skip one
    assert [i["id"] for i in paged] == [i["id"] for i in full]

    past_the_end = _ledger(client, limit=2, offset=5)
    assert past_the_end["items"] == []
    assert past_the_end["total"] == 5


def test_mcp_tool_lists_unreconciled_movements(client, admin, ledger_txs):
    """The MCP tool wraps the same query: it reports every movement and
    forwards the status filter."""
    import json

    def _call(**arguments):
        payload = _rpc(client, "tools/call", {
            "name": "cubebooks_treasury_payments",
            "arguments": {"date_from": DATE_FROM, "date_to": DATE_TO, "limit": 100, **arguments},
        }).json()["result"]
        assert payload["isError"] is False, payload
        return json.loads(payload["content"][0]["text"])

    everything = _call()
    assert everything["total"] == 5
    assert {i["status"] for i in everything["items"]} == {
        "matched", "suggested", "unmatched", "excluded",
    }
    unmatched = _call(status="unmatched", direction="in")
    assert unmatched["total"] == 1
    assert [i["description"] for i in unmatched["items"]] == ["COBRO PENDIENTE LIBRO COMPLETO"]
