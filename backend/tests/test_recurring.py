"""Recurring invoices tests: template CRUD + listing (projected next amount),
the cron materialization task (issue + totals + journal posting, schedule
advance, idempotency, catch-up after downtime), month-end clamping
arithmetic, pause/resume gating and the manual run-now endpoint.

Templates that must NOT be picked up by later task runs use future
next_run_date values; each test only asserts on its own template's runs since
the session DB is shared across the suite.
"""

import uuid
from datetime import date, timedelta

from app.db.models.recurring import RecurringFrequency
from app.modules.recurring.service import add_months, advance_date
from app.modules.recurring.tasks import process_due_recurring_invoices

TODAY = date.today()


def _default_tax_and_series(client):
    """Default tax plus a dedicated REC- invoice series, so these tests never
    consume numbers from the default series other test modules assert on."""
    taxes = client.get("/api/catalog/taxes").json()
    tax = next(t for t in taxes if t["is_default"])
    series_list = client.get("/api/catalog/series").json()
    series = next((s for s in series_list if s["prefix"] == "REC-"), None)
    if series is None:
        created = client.post("/api/catalog/series", json={
            "doc_type": "invoice", "prefix": "REC-", "format": "%YYYY%-%NNNN%",
        })
        assert created.status_code == 201, created.text
        series = created.json()
    return tax, series


def _make_contact(client, name, **extra):
    response = client.post("/api/contacts", json={"kind": "customer", "legal_name": name, **extra})
    assert response.status_code == 201, response.text
    return response.json()


# Sentinel for _payload: drops the key entirely, reproducing a client that
# never sends it (plain None cannot express this through **overrides).
OMIT = object()


def _payload(client, contact_id, **overrides):
    """Template worth 1050.00 + 47.25 IGI (4.5%) = 1097.25 per period."""
    tax, series = _default_tax_and_series(client)
    payload = {
        "name": "Mantenimiento mensual",
        "contact_id": contact_id,
        "series_id": series["id"],
        "frequency": "monthly",
        "next_run_date": TODAY.isoformat(),
        "template_lines": [
            {"description": "Consultoría", "qty": "10", "unit_price": "100", "tax_id": tax["id"]},
            {"description": "Hosting", "qty": "1", "unit_price": "50", "tax_id": tax["id"]},
        ],
    }
    payload.update(overrides)
    return {key: value for key, value in payload.items() if value is not OMIT}


def _create(client, contact_id, **overrides):
    response = client.post("/api/recurring-invoices", json=_payload(client, contact_id, **overrides))
    assert response.status_code == 201, response.text
    return response.json()


def _runs(client, recurring_id):
    response = client.get(f"/api/recurring-invoices/{recurring_id}/runs")
    assert response.status_code == 200, response.text
    return response.json()


# --------------------------------------------------------------- date arithmetic


def test_month_end_clamping():
    monthly = RecurringFrequency.monthly
    assert advance_date(date(2026, 1, 31), monthly, 1) == date(2026, 2, 28)
    assert advance_date(date(2024, 1, 31), monthly, 1) == date(2024, 2, 29)  # leap year
    assert advance_date(date(2026, 1, 31), monthly, 2) == date(2026, 3, 31)
    assert advance_date(date(2026, 12, 15), monthly, 1) == date(2027, 1, 15)  # year rollover
    assert advance_date(date(2026, 1, 31), RecurringFrequency.quarterly, 1) == date(2026, 4, 30)
    assert advance_date(date(2024, 2, 29), RecurringFrequency.yearly, 1) == date(2025, 2, 28)
    assert advance_date(date(2026, 1, 31), RecurringFrequency.weekly, 2) == date(2026, 2, 14)


# ------------------------------------------------------------- CRUD and listing


def test_create_validation_and_listing(client, admin):
    contact = _make_contact(client, "Cliente Plantilla SL")
    future = (TODAY + timedelta(days=30)).isoformat()
    created = _create(client, contact["id"], name="Plantilla listado", next_run_date=future)
    assert created["frequency"] == "monthly"
    assert created["interval"] == 1
    assert created["auto_issue"] is True
    assert created["auto_send"] is False
    assert created["active"] is True
    assert created["last_run_at"] is None
    assert len(created["template_lines"]) == 2

    # Empty template lines rejected
    empty = client.post(
        "/api/recurring-invoices",
        json=_payload(client, contact["id"], template_lines=[]),
    )
    assert empty.status_code == 422

    # Unknown contact rejected
    missing = client.post("/api/recurring-invoices", json=_payload(client, str(uuid.uuid4())))
    assert missing.status_code == 404

    # Listing: contact name joined + next_amount from current tax rates
    listing = client.get("/api/recurring-invoices", params={"q": "Plantilla listado"}).json()
    assert listing["total"] == 1
    item = listing["items"][0]
    assert item["id"] == created["id"]
    assert item["contact_name"] == "Cliente Plantilla SL"
    assert item["next_amount"] == "1097.25"  # 1050.00 + 4.5% IGI

    # q also matches the contact name
    by_contact = client.get("/api/recurring-invoices", params={"q": "Cliente Plantilla"}).json()
    assert any(i["id"] == created["id"] for i in by_contact["items"])

    # Update roundtrip
    updated = client.put(
        f"/api/recurring-invoices/{created['id']}",
        json=_payload(client, contact["id"], name="Plantilla renombrada",
                      next_run_date=future, interval=2),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "Plantilla renombrada"
    assert updated.json()["interval"] == 2

    # Unknown template id → 404
    assert client.get(f"/api/recurring-invoices/{uuid.uuid4()}").status_code == 404


# ----------------------------------------------------------- cron materialization


async def test_process_due_issues_invoice_and_advances(client, admin):
    contact = _make_contact(client, "Cliente Recurrente SL")
    created = _create(client, contact["id"], name="Cuota mensual")

    await process_due_recurring_invoices()

    runs = _runs(client, created["id"])
    assert len(runs) == 1
    run = runs[0]
    assert run["status"] == "issued"
    assert run["run_date"] == TODAY.isoformat()
    assert run["amount_total"] == "1097.25"
    assert run["error"] is None
    assert run["invoice_id"] is not None
    assert run["invoice_full_number"]

    # The materialized invoice is issued with the template's totals and the
    # contact's payment terms (default 30 days)
    invoice = client.get(f"/api/invoices/{run['invoice_id']}").json()
    assert invoice["status"] == "issued"
    assert invoice["full_number"] == run["invoice_full_number"]
    assert invoice["issue_date"] == TODAY.isoformat()
    assert invoice["due_date"] == (TODAY + timedelta(days=30)).isoformat()
    assert invoice["subtotal"] == "1050.00"
    assert invoice["tax_total"] == "47.25"
    assert invoice["total"] == "1097.25"

    # Issue also posted the journal entry (accounting hook mirrored)
    journal = client.get("/api/accounting/journal", params={
        "date_from": TODAY.isoformat(), "date_to": TODAY.isoformat(),
        "q": run["invoice_full_number"],
    }).json()
    assert journal["total"] == 1

    # Schedule advanced one month and last_run_at recorded
    after = client.get(f"/api/recurring-invoices/{created['id']}").json()
    assert after["next_run_date"] == advance_date(TODAY, RecurringFrequency.monthly, 1).isoformat()
    assert after["last_run_at"] is not None

    # Idempotency: a second pass creates nothing new
    await process_due_recurring_invoices()
    assert len(_runs(client, created["id"])) == 1

    # Even forcing the schedule back onto an already-run date only advances it
    reset = client.put(
        f"/api/recurring-invoices/{created['id']}",
        json=_payload(client, contact["id"], name="Cuota mensual"),
    )
    assert reset.json()["next_run_date"] == TODAY.isoformat()
    await process_due_recurring_invoices()
    assert len(_runs(client, created["id"])) == 1  # no duplicate for the period
    again = client.get(f"/api/recurring-invoices/{created['id']}").json()
    assert again["next_run_date"] == advance_date(TODAY, RecurringFrequency.monthly, 1).isoformat()


async def test_catchup_creates_each_missed_period(client, admin):
    contact = _make_contact(client, "Cliente Atrasado SL")
    start = add_months(TODAY, -2)
    created = _create(client, contact["id"], name="Cuota atrasada",
                      next_run_date=start.isoformat())

    await process_due_recurring_invoices()

    runs = _runs(client, created["id"])
    assert len(runs) == 3  # one invoice per missed period
    assert all(r["status"] == "issued" for r in runs)
    assert len({r["invoice_id"] for r in runs}) == 3
    # Newest first, starting exactly at the original schedule
    expected_first = start
    expected_second = advance_date(expected_first, RecurringFrequency.monthly, 1)
    expected_third = advance_date(expected_second, RecurringFrequency.monthly, 1)
    assert [r["run_date"] for r in runs] == [
        expected_third.isoformat(), expected_second.isoformat(), expected_first.isoformat(),
    ]

    after = client.get(f"/api/recurring-invoices/{created['id']}").json()
    assert date.fromisoformat(after["next_run_date"]) > TODAY


async def test_pause_blocks_and_resume_restores(client, admin):
    contact = _make_contact(client, "Cliente Pausado SL")
    created = _create(client, contact["id"], name="Cuota pausada")

    paused = client.post(f"/api/recurring-invoices/{created['id']}/pause")
    assert paused.status_code == 200, paused.text
    assert paused.json()["active"] is False

    await process_due_recurring_invoices()
    assert _runs(client, created["id"]) == []  # paused templates never materialize
    unchanged = client.get(f"/api/recurring-invoices/{created['id']}").json()
    assert unchanged["next_run_date"] == TODAY.isoformat()

    # Paused templates show up under the active=false filter
    inactive = client.get("/api/recurring-invoices", params={"active": "false"}).json()
    assert any(i["id"] == created["id"] for i in inactive["items"])

    resumed = client.post(f"/api/recurring-invoices/{created['id']}/resume")
    assert resumed.json()["active"] is True

    await process_due_recurring_invoices()
    runs = _runs(client, created["id"])
    assert len(runs) == 1
    assert runs[0]["status"] == "issued"


async def test_end_date_in_the_past_blocks(client, admin):
    contact = _make_contact(client, "Cliente Finalizado SL")
    created = _create(
        client, contact["id"], name="Cuota finalizada",
        next_run_date=add_months(TODAY, -1).isoformat(),
        end_date=(TODAY - timedelta(days=1)).isoformat(),
    )
    await process_due_recurring_invoices()
    assert _runs(client, created["id"]) == []


# ------------------------------------------------------------------ run-now


def test_run_now_materializes_regardless_of_date(client, admin):
    contact = _make_contact(client, "Cliente RunNow SL")
    future = TODAY + timedelta(days=45)
    created = _create(client, contact["id"], name="Cuota futura",
                      next_run_date=future.isoformat())

    response = client.post(f"/api/recurring-invoices/{created['id']}/run-now")
    assert response.status_code == 200, response.text
    run = response.json()
    assert run["status"] == "issued"
    assert run["run_date"] == future.isoformat()
    assert run["amount_total"] == "1097.25"
    assert run["invoice_full_number"]

    # Recorded in the run history and the schedule advanced past the period
    runs = _runs(client, created["id"])
    assert [r["id"] for r in runs] == [run["id"]]
    after = client.get(f"/api/recurring-invoices/{created['id']}").json()
    assert after["next_run_date"] == advance_date(
        future, RecurringFrequency.monthly, 1
    ).isoformat()


def test_run_now_without_auto_issue_creates_draft(client, admin):
    contact = _make_contact(client, "Cliente Borrador SL")
    created = _create(client, contact["id"], name="Cuota borrador",
                      next_run_date=(TODAY + timedelta(days=45)).isoformat(),
                      auto_issue=False)

    run = client.post(f"/api/recurring-invoices/{created['id']}/run-now").json()
    assert run["status"] == "created"
    assert run["invoice_full_number"] is None

    invoice = client.get(f"/api/invoices/{run['invoice_id']}").json()
    assert invoice["status"] == "draft"
    assert invoice["full_number"] is None
    assert invoice["total"] == "1097.25"


# ------------------------------------------------------------------ auto-send


async def test_auto_send_failure_does_not_fail_the_run(client, admin):
    # No SMTP account configured (or no PDF renderer available): the email
    # step fails, but the run must still be recorded as issued with the error.
    contact = _make_contact(client, "Cliente Email SL", email="cliente@example.com")
    created = _create(client, contact["id"], name="Cuota con email", auto_send=True)

    await process_due_recurring_invoices()

    runs = _runs(client, created["id"])
    assert len(runs) == 1
    assert runs[0]["status"] == "issued"  # not "sent", not "failed"
    assert runs[0]["error"]

    invoice = client.get(f"/api/invoices/{runs[0]['invoice_id']}").json()
    assert invoice["status"] == "issued"


# ------------------------------------------------------- default series fallback
#
# Regression pack for the 2026-08 incident: templates saved without a series
# reached issue_invoice with series_id=NULL, which raised "A number series is
# required to issue"; the cron recorded a failed run AND advanced next_run_date,
# silently losing the billing period.
#
# These templates use a far-future next_run_date so no later cron pass in the
# suite materializes them — they must never consume the bootstrap default
# series, whose numbers test_smoke.py asserts on.

FAR_FUTURE = (TODAY + timedelta(days=400)).isoformat()


def _default_invoice_series(client):
    series_list = client.get("/api/catalog/series").json()
    return next(s for s in series_list if s["doc_type"] == "invoice" and s["is_default"])


def test_create_without_series_falls_back_to_the_default_invoice_series(client, admin):
    """The recurring editor sends no series_id at all; the API must resolve the
    organization default instead of storing NULL."""
    contact = _make_contact(client, "Cliente Sin Serie SL")
    created = _create(
        client, contact["id"], name="Sin serie", series_id=OMIT, next_run_date=FAR_FUTURE
    )
    assert created["series_id"] == _default_invoice_series(client)["id"]


def test_update_without_series_does_not_blank_it(client, admin):
    """A PUT that omits series_id used to overwrite a good series with NULL,
    re-breaking a template that had been fixed by hand."""
    contact = _make_contact(client, "Cliente PUT Serie SL")
    created = _create(client, contact["id"], name="Con serie", next_run_date=FAR_FUTURE)
    assert created["series_id"] is not None

    updated = client.put(
        f"/api/recurring-invoices/{created['id']}",
        json=_payload(
            client, contact["id"], name="Con serie", series_id=OMIT, next_run_date=FAR_FUTURE
        ),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["series_id"] == _default_invoice_series(client)["id"]


def test_series_must_be_an_invoice_series(client, admin):
    """A quote series on an invoice template would consume the quote sequence."""
    contact = _make_contact(client, "Cliente Serie Presupuesto SL")
    quote_series = next(
        s for s in client.get("/api/catalog/series").json() if s["doc_type"] == "quote"
    )
    response = client.post(
        "/api/recurring-invoices",
        json=_payload(
            client, contact["id"], series_id=quote_series["id"], next_run_date=FAR_FUTURE
        ),
    )
    assert response.status_code == 422, response.text
