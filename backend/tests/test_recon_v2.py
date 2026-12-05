"""Reconciliation engine v2 tests: internal transfer pairing, grouped matching,
learned counterparty aliases, historical/settled mode and legal-suffix name
normalization.

The suite shares one SQLite DB across modules, so everything here lives in
isolated far-future fiscal years (2070-2074) on dedicated bank accounts, with
odd-cent amounts that never collide with documents from other modules. Every
/recon/run call is scoped to one of this module's accounts.
"""

import uuid
from datetime import date
from decimal import Decimal

from app.db.base import new_uuid

# ------------------------------------------------------------------ helpers


def _account(client, name: str) -> dict:
    account = client.post("/api/banking/accounts", json={"name": name, "currency": "EUR"})
    assert account.status_code == 201, account.text
    return account.json()


def _contact(client, legal_name: str) -> dict:
    contact = client.post("/api/contacts", json={"kind": "customer", "legal_name": legal_name})
    assert contact.status_code in (200, 201), contact.text
    return contact.json()


async def _add_invoice(contact_id: str, number: str, total: str, issue: date,
                       status: str = "issued") -> str:
    from app.db.models.invoicing import Invoice, InvoiceKind, InvoiceStatus
    from app.db.session import async_session

    async with async_session() as db:
        invoice = Invoice(
            id=new_uuid(), kind=InvoiceKind.invoice, contact_id=uuid.UUID(contact_id),
            full_number=number, issue_date=issue, subtotal=Decimal(total),
            tax_total=Decimal("0"), total=Decimal(total), status=InvoiceStatus(status),
        )
        db.add(invoice)
        await db.commit()
        return str(invoice.id)


async def _add_tx(account_id: str, booking: date, amount: str,
                  counterparty: str | None = None, description: str | None = None) -> str:
    from app.db.models.banking import BankTransaction, TxSourceFormat
    from app.db.session import async_session

    async with async_session() as db:
        tx = BankTransaction(
            id=new_uuid(), bank_account_id=uuid.UUID(account_id), booking_date=booking,
            amount=Decimal(amount), currency="EUR", counterparty_name=counterparty,
            description=description, dedupe_hash=uuid.uuid4().hex,
            source_format=TxSourceFormat.manual,
        )
        db.add(tx)
        await db.commit()
        return str(tx.id)


def _run(client, account_id: str) -> dict:
    run = client.post("/api/recon/run", params={"account_id": account_id})
    assert run.status_code == 200, run.text
    return run.json()


def _tx(client, tx_id: str, account_id: str) -> dict:
    items = client.get(
        "/api/banking/transactions", params={"account_id": account_id, "limit": 500}
    ).json()["items"]
    return next(t for t in items if t["id"] == tx_id)


def _links(client, tx_id: str) -> list[dict]:
    response = client.get(f"/api/recon/transactions/{tx_id}/links")
    assert response.status_code == 200, response.text
    return response.json()


def _recon_journal(client, year: int) -> dict:
    page = client.get("/api/accounting/journal", params={
        "date_from": f"{year}-01-01", "date_to": f"{year}-12-31", "source": "reconciliation",
    })
    assert page.status_code == 200, page.text
    return page.json()


def _invoice_status(client, invoice_id: str) -> str:
    detail = client.get(f"/api/invoices/{invoice_id}")
    assert detail.status_code == 200, detail.text
    return detail.json()["status"]


# ------------------------------------------------------- 1. internal transfers


async def test_transfer_pair_auto_matches_once_without_posting(client, admin):
    account_a = _account(client, "R2V Transfer A")
    account_b = _account(client, "R2V Transfer B")
    out_id = await _add_tx(account_a["id"], date(2070, 5, 10), "-613.27",
                           description="TRASPASO A CUENTA B")
    in_id = await _add_tx(account_b["id"], date(2070, 5, 11), "613.27",
                          description="TRASPASO DESDE CUENTA A")

    stats = _run(client, account_a["id"])
    assert stats["auto"] >= 1, stats

    # Both legs settled by a single run over account A only
    out_tx = _tx(client, out_id, account_a["id"])
    in_tx = _tx(client, in_id, account_b["id"])
    assert out_tx["status"] == "matched_auto"
    assert in_tx["status"] == "matched_auto"

    # Exactly one transfer link per leg, each pointing at the counterpart
    out_links, in_links = _links(client, out_id), _links(client, in_id)
    assert len(out_links) == 1 and len(in_links) == 1
    assert out_links[0]["target_type"] == "transfer"
    assert out_links[0]["target_id"] == in_id
    assert out_links[0]["explanation"] == "transferencia entre cuentas propias"
    assert in_links[0]["target_type"] == "transfer"
    assert in_links[0]["target_id"] == out_id
    assert out_links[0]["amount_applied"] == "613.27"

    # Journal effect: transfers between own accounts post nothing at all
    assert _recon_journal(client, 2070)["total"] == 0

    # Idempotent: a second run must not re-match or duplicate links
    _run(client, account_a["id"])
    _run(client, account_b["id"])
    assert len(_links(client, out_id)) == 1
    assert len(_links(client, in_id)) == 1


async def test_transfer_near_miss_two_candidates_only_suggests(client, admin):
    account_a = _account(client, "R2V NearMiss A")
    account_b = _account(client, "R2V NearMiss B")
    debit_id = await _add_tx(account_a["id"], date(2070, 6, 1), "-777.77",
                             description="TRASPASO AMBIGUO")
    credit1_id = await _add_tx(account_b["id"], date(2070, 6, 2), "777.77",
                               description="ENTRADA UNO")
    credit2_id = await _add_tx(account_b["id"], date(2070, 6, 3), "777.77",
                               description="ENTRADA DOS")

    _run(client, account_a["id"])
    debit = _tx(client, debit_id, account_a["id"])
    assert debit["status"] == "suggested", debit
    transfer_suggestions = [s for s in debit["suggestions"] if s["target_type"] == "transfer"]
    assert {s["target_id"] for s in transfer_suggestions} == {credit1_id, credit2_id}
    assert all(
        s["explanation"] == "transferencia entre cuentas propias" for s in transfer_suggestions
    )

    # The credits each see ONE counterpart, but the reverse direction is
    # ambiguous — running over account B must not auto-pair either of them.
    _run(client, account_b["id"])
    for tx_id in (debit_id, credit1_id, credit2_id):
        account = account_a if tx_id == debit_id else account_b
        assert _tx(client, tx_id, account["id"])["status"] == "suggested"
        assert _links(client, tx_id) == []

    # Accepting one suggestion settles BOTH legs (and only those two)
    accept = client.post(f"/api/recon/transactions/{debit_id}/match", json={
        "target_type": "transfer", "target_id": credit1_id,
    })
    assert accept.status_code == 200, accept.text
    assert accept.json()["status"] == "matched_manual"
    assert _tx(client, credit1_id, account_b["id"])["status"] == "matched_manual"
    assert _links(client, credit1_id)[0]["target_id"] == debit_id
    assert _tx(client, credit2_id, account_b["id"])["status"] == "suggested"
    assert _recon_journal(client, 2070)["total"] == 0  # still nothing posted


# --------------------------------------------------------- 2. grouped matching


async def test_group_exact_sum_auto_matches_two_invoices(client, admin):
    account = _account(client, "R2V Grupo")
    contact = _contact(client, "Distribuciones Meridiano SL")
    inv1 = await _add_invoice(contact["id"], "R2VG-0001", "150.10", date(2071, 3, 1))
    inv2 = await _add_invoice(contact["id"], "R2VG-0002", "250.15", date(2071, 2, 20))
    tx_id = await _add_tx(account["id"], date(2071, 3, 10), "400.25",
                          counterparty="DISTRIBUCIONES MERIDIANO S.L.",
                          description="REMESA PAGOS")

    _run(client, account["id"])
    tx = _tx(client, tx_id, account["id"])
    assert tx["status"] == "matched_auto", tx

    links = _links(client, tx_id)
    assert len(links) == 2
    assert {link["target_id"] for link in links} == {inv1, inv2}
    assert {link["target_type"] for link in links} == {"invoice"}
    assert sorted(link["amount_applied"] for link in links) == ["150.10", "250.15"]

    # Both invoices settled by the single credit
    assert _invoice_status(client, inv1) == "paid"
    assert _invoice_status(client, inv2) == "paid"

    # Posting totals: one entry per link, bank debits summing to the credit
    journal = _recon_journal(client, 2071)
    assert journal["total"] == 2
    bank_debits = [
        Decimal(line["debit"])
        for entry in journal["items"] for line in entry["lines"]
        if line["account_code"] == "57200000"
    ]
    assert sum(bank_debits) == Decimal("400.25")


async def test_group_ambiguous_combinations_only_suggest(client, admin):
    account = _account(client, "R2V Grupo Ambiguo")
    contact = _contact(client, "Suministros Tres Rios SL")
    for index, day in enumerate((1, 5, 10), start=1):
        await _add_invoice(contact["id"], f"R2VT-000{index}", "133.33", date(2071, 4, day))
    tx_id = await _add_tx(account["id"], date(2071, 4, 15), "266.66",
                          counterparty="SUMINISTROS TRES RIOS SL",
                          description="PAGO PARCIAL REMESA")

    _run(client, account["id"])
    tx = _tx(client, tx_id, account["id"])
    assert tx["status"] == "suggested", tx
    assert _links(client, tx_id) == []

    group_suggestions = [s for s in tx["suggestions"] if s["target_type"] == "group"]
    assert len(group_suggestions) >= 2  # C(3,2)=3 exact pairs, capped at 3
    for suggestion in group_suggestions:
        assert len(suggestion["targets"]) == 2
        assert suggestion["amount_open"] == "266.66"

    # Accepting one combination through the group endpoint creates one link per doc
    chosen = group_suggestions[0]
    accept = client.post(f"/api/recon/transactions/{tx_id}/match", json={
        "target_type": "group",
        "targets": [
            {"target_type": t["target_type"], "target_id": t["target_id"],
             "amount_applied": t["amount_applied"]}
            for t in chosen["targets"]
        ],
    })
    assert accept.status_code == 200, accept.text
    assert accept.json()["status"] == "matched_manual"
    links = _links(client, tx_id)
    assert len(links) == 2
    assert {link["target_id"] for link in links} == {t["target_id"] for t in chosen["targets"]}


async def test_group_endpoint_rejects_wrong_total(client, admin):
    account = _account(client, "R2V Grupo Invalido")
    contact = _contact(client, "Recambios Demo SL")
    inv1 = await _add_invoice(contact["id"], "R2VC-0001", "90.05", date(2071, 6, 1))
    inv2 = await _add_invoice(contact["id"], "R2VC-0002", "60.05", date(2071, 6, 2))
    tx_id = await _add_tx(account["id"], date(2071, 6, 5), "500.55",
                          counterparty="RECAMBIOS DEMO")

    bad = client.post(f"/api/recon/transactions/{tx_id}/match", json={
        "target_type": "group",
        "targets": [
            {"target_type": "invoice", "target_id": inv1, "amount_applied": "90.05"},
            {"target_type": "invoice", "target_id": inv2, "amount_applied": "60.05"},
        ],
    })
    assert bad.status_code == 422, bad.text
    assert _links(client, tx_id) == []


# ---------------------------------------------------------- 3. learned aliases


async def test_manual_match_learns_alias_and_next_run_uses_it(client, admin):
    account = _account(client, "R2V Alias")
    alfa = _contact(client, "Alfa Logistica Andorrana SL")
    beta = _contact(client, "Beta Montajes SL")
    alfa_inv1 = await _add_invoice(alfa["id"], "R2VA-0001", "321.55", date(2072, 4, 1))
    alfa_inv2 = await _add_invoice(alfa["id"], "R2VA-0002", "321.55", date(2072, 4, 2))
    beta_inv = await _add_invoice(beta["id"], "R2VB-0001", "321.55", date(2072, 4, 3))

    # The bank descriptor resembles neither contact -> amount+date is ambiguous
    tx1_id = await _add_tx(account["id"], date(2072, 4, 5), "321.55",
                           counterparty="PAYER REF 9Q1X")
    _run(client, account["id"])
    tx1 = _tx(client, tx1_id, account["id"])
    assert tx1["status"] == "suggested", tx1
    assert {s["target_id"] for s in tx1["suggestions"]} >= {alfa_inv1, alfa_inv2, beta_inv}

    # Manual match against one of Alfa's invoices learns the alias
    accept = client.post(f"/api/recon/transactions/{tx1_id}/match", json={
        "target_type": "invoice", "target_id": alfa_inv1,
    })
    assert accept.status_code == 200, accept.text

    from sqlalchemy import select

    from app.db.models.recon import ReconAlias
    from app.db.session import async_session

    async with async_session() as db:
        alias = (await db.execute(
            select(ReconAlias).where(ReconAlias.pattern == "PAYER REF 9Q1X")
        )).scalars().one()
        assert str(alias.contact_id) == alfa["id"]

    # Same payer again: still one Alfa and one Beta invoice open for 321.55,
    # but the alias resolves the counterparty -> unique level-2 auto-match.
    tx2_id = await _add_tx(account["id"], date(2072, 4, 20), "321.55",
                           counterparty="PAYER REF 9Q1X")
    _run(client, account["id"])
    tx2 = _tx(client, tx2_id, account["id"])
    assert tx2["status"] == "matched_auto", tx2
    links = _links(client, tx2_id)
    assert len(links) == 1
    assert links[0]["target_id"] == alfa_inv2
    assert "alias" in links[0]["explanation"]
    assert _invoice_status(client, beta_inv) == "issued"  # untouched


async def test_legal_suffix_normalization_matches_at_level2(client, admin):
    from app.modules.recon.engine import normalize_counterparty

    assert normalize_counterparty("COLDHOSTING S.L.") == "COLDHOSTING"
    assert normalize_counterparty("ColdHosting SL") == "COLDHOSTING"
    assert normalize_counterparty("Acmé  Ibérica, S.A.U.") == "ACME IBERICA"
    assert normalize_counterparty("Foo B.V.") == "FOO"
    assert normalize_counterparty("Bar GmbH") == "BAR"
    assert normalize_counterparty(None) == ""

    account = _account(client, "R2V Normalizacion")
    acme = _contact(client, "Acme SLU")
    decoy = _contact(client, "Zeta Works SL")
    acme_inv = await _add_invoice(acme["id"], "R2VN-0001", "512.40", date(2074, 2, 1))
    await _add_invoice(decoy["id"], "R2VN-0002", "512.40", date(2074, 2, 3))

    # Two open 512.40 invoices -> only the normalized-name hit disambiguates
    tx_id = await _add_tx(account["id"], date(2074, 2, 10), "512.40",
                          counterparty="ACME S.L.U.")
    _run(client, account["id"])
    tx = _tx(client, tx_id, account["id"])
    assert tx["status"] == "matched_auto", tx
    links = _links(client, tx_id)
    assert len(links) == 1
    assert links[0]["target_id"] == acme_inv
    assert "nombre" in links[0]["explanation"]


# --------------------------------------------------- 4. historical/settled mode


async def test_match_settled_suggests_and_posts_nothing(client, admin):
    account = _account(client, "R2V Historico")
    contact = _contact(client, "Historico Cliente SL")
    # Paid at migration time: paid status, zero reconciliation links
    invoice_id = await _add_invoice(
        contact["id"], "R2VH-0001", "654.30", date(2073, 4, 20), status="paid"
    )
    tx_id = await _add_tx(account["id"], date(2073, 5, 5), "654.30",
                          counterparty="HISTORICO CLIENTE SL")

    # Default match_settled=False: the paid invoice is invisible to the engine
    _run(client, account["id"])
    tx = _tx(client, tx_id, account["id"])
    assert tx["status"] == "unmatched", tx
    assert not tx["suggestions"]

    try:
        # auto_match_settled off: this test covers the suggestion-only mode
        # (the auto mode lives in test_recon_historical_auto.py)
        enabled = client.put(
            "/api/settings/values/reconciliation",
            json={"match_settled": True, "auto_match_settled": False},
        )
        assert enabled.status_code == 200, enabled.text

        # Suggestion only (never auto), flagged as historical
        _run(client, account["id"])
        tx = _tx(client, tx_id, account["id"])
        assert tx["status"] == "suggested", tx
        suggestion = next(s for s in tx["suggestions"] if s["target_id"] == invoice_id)
        assert suggestion["explanation"].startswith("histórico: ")

        # Accepting links the movement but posts NOTHING to the journal
        assert _recon_journal(client, 2073)["total"] == 0
        accept = client.post(f"/api/recon/transactions/{tx_id}/match", json={
            "target_type": "invoice", "target_id": invoice_id,
        })
        assert accept.status_code == 200, accept.text
        assert accept.json()["status"] == "matched_manual"

        links = _links(client, tx_id)
        assert len(links) == 1
        assert links[0]["target_id"] == invoice_id
        assert links[0]["explanation"].startswith("histórico: ")
        assert _recon_journal(client, 2073)["total"] == 0  # no payment entry created
        assert _invoice_status(client, invoice_id) == "paid"
    finally:
        restored = client.put("/api/settings/values/reconciliation", json={})
        assert restored.status_code == 200, restored.text
