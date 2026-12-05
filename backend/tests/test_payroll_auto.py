"""Recurring payroll generation task."""

from datetime import date

import pytest

from app.modules.payroll.tasks import process_monthly_payroll


@pytest.fixture()
def auto_settings(client, admin):
    """Enable auto-generation from day 1 so 'today' always qualifies."""
    def set_settings(**overrides):
        body = {"auto_generate": True, "day_of_month": 1, "auto_confirm": False}
        body.update(overrides)
        response = client.put("/api/settings/values/payroll", json=body)
        assert response.status_code == 200, response.text
    yield set_settings
    # Leave it disabled so other tests are unaffected
    client.put("/api/settings/values/payroll", json={
        "auto_generate": False, "day_of_month": 25, "auto_confirm": False,
    })


async def test_auto_generation_idempotent(client, admin, auto_settings):
    auto_settings()
    client.post("/api/payroll/employees", json={
        "name": "Empleado Auto", "gross_monthly": "2000", "irpf_pct": "5",
    })

    result = await process_monthly_payroll()
    assert "generated" in result, result

    today = date.today()
    runs = client.get(f"/api/payroll/runs?year={today.year}").json()
    run = next(r for r in runs if r["month"] == today.month)
    assert run["status"] == "draft"
    assert run["employees"] >= 1

    # Second pass is a no-op thanks to the (year, month) uniqueness
    assert "already exists" in await process_monthly_payroll()


async def test_auto_generation_respects_switches(client, admin, auto_settings):
    auto_settings(auto_generate=False)
    assert "disabled" in await process_monthly_payroll()

    auto_settings(day_of_month=31 if date.today().day < 31 else 1)
    if date.today().day < 31:
        assert "waiting" in await process_monthly_payroll()
