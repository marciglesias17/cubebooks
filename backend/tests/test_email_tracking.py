"""Invoice email history + open-tracking pixel.

Exercises the public pixel endpoint (idempotent open recording, always serves a
GIF) and the per-invoice / global email-log endpoints. The InvoiceEmail row is
inserted directly via async_session (the process-wide org context from conftest
points at the bootstrap org, same org the admin creates the invoice in).
"""

import asyncio
import secrets
from datetime import date

from app.db.models.invoicing import InvoiceEmail, InvoiceEmailStatus
from app.db.session import async_session


def _default_tax_and_series(client):
    tax = client.get("/api/catalog/taxes").json()[0]
    series = next(s for s in client.get("/api/catalog/series").json() if s["doc_type"] == "invoice")
    return tax, series


def _insert_sent_email(invoice_id: str, token: str) -> None:
    async def _go():
        async with async_session() as db:
            db.add(InvoiceEmail(
                invoice_id=invoice_id, to_addr="cliente@example.com", subject="Tu factura",
                status=InvoiceEmailStatus.sent, track_token=token,
            ))
            await db.commit()

    asyncio.run(_go())


def test_email_open_tracking_and_history(client, admin):
    tax, series = _default_tax_and_series(client)
    contact = client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Tracking Client SL",
    }).json()
    invoice = client.post("/api/invoices", json={
        "contact_id": contact["id"], "series_id": series["id"],
        "lines": [{"description": "X", "qty": "1", "unit_price": "10", "tax_id": tax["id"]}],
    }).json()

    token = secrets.token_urlsafe(24)
    _insert_sent_email(invoice["id"], token)

    # Per-invoice history: the email shows, not yet opened.
    emails = client.get(f"/api/invoices/{invoice['id']}/emails").json()
    assert len(emails) == 1
    assert emails[0]["status"] == "sent"
    assert emails[0]["open_count"] == 0
    assert emails[0]["opened_at"] is None

    # Public pixel: 43-byte GIF, records opens.
    pixel = client.get(f"/api/public/documents/{token}/pixel.gif")
    assert pixel.status_code == 200
    assert pixel.headers["content-type"] == "image/gif"
    assert len(pixel.content) == 43
    client.get(f"/api/public/documents/{token}/pixel.gif")
    client.get(f"/api/public/documents/{token}/pixel.gif")

    emails = client.get(f"/api/invoices/{invoice['id']}/emails").json()
    assert emails[0]["open_count"] == 3
    first_open = emails[0]["opened_at"]
    assert first_open is not None
    assert emails[0]["last_opened_at"] is not None

    # opened_at is pinned to the FIRST open; open_count keeps advancing.
    client.get(f"/api/public/documents/{token}/pixel.gif")
    emails = client.get(f"/api/invoices/{invoice['id']}/emails").json()
    assert emails[0]["open_count"] == 4
    assert emails[0]["opened_at"] == first_open

    # An unknown token still serves the pixel (never 404/500 to a mail client).
    unknown = client.get("/api/public/documents/deadbeef-nope/pixel.gif")
    assert unknown.status_code == 200
    assert len(unknown.content) == 43

    # Global log: the email appears with the invoice joined; status filter narrows.
    comms = client.get("/api/communications").json()
    assert comms["total"] >= 1
    row = next(r for r in comms["items"] if r["to_addr"] == "cliente@example.com")
    assert row["invoice_id"] == invoice["id"]
    assert row["open_count"] == 4
    sent_only = client.get("/api/communications", params={"status": "sent"}).json()
    assert sent_only["items"] and all(r["status"] == "sent" for r in sent_only["items"])

    # A date window (filtered on created_at, not sent_at) still surfaces the row
    # even though its sent_at is NULL — this query must also run on MySQL/SQLite.
    today = date.today().isoformat()
    windowed = client.get(
        "/api/communications", params={"date_from": today, "date_to": today}
    ).json()
    assert any(r["invoice_id"] == invoice["id"] for r in windowed["items"])
