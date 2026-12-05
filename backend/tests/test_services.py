"""Service catalog CRUD plus service-aware invoice lines: defaults copied
from the catalog entry, explicit line values always winning."""

import uuid
from decimal import Decimal


def _default_tax(client):
    taxes = client.get("/api/catalog/taxes").json()
    return next(t for t in taxes if t["is_default"])


def _other_tax(client):
    """Any seeded tax that is not the default one (different rate)."""
    default = _default_tax(client)
    taxes = client.get("/api/catalog/taxes").json()
    return next(t for t in taxes if not t["is_default"] and t["rate"] != default["rate"])


def _invoice_series(client):
    series = client.get("/api/catalog/series").json()
    return next(s for s in series if s["doc_type"] == "invoice")


def test_service_crud_and_search(client, admin):
    tax = _default_tax(client)

    created = client.post("/api/services", json={
        "code": "CONS", "name": "Consultoria tecnica",
        "description": "Tarifa por hora", "unit_price": "80.00",
        "tax_id": tax["id"],
    })
    assert created.status_code == 201, created.text
    svc = created.json()
    assert svc["active"] is True
    assert svc["tax_id"] == tax["id"]
    assert svc["category_id"] is None
    assert Decimal(svc["unit_price"]) == Decimal("80")

    other = client.post("/api/services", json={
        "code": "HOST", "name": "Alojamiento anual", "unit_price": "150",
    })
    assert other.status_code == 201, other.text

    fetched = client.get(f"/api/services/{svc['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["name"] == "Consultoria tecnica"

    # Plain array ordered by name, with tax/category references included
    listing = client.get("/api/services").json()
    assert isinstance(listing, list)
    names = [s["name"] for s in listing]
    assert names == sorted(names)
    assert all("tax_id" in s and "category_id" in s for s in listing)

    # q matches name and code
    by_name = client.get("/api/services", params={"q": "consultoria"}).json()
    assert [s["id"] for s in by_name] == [svc["id"]]
    by_code = client.get("/api/services", params={"q": "HOST"}).json()
    assert [s["id"] for s in by_code] == [other.json()["id"]]

    # Update: price change persists
    updated = client.put(f"/api/services/{svc['id']}", json={
        "code": "CONS", "name": "Consultoria tecnica",
        "description": "Tarifa por hora", "unit_price": "90.00",
        "tax_id": tax["id"],
    })
    assert updated.status_code == 200, updated.text
    assert Decimal(updated.json()["unit_price"]) == Decimal("90")

    missing = client.get(f"/api/services/{uuid.uuid4()}")
    assert missing.status_code == 404


def test_service_code_unique(client, admin):
    first = client.post("/api/services", json={"code": "UNIQ-1", "name": "Servicio uno"})
    assert first.status_code == 201, first.text
    second = client.post("/api/services", json={"code": "UNIQ-2", "name": "Servicio dos"})
    assert second.status_code == 201, second.text

    # Duplicate code on create
    dup = client.post("/api/services", json={"code": "UNIQ-1", "name": "Otro servicio"})
    assert dup.status_code == 409, dup.text

    # Duplicate code via update
    collide = client.put(f"/api/services/{second.json()['id']}", json={
        "code": "UNIQ-1", "name": "Servicio dos",
    })
    assert collide.status_code == 409, collide.text

    # Keeping its own code is not a conflict
    keep = client.put(f"/api/services/{second.json()['id']}", json={
        "code": "UNIQ-2", "name": "Servicio dos renombrado",
    })
    assert keep.status_code == 200, keep.text

    # Codeless services never conflict with each other
    for _ in range(2):
        assert client.post("/api/services", json={"name": "Sin codigo"}).status_code == 201


def test_service_archive_and_active_filter(client, admin):
    svc = client.post("/api/services", json={"code": "ARCH", "name": "Archivable"}).json()

    archived = client.post(f"/api/services/{svc['id']}/archive")
    assert archived.status_code == 200, archived.text
    assert archived.json()["active"] is False

    active_ids = [s["id"] for s in client.get("/api/services", params={"active": True}).json()]
    assert svc["id"] not in active_ids
    inactive_ids = [s["id"] for s in client.get("/api/services", params={"active": False}).json()]
    assert svc["id"] in inactive_ids
    all_ids = [s["id"] for s in client.get("/api/services").json()]
    assert svc["id"] in all_ids


def test_invoice_line_defaults_from_service(client, admin):
    tax = _default_tax(client)
    series = _invoice_series(client)
    svc = client.post("/api/services", json={
        "code": "SVC-DEF", "name": "Mantenimiento mensual",
        "description": "Servidores y copias de seguridad",
        "unit_price": "100.00", "tax_id": tax["id"],
    }).json()
    contact = client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Cliente Servicios SL",
    }).json()

    # Only {service_id, qty}: description, price and tax come from the catalog
    invoice = client.post("/api/invoices", json={
        "contact_id": contact["id"], "series_id": series["id"],
        "lines": [{"service_id": svc["id"], "qty": "2"}],
    })
    assert invoice.status_code == 201, invoice.text
    data = invoice.json()
    line = data["lines"][0]
    assert line["service_id"] == svc["id"]
    assert line["description"] == "Mantenimiento mensual\nServidores y copias de seguridad"
    assert Decimal(line["unit_price"]) == Decimal("100")
    assert line["tax_id"] == tax["id"]
    assert data["subtotal"] == "200.00"
    assert data["tax_total"] == "9.00"    # 4.5% IGI on 200
    assert data["total"] == "209.00"

    # Unknown service on a line -> 404
    missing = client.post("/api/invoices", json={
        "contact_id": contact["id"],
        "lines": [{"service_id": str(uuid.uuid4()), "qty": "1"}],
    })
    assert missing.status_code == 404, missing.text


def test_invoice_line_explicit_values_win(client, admin):
    tax = _default_tax(client)
    other_tax = _other_tax(client)
    svc = client.post("/api/services", json={
        "code": "SVC-OVR", "name": "Soporte estandar",
        "unit_price": "100.00", "tax_id": tax["id"],
    }).json()
    contact = client.post("/api/contacts", json={
        "kind": "customer", "legal_name": "Cliente Overrides SL",
    }).json()

    invoice = client.post("/api/invoices", json={
        "contact_id": contact["id"],
        "lines": [{
            "service_id": svc["id"], "qty": "1",
            "description": "Soporte con condiciones pactadas",
            "unit_price": "50", "tax_id": other_tax["id"],
        }],
    })
    assert invoice.status_code == 201, invoice.text
    data = invoice.json()
    line = data["lines"][0]
    assert line["description"] == "Soporte con condiciones pactadas"
    assert Decimal(line["unit_price"]) == Decimal("50")
    assert line["tax_id"] == other_tax["id"]

    expected_tax = (Decimal("50") * Decimal(other_tax["rate"]) / 100).quantize(Decimal("0.01"))
    assert Decimal(data["subtotal"]) == Decimal("50.00")
    assert Decimal(data["tax_total"]) == expected_tax
    assert Decimal(data["total"]) == Decimal("50.00") + expected_tax

    # Lines without a service keep working exactly as before
    plain = client.post("/api/invoices", json={
        "contact_id": contact["id"],
        "lines": [{"description": "Linea manual", "qty": "1", "unit_price": "10"}],
    })
    assert plain.status_code == 201, plain.text
    plain_line = plain.json()["lines"][0]
    assert plain_line["service_id"] is None
    assert plain.json()["total"] == "10.00"
