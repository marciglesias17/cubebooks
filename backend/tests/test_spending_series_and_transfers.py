"""/reports/spending: the series follows the date filter, and own-account
transfers are excluded from the category breakdown.

The transfer bug was real and load-bearing: a single 10.700 € move between two
personal accounts made up 71,8 % of a two-month spending report, because
by_category summed raw debits while only the 12-month block netted transfers.
"""

import io
from datetime import date
from decimal import Decimal

import pytest

TRANSFER = Decimal("4321.09")   # odd amounts so nothing else in the shared DB
GROCERY = Decimal("57.23")      # accidentally pairs with them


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


# A fixed month in the past: far from other modules' data and from "today", so
# the window assertions do not drift with the calendar.
MONTH_START = date(2043, 5, 1)
MONTH_END = date(2043, 5, 31)


@pytest.fixture(scope="module")
def spending_accounts(client, admin):
    """A -4321,09/+4321,09 pair across two accounts plus one real -57,23 charge,
    all inside May 2043."""
    profiles = client.get("/api/banking/profiles").json()
    generic = next(p for p in profiles if p["name"].startswith("Genérico"))["id"]

    source = client.post("/api/banking/accounts", json={
        "name": "Gasto Origen", "currency": "EUR",
    }).json()
    destination = client.post("/api/banking/accounts", json={
        "name": "Gasto Destino", "currency": "EUR",
    }).json()

    _import(client, source["id"], generic, [
        (date(2043, 5, 10), "TRASPASO A AHORRO", f"-{TRANSFER}".replace(".", ",")),
        (date(2043, 5, 12), "COMPRA MERCADONA", f"-{GROCERY}".replace(".", ",")),
    ])
    _import(client, destination["id"], generic, [
        (date(2043, 5, 10), "INGRESO TRASPASO", str(TRANSFER).replace(".", ",")),
    ])
    return source, destination


def _report(client, date_from: date, date_to: date) -> dict:
    response = client.get("/api/reports/spending", params={
        "date_from": date_from.isoformat(), "date_to": date_to.isoformat(),
    })
    assert response.status_code == 200, response.text
    return response.json()


def test_transfer_is_not_counted_as_spending(client, admin, spending_accounts):
    data = _report(client, MONTH_START, MONTH_END)
    total = sum(Decimal(row["total"]) for row in data["by_category"])
    # Only the grocery charge survives; the transfer leg is gone.
    assert total == GROCERY
    assert Decimal(data["totals"]["out"]) == GROCERY
    assert Decimal(data["totals"]["in"]) == Decimal("0")


def test_series_follows_the_filter_with_adaptive_granularity(
    client, admin, spending_accounts
):
    # A single month → daily buckets, one per day of May.
    month = _report(client, MONTH_START, MONTH_END)
    assert month["granularity"] == "day"
    assert len(month["series"]) == 31
    assert month["period"] == {"from": "2043-05-01", "to": "2043-05-31"}
    charged = next(b for b in month["series"] if b["bucket"] == "2043-05-12")
    assert Decimal(charged["out"]) == GROCERY

    # A quarter → weekly buckets.
    quarter = _report(client, date(2043, 4, 1), date(2043, 6, 30))
    assert quarter["granularity"] == "week"
    assert all(date.fromisoformat(b["bucket"]).weekday() == 0 for b in quarter["series"])

    # A full year → monthly buckets, one per month.
    year = _report(client, date(2043, 1, 1), date(2043, 12, 31))
    assert year["granularity"] == "month"
    assert len(year["series"]) == 12
    assert all(b["bucket"].endswith("-01") for b in year["series"])


def test_pair_straddling_the_filter_edge_is_still_excluded(client, admin, spending_accounts):
    """Detection runs on a padded window, so a filter that cuts between the two
    legs must not resurrect the transfer as spending."""
    # Ends the day the transfer leaves, before its counterpart would be picked
    # up by a naive in-range-only pairing.
    data = _report(client, date(2043, 5, 1), date(2043, 5, 10))
    assert Decimal(data["totals"]["out"]) == Decimal("0")
    assert data["by_category"] == []


def test_monthly_block_still_spans_twelve_months(client, admin, spending_accounts):
    """The dashboard depends on it being filter-independent."""
    data = _report(client, MONTH_START, MONTH_END)
    assert len(data["monthly"]) == 12
    today = date.today()
    assert data["monthly"][-1]["month"] == f"{today.year:04d}-{today.month:02d}"
    # ...and therefore says nothing about the filtered month in 2043.
    assert all(not m["month"].startswith("2043") for m in data["monthly"])


def test_empty_buckets_are_emitted_as_zeros(client, admin, spending_accounts):
    data = _report(client, MONTH_START, MONTH_END)
    quiet = next(b for b in data["series"] if b["bucket"] == "2043-05-01")
    assert quiet["in"] == "0.00"
    assert quiet["out"] == "0.00"


def test_single_day_filter(client, admin, spending_accounts):
    data = _report(client, date(2043, 5, 12), date(2043, 5, 12))
    assert data["granularity"] == "day"
    assert len(data["series"]) == 1
    assert Decimal(data["series"][0]["out"]) == GROCERY
