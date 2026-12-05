"""Errors of the email-sending flow reach the user in Spanish, say what went
wrong and what to do. Covers the invoice and quote send endpoints without an
SMTP account, the recipient checks and the mapping of transport errors."""

import aiosmtplib
import pytest

from app.core.errors import InvalidStateError
from app.modules.invoicing.emailer import NO_SMTP_MESSAGE, delivery_error_message


@pytest.fixture(scope="module")
def se_contact(client, admin):
    return client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Cliente Errores Envio SL",
        "email": "errores-envio@example.com",
    }).json()


@pytest.fixture(scope="module")
def se_series(client, admin):
    created = client.post("/api/catalog/series", json={
        "doc_type": "invoice", "prefix": "SEN", "format": "%YYYY%-%NNNN%",
        "year_reset": True, "is_default": False,
    })
    assert created.status_code == 201, created.text
    return created.json()


def _draft(client, path, contact, **extra):
    created = client.post(path, json={
        "contact_id": contact["id"], **extra,
        "lines": [{"description": "Servicio", "qty": "1", "unit_price": "10"}],
    })
    assert created.status_code == 201, created.text
    return created.json()


def test_no_smtp_message_is_spanish_and_actionable():
    assert "Configuración → Email" in NO_SMTP_MESSAGE
    assert "SMTP" in NO_SMTP_MESSAGE
    assert "No active" not in NO_SMTP_MESSAGE


def test_invoice_send_without_smtp_explains_what_to_do(client, admin, se_contact, se_series):
    draft = _draft(client, "/api/invoices", se_contact, series_id=se_series["id"])
    early = client.post(f"/api/invoices/{draft['id']}/send", json={})
    assert early.status_code == 422, early.text
    assert early.json()["detail"] == "Emite la factura antes de enviarla."

    issued = client.post(f"/api/invoices/{draft['id']}/issue")
    assert issued.status_code == 200, issued.text
    response = client.post(f"/api/invoices/{draft['id']}/send", json={})
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == NO_SMTP_MESSAGE
    # The failed attempt is recorded with the same Spanish text
    emails = client.get(f"/api/invoices/{draft['id']}/emails").json()
    assert emails[0]["status"] == "failed"
    assert emails[0]["error"] == NO_SMTP_MESSAGE


def test_invoice_send_without_recipient_is_spanish(client, admin, se_series):
    nobody = client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Cliente Sin Correo Envio SL",
    }).json()
    draft = _draft(client, "/api/invoices", nobody, series_id=se_series["id"])
    assert client.post(f"/api/invoices/{draft['id']}/issue").status_code == 200
    response = client.post(f"/api/invoices/{draft['id']}/send", json={})
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == (
        "El contacto no tiene email. Añádelo en su ficha o indica un destinatario."
    )


def test_quote_send_errors_are_spanish(client, admin, se_contact):
    quote = _draft(client, "/api/quotes", se_contact)
    early = client.post(f"/api/quotes/{quote['id']}/send", json={})
    assert early.json()["detail"] == "Emite el presupuesto antes de enviarlo."

    assert client.post(f"/api/quotes/{quote['id']}/issue").status_code == 200
    response = client.post(f"/api/quotes/{quote['id']}/send", json={})
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == NO_SMTP_MESSAGE


@pytest.mark.parametrize("exc, expected", [
    (InvalidStateError("Mensaje propio"), "Mensaje propio"),
    (aiosmtplib.SMTPAuthenticationError(535, "bad creds"), "usuario o la contraseña"),
    (aiosmtplib.SMTPSenderRefused(550, "no", "a@b.c"), "remitente"),
    (aiosmtplib.SMTPRecipientRefused(550, "no", "a@b.c"), "destinatario"),
    (aiosmtplib.SMTPConnectTimeoutError("timed out"), "no ha respondido a tiempo"),
    (TimeoutError(), "no ha respondido a tiempo"),
    (ConnectionRefusedError("refused"), "No se ha podido conectar"),
    (aiosmtplib.SMTPServerDisconnected("gone"), "No se ha podido conectar"),
    (ValueError("whatever"), "No se ha podido enviar el correo"),
])
def test_delivery_error_message_maps_transport_errors(exc, expected):
    message = delivery_error_message(exc)
    assert expected in message
    if not isinstance(exc, InvalidStateError):
        assert "Configuración → Email" in message or "email sea correcto" in message
    # The raw transport detail never reaches the user
    assert "bad creds" not in message and "whatever" not in message
