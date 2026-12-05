"""AI reconciliation suggestions for the residual (Phase 3b).

The Anthropic call is monkeypatched — these tests exercise the worker logic
(residual selection, batching, AIJob ledger, idempotency, merge-preserve) and
the accept path, never the real API. Isolated account names keep the shared DB
clean; the endpoint gate is checked with a fake queue (no Redis needed).
"""

import uuid
from datetime import date
from decimal import Decimal

from app.modules.ai import recon_suggest

RECON = "/api/recon"


def _account(client, name: str) -> dict:
    a = client.post("/api/banking/accounts", json={"name": name, "currency": "EUR"})
    assert a.status_code == 201, a.text
    return a.json()


async def _add_tx(account_id: str, amount: str, counterparty: str, descr: str) -> str:
    from app.db.models.banking import BankTransaction, TxSourceFormat
    from app.db.session import async_session

    async with async_session() as db:
        tx = BankTransaction(
            id=uuid.uuid4(), bank_account_id=uuid.UUID(account_id), booking_date=date(2043, 4, 1),
            amount=Decimal(amount), currency="EUR", counterparty_name=counterparty,
            description=descr, dedupe_hash=uuid.uuid4().hex, source_format=TxSourceFormat.manual,
        )
        db.add(tx)
        await db.commit()
        return str(tx.id)


def _tx(client, tx_id: str, account_id: str) -> dict:
    items = client.get(
        "/api/banking/transactions", params={"account_id": account_id, "limit": 500}
    ).json()["items"]
    return next(t for t in items if t["id"] == tx_id)


def _links(client, tx_id: str) -> list[dict]:
    return client.get(f"{RECON}/transactions/{tx_id}/links").json()


def _fake_model(calls: list):
    """A stand-in for the Anthropic call: Wise → bank fee, else → none."""
    async def _call(system, movements, model):
        calls.append([m["tx_id"] for m in movements])
        out = []
        for m in movements:
            blob = f"{m['counterparty']} {m['description']}".lower()
            if "wise" in blob:
                out.append(recon_suggest.PostingSuggestion(
                    tx_id=m["tx_id"], kind="writeoff.bank_fee", confidence=90,
                    reason="wise service charge", human_summary="Comisión de Wise"))
            elif "fx" in blob or "cambio" in blob:
                out.append(recon_suggest.PostingSuggestion(
                    tx_id=m["tx_id"], kind="writeoff.fx_difference", confidence=88,
                    reason="fx fee", human_summary="Comisión de cambio"))
            elif "socio" in blob:
                out.append(recon_suggest.PostingSuggestion(
                    tx_id=m["tx_id"], kind="advisory.shareholder_draw", confidence=55,
                    reason="named person", human_summary="Posible retirada de socio"))
            else:
                out.append(recon_suggest.PostingSuggestion(
                    tx_id=m["tx_id"], kind="none", confidence=10,
                    reason="unclear", human_summary="No está claro"))
        return recon_suggest.PostingBatch(suggestions=out), 120, 30
    return _call


def _fake_disamb_none():
    """Disambiguation stub that never picks — so movements routed to it (a
    coincidental same-amount doc in the shared DB) get a harmless skip marker."""
    async def _call(system, movements, model):
        return recon_suggest.DisambiguationBatch(picks=[
            recon_suggest.DisambiguationPick(
                tx_id=m["tx_id"], chosen_candidate_id=None, confidence=0, human_summary="—")
            for m in movements
        ]), 5, 2
    return _call


async def _no_candidates(db, tx):
    """Force posting mode (no same-amount document exists) regardless of what the
    shared test DB holds, so posting-flow assertions stay deterministic."""
    return []


async def _add_expense(contact_id: str, total: str, issue: str, number: str) -> str:
    from app.db.models.expenses import Expense, ExpenseStatus
    from app.db.session import async_session

    async with async_session() as db:
        e = Expense(
            id=uuid.uuid4(), contact_id=uuid.UUID(contact_id), total=Decimal(total),
            subtotal=Decimal(total), tax_total=Decimal("0"), issue_date=date.fromisoformat(issue),
            supplier_invoice_number=number, status=ExpenseStatus.pending,
        )
        db.add(e)
        await db.commit()
        return str(e.id)


async def test_ai_annotates_residual_and_accept(client, admin, monkeypatch):
    from app.db.session import async_session

    account = _account(client, "AI Recon A")
    # Odd amounts so none coincidentally matches an open document (→ posting mode)
    fee_id = await _add_tx(account["id"], "-2.03", "Wise", "Wise Charges for: TRANSFER-0000001")
    draw_id = await _add_tx(account["id"], "-6800.00", "Socio Demo", "Se ha enviado dinero a Socio Demo")
    misc_id = await _add_tx(account["id"], "-41.37", "Random Merchant", "Compra varios")

    calls: list = []
    monkeypatch.setattr(recon_suggest, "_call_posting", _fake_model(calls))
    monkeypatch.setattr(recon_suggest, "_call_disambiguation", _fake_disamb_none())
    monkeypatch.setattr("app.modules.recon.engine.load_candidates", _no_candidates)

    async with async_session() as db:
        result = await recon_suggest.run_ai_recon_suggest(db, uuid.UUID(account["id"]))
    assert result == "annotated=2", result           # fee + draw; the misc "none" is dropped
    assert len(calls) == 1 and len(calls[0]) == 3      # one batch, three movements

    # Wise fee → an accept-able AI write-off suggestion
    fee = _tx(client, fee_id, account["id"])
    assert fee["status"] == "suggested"
    ai = next(s for s in fee["suggestions"] if s.get("source") == "ai")
    assert ai["target_type"] == "writeoff" and ai["writeoff_kind"] == "bank_fee"
    assert ai["advisory"] is False and ai["human_summary"] == "Comisión de Wise"

    # Owner draw → advisory only (no write-off kind, not directly acceptable)
    draw = _tx(client, draw_id, account["id"])
    adv = next(s for s in draw["suggestions"] if s.get("source") == "ai")
    assert adv["target_type"] == "advisory" and adv["advisory"] is True
    assert adv["writeoff_kind"] is None

    # "none" leaves the movement unmatched with only a hidden skip marker
    misc = _tx(client, misc_id, account["id"])
    assert misc["status"] == "unmatched"
    assert all(s.get("skip") for s in (misc["suggestions"] or []))

    # An AIJob was recorded for the batch (suggest_match, with tokens + cost)
    jobs = client.get("/api/ai/jobs").json()
    items = jobs["items"] if isinstance(jobs, dict) else jobs
    job = next(j for j in items if j["kind"] == "suggest_match")
    assert job["status"] == "done" and job["tokens_in"] == 120

    # Idempotent: a second pass skips ALL rows (actionable + skip-marked) — no
    # new model call and no re-billing.
    calls.clear()
    async with async_session() as db:
        assert await recon_suggest.run_ai_recon_suggest(db, uuid.UUID(account["id"])) == "annotated=0"
    assert calls == []

    # Accept the AI write-off → posts it and stamps the match as AI
    accept = client.post(f"{RECON}/transactions/{fee_id}/match", json={
        "target_type": "writeoff", "writeoff_kind": "bank_fee", "from_ai": True,
    })
    assert accept.status_code == 200, accept.text
    links = _links(client, fee_id)
    assert links[0]["matched_by"] == "ai"
    assert links[0]["target_type"] == "writeoff"


async def test_bulk_accept_ai_writeoffs_by_kind(client, admin, monkeypatch):
    from app.db.session import async_session

    account = _account(client, "AI Bulk A")
    f1 = await _add_tx(account["id"], "-0.06", "Wise", "Wise card charge")
    f2 = await _add_tx(account["id"], "-2.35", "Wise", "Wise transfer charge")
    fx = await _add_tx(account["id"], "-1.23", "Bank", "FX cambio fee")
    adv = await _add_tx(account["id"], "-503.19", "Socio Demo", "Se ha enviado dinero a Socio Demo")

    monkeypatch.setattr(recon_suggest, "_call_posting", _fake_model([]))
    monkeypatch.setattr(recon_suggest, "_call_disambiguation", _fake_disamb_none())
    monkeypatch.setattr("app.modules.recon.engine.load_candidates", _no_candidates)
    async with async_session() as db:
        await recon_suggest.run_ai_recon_suggest(db, uuid.UUID(account["id"]))

    # Bulk-accept ONLY bank fees above the confidence floor
    resp = client.post(f"{RECON}/ai/accept-writeoffs", json={
        "writeoff_kind": "bank_fee", "min_confidence": 80, "account_id": account["id"],
    })
    assert resp.status_code == 200, resp.text
    assert resp.json()["accepted"] == 2
    assert resp.json()["total"] == "2.41"          # 0.06 + 2.35

    for tid in (f1, f2):                            # the two fees → AI write-offs
        links = _links(client, tid)
        assert links[0]["matched_by"] == "ai" and links[0]["writeoff_kind"] == "bank_fee"
    assert _links(client, fx) == []                # different kind, untouched
    assert _links(client, adv) == []               # advisory is never bulk-accepted

    # Re-running is a no-op (the fees are already matched)
    again = client.post(f"{RECON}/ai/accept-writeoffs", json={
        "writeoff_kind": "bank_fee", "min_confidence": 80, "account_id": account["id"]})
    assert again.json()["accepted"] == 0

    # A too-high threshold accepts nothing
    none = client.post(f"{RECON}/ai/accept-writeoffs", json={
        "writeoff_kind": "fx_difference", "min_confidence": 95, "account_id": account["id"]})
    assert none.json()["accepted"] == 0            # fx confidence 88 < 95


async def test_ai_disambiguates_recurring_document(client, admin, monkeypatch):
    from app.db.session import async_session

    account = _account(client, "AI Disamb A")
    google = client.post("/api/contacts", json={
        "kind": "supplier", "legal_name": "GOOGLE CLOUD EMEA LIMITED"}).json()
    # Two open expenses of the SAME odd amount from the same supplier
    e1 = await _add_expense(google["id"], "33.71", "2024-07-31", "5028849739")
    e2 = await _add_expense(google["id"], "33.71", "2024-06-20", "5010107525")
    # The bank descriptor doesn't resemble the contact — only the model can link them
    tx = await _add_tx(account["id"], "-33.71", "GOOGLE GSUITE_R", "Tarjeta debito")

    calls: list = []

    async def fake_disamb(system, movements, model):
        calls.append(movements)
        picks = []
        for m in movements:
            cid = m["candidates"][0]["id"]  # candidates arrive sorted by date proximity
            picks.append(recon_suggest.DisambiguationPick(
                tx_id=m["tx_id"], chosen_candidate_id=cid, confidence=82,
                human_summary="Factura de Google de julio 2024"))
        return recon_suggest.DisambiguationBatch(picks=picks), 200, 40

    monkeypatch.setattr(recon_suggest, "_call_disambiguation", fake_disamb)
    monkeypatch.setattr(recon_suggest, "_call_posting", _fake_model([]))   # unused here

    async with async_session() as db:
        assert await recon_suggest.run_ai_recon_suggest(db, uuid.UUID(account["id"])) == "annotated=1"

    # The same-amount expenses were offered to the model as candidates
    assert len(calls) == 1
    cand_ids = {c["id"] for c in calls[0][0]["candidates"]}
    assert {e1, e2} <= cand_ids

    # The movement now carries a one-click document suggestion (not a vague note)
    txd = _tx(client, tx, account["id"])
    ai = next(s for s in txd["suggestions"] if s.get("source") == "ai")
    assert ai["kind"] == "disambiguation"
    assert ai["target_type"] == "expense"
    assert ai["target_id"] in (e1, e2)
    assert ai["human_summary"] == "Factura de Google de julio 2024"

    # Accepting posts through the normal expense path, stamped as an AI match
    accept = client.post(f"{RECON}/transactions/{tx}/match", json={
        "target_type": ai["target_type"], "target_id": ai["target_id"], "from_ai": True,
    })
    assert accept.status_code == 200, accept.text
    links = _links(client, tx)
    assert links[0]["matched_by"] == "ai"
    assert links[0]["target_id"] == ai["target_id"]


async def test_disambiguation_routes_by_vendor_across_amounts(client, admin, monkeypatch):
    from app.db.session import async_session
    from app.modules.recon.engine import Candidate

    account = _account(client, "AI Disamb B")
    id1, id2 = uuid.uuid4(), uuid.uuid4()

    async def _cands(db, tx):
        # Same supplier, DIFFERENT amounts — neither equals the movement's 24.21
        return [
            Candidate("expense", id1, "28114", None, "SUPPORTPAL LIMITED", None,
                      Decimal("21.25"), date(2025, 1, 13)),
            Candidate("expense", id2, "27776", None, "SUPPORTPAL LIMITED", None,
                      Decimal("29.62"), date(2024, 12, 13)),
        ]

    monkeypatch.setattr("app.modules.recon.engine.load_candidates", _cands)

    calls: list = []

    async def fake(system, movements, model):
        calls.append(movements)
        return recon_suggest.DisambiguationBatch(picks=[
            recon_suggest.DisambiguationPick(
                tx_id=m["tx_id"], chosen_candidate_id=m["candidates"][0]["id"],
                confidence=55, human_summary="Factura de Supportpal (importe convertido)")
            for m in movements
        ]), 150, 30

    monkeypatch.setattr(recon_suggest, "_call_disambiguation", fake)
    monkeypatch.setattr(recon_suggest, "_call_posting", _fake_model([]))

    # Card charge in USD → EUR; the supplier is only in the description
    tx = await _add_tx(account["id"], "-24.21", "",
                       "Transaccion con tarjeta 24.95 USD Supportpal ISLEWORTH")
    async with async_session() as db:
        assert await recon_suggest.run_ai_recon_suggest(db, uuid.UUID(account["id"])) == "annotated=1"

    # The supplier's documents were offered even though NO amount equals 24.21
    assert {c["id"] for c in calls[0][0]["candidates"]} == {str(id1), str(id2)}
    ai = next(s for s in _tx(client, tx, account["id"])["suggestions"] if s.get("source") == "ai")
    assert ai["kind"] == "disambiguation"
    assert ai["target_id"] in {str(id1), str(id2)}


async def test_ai_suggest_endpoint_gate_and_enqueue(client, admin, monkeypatch):
    account = _account(client, "AI Recon B")

    # Disabled by default → 422
    assert client.post(f"{RECON}/ai-suggest").status_code == 422

    # Enable and enqueue with a fake queue (no Redis in tests)
    class _Job:
        job_id = "job-xyz"

    class _Queue:
        async def enqueue_job(self, *a, **k):
            return _Job()

    async def _fake_get_arq():
        return _Queue()

    monkeypatch.setattr("app.core.queue.get_arq", _fake_get_arq)
    try:
        enabled = client.put("/api/settings/values/ai", json={"recon_suggest_enabled": True})
        assert enabled.status_code == 200, enabled.text
        resp = client.post(f"{RECON}/ai-suggest", params={"account_id": account["id"]})
        assert resp.status_code == 200, resp.text
        assert resp.json()["enqueued"] is True
    finally:
        client.put("/api/settings/values/ai", json={})
