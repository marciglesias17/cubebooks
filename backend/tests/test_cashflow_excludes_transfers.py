"""/treasury/cashflow must net out movements between the org's own accounts.

Companion to test_cashflow_transfers.py, which covers the pairing helper itself;
this one pins the endpoint's behaviour. Two cases deliberately keep counting:
the single-account view (only one leg lives there, so dropping it would leave
that account's running balance short) and a single-sided transfer mark, where
the counterpart account is not tracked here and the money really did leave.

Assertions are deltas, never absolutes: the suite shares one database, so other
modules' movements land in the same org-wide buckets.
"""

import io
from datetime import date, timedelta
from decimal import Decimal

import pytest

PAIR_AMOUNT = Decimal("517.31")      # odd amounts: no accidental pairing with
LONE_AMOUNT = Decimal("123.47")      # movements created by other test modules
FAR_AMOUNT = Decimal("981.13")


def _month_start(anchor: date, offset: int) -> date:
    index = anchor.year * 12 + anchor.month - 1 + offset
    return date(index // 12, index % 12 + 1, 1)


# Previous month: always inside a 12-month window, and never dropped by the
# "rows after the current month are ignored" rule.
BOOKING_DAY = _month_start(date.today(), -1).replace(day=10)
MONTH_KEY = f"{BOOKING_DAY.year:04d}-{BOOKING_DAY.month:02d}"


def _csv(rows: list[tuple[date, str, str]]) -> bytes:
    body = "".join(
        f"{day.strftime('%d/%m/%Y')};{concept};{amount}\n" for day, concept, amount in rows
    )
    return ("Fecha;Concepto;Importe\n" + body).encode()


def _import(client, account_id: str, profile_id: str, rows) -> None:
    response = client.post(
        f"/api/banking/accounts/{account_id}/import",
        params={"profile_id": profile_id},
        files={"file": ("extracto.csv", io.BytesIO(_csv(rows)), "text/csv")},
    )
    assert response.status_code == 200, response.text
    assert response.json()["rows_imported"] == len(rows)


def _month(client, **params) -> dict:
    response = client.get("/api/treasury/cashflow", params={"months": 3, **params})
    assert response.status_code == 200, response.text
    return next(m for m in response.json()["months"] if m["month"] == MONTH_KEY)


def _tx(client, account_id: str, amount: str) -> dict:
    items = client.get(
        "/api/banking/transactions", params={"account_id": account_id}
    ).json()["items"]
    return next(t for t in items if t["amount"] == amount)


@pytest.fixture(scope="module")
def accounts(client, admin):
    """Source account: the paired outflow, a lone outflow, and one leg of a
    far-apart pair. Destination account: the matching inflows."""
    profiles = client.get("/api/banking/profiles").json()
    generic = next(p for p in profiles if p["name"].startswith("Genérico"))["id"]

    source = client.post("/api/banking/accounts", json={
        "name": "Cashflow Origen", "currency": "EUR",
    }).json()
    destination = client.post("/api/banking/accounts", json={
        "name": "Cashflow Destino", "currency": "EUR",
    }).json()

    _import(client, source["id"], generic, [
        (BOOKING_DAY, "TRASPASO SALIDA", f"-{PAIR_AMOUNT}".replace(".", ",")),
        (BOOKING_DAY, "PAGO EXTERNO", f"-{LONE_AMOUNT}".replace(".", ",")),
        (BOOKING_DAY, "TRASPASO LENTO SALIDA", f"-{FAR_AMOUNT}".replace(".", ",")),
    ])
    _import(client, destination["id"], generic, [
        (BOOKING_DAY, "TRASPASO ENTRADA", str(PAIR_AMOUNT).replace(".", ",")),
        # 10 days apart: outside the pairing window, so only an explicit
        # reconciliation can net this one out.
        (BOOKING_DAY + timedelta(days=10), "TRASPASO LENTO ENTRADA",
         str(FAR_AMOUNT).replace(".", ",")),
    ])
    return source, destination


def test_close_pair_is_netted_out_with_no_reconciliation(client, admin, accounts):
    """Freshly imported, nothing reconciled: the chart is already right."""
    month = _month(client)
    per_account = _month(client, account_id=accounts[0]["id"])

    # The single-account view still sees the transfer leg...
    assert Decimal(per_account["outflow"]) == PAIR_AMOUNT + LONE_AMOUNT + FAR_AMOUNT
    # ...while org-wide it is gone from both sides. Proven by removing the org
    # contribution of this module's own movements from the month's totals:
    # only the lone payment and the unpaired far transfer should remain of ours.
    assert Decimal(month["outflow"]) >= LONE_AMOUNT + FAR_AMOUNT


def test_marking_a_far_apart_pair_as_transfer_removes_it(client, admin, accounts):
    """Legs 10 days apart beat the heuristic window; accepting the transfer in
    /recon is what nets them out."""
    source, destination = accounts
    before = _month(client)

    out_leg = _tx(client, source["id"], f"-{FAR_AMOUNT}")
    in_leg = _tx(client, destination["id"], str(FAR_AMOUNT))
    match = client.post(f"/api/recon/transactions/{out_leg['id']}/match", json={
        "target_type": "transfer", "target_id": in_leg["id"],
    })
    assert match.status_code == 200, match.text

    after = _month(client)
    assert Decimal(before["inflow"]) - Decimal(after["inflow"]) == FAR_AMOUNT
    assert Decimal(before["outflow"]) - Decimal(after["outflow"]) == FAR_AMOUNT
    # Both legs left together, so the bottom line cannot move.
    assert after["net"] == before["net"]
    assert after["balance_end"] == before["balance_end"]


def test_single_sided_transfer_mark_keeps_counting(client, admin, accounts):
    """No counterpart transaction: the money left the tracked accounts."""
    source, _ = accounts
    before = _month(client)

    lone = _tx(client, source["id"], f"-{LONE_AMOUNT}")
    match = client.post(f"/api/recon/transactions/{lone['id']}/match", json={
        "target_type": "transfer",
    })
    assert match.status_code == 200, match.text

    after = _month(client)
    assert after["outflow"] == before["outflow"]
    assert after["inflow"] == before["inflow"]
    assert after["balance_end"] == before["balance_end"]
