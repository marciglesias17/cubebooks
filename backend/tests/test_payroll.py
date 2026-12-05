"""Payroll module tests: employee CRUD, run generation math (CASS + IRPF),
payslip edits, confirm/unconfirm journal postings and payslip documents.

Runs use the far-future year 2035 so journal assertions are isolated from
anything other test modules create in the shared session DB. The generated
PDF endpoint is only smoke-tested: WeasyPrint needs system libraries that are
present in Docker but usually missing locally, where it degrades to a 422.
"""

import uuid
from decimal import Decimal

import pytest

BASE = "/api/payroll"


def _dec(value) -> Decimal:
    return Decimal(str(value))


def _employee_payload(name, gross, irpf="10", **overrides):
    payload = {
        "name": name,
        "gross_monthly": gross,
        "irpf_pct": irpf,
        "cass_employee_pct": "6.5",
        "cass_employer_pct": "15.5",
    }
    payload.update(overrides)
    return payload


def _slip_of(run_detail, employee_id):
    return next(p for p in run_detail["payslips"] if p["employee_id"] == employee_id)


# ---------------------------------------------------------------- employees


def test_employee_crud(client, admin):
    created = client.post(f"{BASE}/employees", json=_employee_payload(
        "Empleado CRUD", "1234.56", irpf="7.5",
        tax_id="AD-111111-C", cass_number="123456", email="crud@example.com",
        iban="AD1200012030200359100100", position="Backoffice",
        hired_at="2030-01-01", notes="prueba",
    ))
    assert created.status_code == 201, created.text
    employee = created.json()
    assert employee["active"] is True
    assert _dec(employee["gross_monthly"]) == Decimal("1234.56")
    assert _dec(employee["irpf_pct"]) == Decimal("7.5")
    assert _dec(employee["cass_employee_pct"]) == Decimal("6.5")
    assert _dec(employee["cass_employer_pct"]) == Decimal("15.5")

    # Listed by default while active
    listing = client.get(f"{BASE}/employees")
    assert listing.status_code == 200
    assert any(e["id"] == employee["id"] for e in listing.json())

    # Update in place
    updated = client.put(f"{BASE}/employees/{employee['id']}", json=_employee_payload(
        "Empleado CRUD Actualizado", "1500.00", irpf="8", position="Administración",
    ))
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "Empleado CRUD Actualizado"
    assert _dec(updated.json()["gross_monthly"]) == Decimal("1500.00")

    # Unknown employee id → 404
    missing = client.put(f"{BASE}/employees/{uuid.uuid4()}",
                         json=_employee_payload("Nadie", "1000.00"))
    assert missing.status_code == 404

    # Deactivate: hidden by default, visible with include_inactive
    off = client.post(f"{BASE}/employees/{employee['id']}/deactivate")
    assert off.status_code == 200, off.text
    assert off.json()["active"] is False
    assert all(e["id"] != employee["id"] for e in client.get(f"{BASE}/employees").json())
    everyone = client.get(f"{BASE}/employees", params={"include_inactive": True}).json()
    assert any(e["id"] == employee["id"] for e in everyone)


# --------------------------------------------------------------------- runs


@pytest.fixture(scope="module")
def staff(client, admin):
    """Two active employees for the run tests: Anna 3000 @ 10% IRPF and
    Mark 2000 @ 5% IRPF, both on the standard 6.5/15.5 CASS split."""
    anna = client.post(f"{BASE}/employees", json=_employee_payload("Anna Puig", "3000.00"))
    mark = client.post(f"{BASE}/employees", json=_employee_payload("Mark Vila", "2000.00", irpf="5"))
    assert anna.status_code == 201 and mark.status_code == 201
    return anna.json(), mark.json()


@pytest.fixture(scope="module")
def run_jan(client, admin, staff):
    """Draft payroll run 2035-01 covering the two staff employees."""
    response = client.post(f"{BASE}/runs", json={"year": 2035, "month": 1})
    assert response.status_code == 201, response.text
    return response.json()


def test_run_generation_math(client, admin, staff, run_jan):
    anna, mark = staff
    assert run_jan["status"] == "draft"
    assert run_jan["employees"] == 2
    assert run_jan["confirmed_at"] is None

    slip = _slip_of(run_jan, anna["id"])
    assert slip["employee_name"] == "Anna Puig"
    assert _dec(slip["gross"]) == Decimal("3000.00")
    assert _dec(slip["irpf_amount"]) == Decimal("300.00")     # 10%
    assert _dec(slip["cass_employee"]) == Decimal("195.00")   # 6.5%
    assert _dec(slip["cass_employer"]) == Decimal("465.00")   # 15.5%
    assert _dec(slip["net"]) == Decimal("2505.00")            # 3000 - 300 - 195

    other = _slip_of(run_jan, mark["id"])
    assert _dec(other["irpf_amount"]) == Decimal("100.00")
    assert _dec(other["cass_employee"]) == Decimal("130.00")
    assert _dec(other["cass_employer"]) == Decimal("310.00")
    assert _dec(other["net"]) == Decimal("1770.00")

    assert _dec(run_jan["gross_total"]) == Decimal("5000.00")
    assert _dec(run_jan["irpf_total"]) == Decimal("400.00")
    assert _dec(run_jan["cass_total"]) == Decimal("1100.00")  # 325 employee + 775 employer
    assert _dec(run_jan["net_total"]) == Decimal("4275.00")

    # The listing exposes the same aggregates
    listing = client.get(f"{BASE}/runs", params={"year": 2035})
    assert listing.status_code == 200, listing.text
    items = listing.json()
    assert len(items) == 1 and items[0]["id"] == run_jan["id"]
    assert items[0]["employees"] == 2
    assert _dec(items[0]["gross_total"]) == Decimal("5000.00")
    assert _dec(items[0]["net_total"]) == Decimal("4275.00")

    # Detail endpoint round-trips
    detail = client.get(f"{BASE}/runs/{run_jan['id']}")
    assert detail.status_code == 200
    assert detail.json()["payslips"] == run_jan["payslips"]


def test_duplicate_run_conflict(client, admin, run_jan):
    duplicate = client.post(f"{BASE}/runs", json={"year": 2035, "month": 1})
    assert duplicate.status_code == 409, duplicate.text


def test_payslip_edit_recomputes_net(client, admin, staff, run_jan):
    anna, _mark = staff
    slip = _slip_of(run_jan, anna["id"])
    edited = client.put(f"{BASE}/runs/{run_jan['id']}/payslips/{slip['id']}", json={
        "gross": "3200.00", "irpf_amount": "320.00",
        "cass_employee": "208.00", "cass_employer": "496.00",
        "notes": "Plus de productividad",
    })
    assert edited.status_code == 200, edited.text
    body = edited.json()
    assert _dec(body["net"]) == Decimal("2672.00")  # recomputed server-side
    assert body["notes"] == "Plus de productividad"

    # Deductions above the gross are rejected
    negative = client.put(f"{BASE}/runs/{run_jan['id']}/payslips/{slip['id']}", json={
        "gross": "100.00", "irpf_amount": "90.00",
        "cass_employee": "20.00", "cass_employer": "15.50",
    })
    assert negative.status_code == 422

    # Payslip from another run id → 404
    wrong = client.put(f"{BASE}/runs/{uuid.uuid4()}/payslips/{slip['id']}", json={
        "gross": "1.00", "irpf_amount": "0", "cass_employee": "0", "cass_employer": "0",
    })
    assert wrong.status_code == 404


def test_confirm_posts_balanced_entry(client, admin, run_jan):
    confirmed = client.post(f"{BASE}/runs/{run_jan['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["status"] == "confirmed"
    assert body["confirmed_at"] is not None

    # Confirming twice → 422; frozen payslips reject edits → 422
    assert client.post(f"{BASE}/runs/{run_jan['id']}/confirm").status_code == 422
    slip = body["payslips"][0]
    frozen = client.put(f"{BASE}/runs/{run_jan['id']}/payslips/{slip['id']}", json={
        "gross": "1.00", "irpf_amount": "0", "cass_employee": "0", "cass_employer": "0",
    })
    assert frozen.status_code == 422

    # Aggregate entry posted on the last day of the month, source manual.
    # After the edit: Anna 3200/320/208/496 + Mark 2000/100/130/310.
    page = client.get("/api/accounting/journal", params={
        "date_from": "2035-01-01", "date_to": "2035-01-31", "source": "manual",
    })
    assert page.status_code == 200, page.text
    entry = next(e for e in page.json()["items"] if e["description"] == "Nóminas 01/2035")
    assert entry["entry_date"] == "2035-01-31"
    assert entry["reverses_entry_id"] is None

    lines = {line["account_code"]: line for line in entry["lines"]}
    assert set(lines) == {"64000000", "64200000", "47510000", "47600000", "46500000"}
    assert (lines["64000000"]["debit"], lines["64000000"]["credit"]) == ("5200.00", "0.00")
    assert (lines["64200000"]["debit"], lines["64200000"]["credit"]) == ("806.00", "0.00")
    assert (lines["47510000"]["debit"], lines["47510000"]["credit"]) == ("0.00", "420.00")
    assert (lines["47600000"]["debit"], lines["47600000"]["credit"]) == ("0.00", "1144.00")
    assert (lines["46500000"]["debit"], lines["46500000"]["credit"]) == ("0.00", "4442.00")

    total_debit = sum(Decimal(line["debit"]) for line in entry["lines"])
    total_credit = sum(Decimal(line["credit"]) for line in entry["lines"])
    assert total_debit == total_credit == Decimal("6006.00")


def test_unconfirm_reverses_entry(client, admin, run_jan):
    undone = client.post(f"{BASE}/runs/{run_jan['id']}/unconfirm")
    assert undone.status_code == 200, undone.text
    assert undone.json()["status"] == "draft"
    assert undone.json()["confirmed_at"] is None

    # A mirror reversal entry exists (dated today, so find it by description)
    page = client.get("/api/accounting/journal", params={"q": "Extorno: Nóminas 01/2035"})
    assert page.json()["total"] == 1
    reversal = page.json()["items"][0]
    assert reversal["reverses_entry_id"] is not None
    lines = {line["account_code"]: line for line in reversal["lines"]}
    assert (lines["64000000"]["debit"], lines["64000000"]["credit"]) == ("0.00", "5200.00")
    assert (lines["64200000"]["debit"], lines["64200000"]["credit"]) == ("0.00", "806.00")
    assert (lines["46500000"]["debit"], lines["46500000"]["credit"]) == ("4442.00", "0.00")

    # Unconfirming a draft run again → 422
    assert client.post(f"{BASE}/runs/{run_jan['id']}/unconfirm").status_code == 422


def test_mark_paid_lifecycle(client, admin, run_jan):
    # Draft runs cannot be marked as paid
    assert client.post(f"{BASE}/runs/{run_jan['id']}/mark-paid").status_code == 422
    assert client.post(f"{BASE}/runs/{run_jan['id']}/confirm").status_code == 200
    paid = client.post(f"{BASE}/runs/{run_jan['id']}/mark-paid")
    assert paid.status_code == 200, paid.text
    assert paid.json()["status"] == "paid"
    # Paid runs can be neither unconfirmed nor re-confirmed
    assert client.post(f"{BASE}/runs/{run_jan['id']}/unconfirm").status_code == 422
    assert client.post(f"{BASE}/runs/{run_jan['id']}/confirm").status_code == 422


# ---------------------------------------------------- payslip documents/PDF


def test_payslip_document_upload(client, admin, staff, run_jan):
    anna, _mark = staff
    detail = client.get(f"{BASE}/runs/{run_jan['id']}").json()
    slip = _slip_of(detail, anna["id"])
    fake_pdf = b"%PDF-1.4 fake payslip bytes for tests"

    uploaded = client.post(
        f"{BASE}/payslips/{slip['id']}/upload",
        files={"file": ("nomina-anna.pdf", fake_pdf, "application/pdf")},
    )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["document_id"] is not None

    served = client.get(f"{BASE}/payslips/{slip['id']}/document")
    assert served.status_code == 200, served.text
    assert served.content == fake_pdf
    assert served.headers["content-type"].startswith("application/pdf")

    # Payslip without an attached document → 404
    other = _slip_of(detail, _mark["id"])
    assert client.get(f"{BASE}/payslips/{other['id']}/document").status_code == 404


def test_generated_pdf_endpoint(client, admin, staff, run_jan):
    """WeasyPrint needs pango/cairo: in Docker the endpoint returns the PDF,
    locally it degrades to a clear 422 (no actual rendering is asserted)."""
    anna, _mark = staff
    detail = client.get(f"{BASE}/runs/{run_jan['id']}").json()
    slip = _slip_of(detail, anna["id"])
    response = client.get(f"{BASE}/payslips/{slip['id']}/pdf")
    assert response.status_code in (200, 422), response.text
    if response.status_code == 200:
        assert response.content.startswith(b"%PDF")
    else:
        assert "PDF engine unavailable" in response.json()["detail"]


# ------------------------------------------------------------------- edges


def test_confirm_requires_payslips(client, admin, staff):
    """A run generated while nobody is active has no payslips and cannot be
    confirmed. Runs last: it deactivates the shared staff employees."""
    anna, mark = staff
    for employee in (anna, mark):
        assert client.post(f"{BASE}/employees/{employee['id']}/deactivate").status_code == 200

    empty = client.post(f"{BASE}/runs", json={"year": 2035, "month": 12})
    assert empty.status_code == 201, empty.text
    body = empty.json()
    assert body["employees"] == 0
    assert body["payslips"] == []
    assert _dec(body["gross_total"]) == Decimal("0.00")

    assert client.post(f"{BASE}/runs/{body['id']}/confirm").status_code == 422
