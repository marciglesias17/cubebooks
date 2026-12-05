"""Import wizard: preview auto-detection, dry-run validate, and commit.

All data lives in its own namespace (year 2047, 'Wizard *' account names) so
it never collides with the other suites sharing the session database.
"""

import io
import json
from datetime import date

from openpyxl import Workbook

# MoraBanc/Holded-style export: title + metadata rows above the real header,
# semicolon delimiter, Spanish 1.234,56 decimals.
WIZARD_CSV = (
    "Extracto de movimientos\n"
    "Titular;ACME WIZARD SL\n"
    "Fecha operación;Concepto;Beneficiario;Importe;Divisa\n"
    "20/06/2047;TRANSFERENCIA RECIBIDA FRA W-1;CLIENTE UNO SL;1.234,56;EUR\n"
    "21/06/2047;COMISION MANTENIMIENTO;;-12,50;EUR\n"
    "22/06/2047;PAGO PROVEEDOR CLOUD;CLOUD GMBH;-104,50;EUR\n"
).encode()

DEBIT_CREDIT_CSV = (
    b"Fecha;Concepto;Debe;Haber\n"
    b"05/03/2047;COMPRA MATERIAL WIZARD;250,00;\n"
    b"06/03/2047;COBRO CLIENTE WIZARD;;1.500,00\n"
)


def _account(client, name):
    response = client.post("/api/banking/accounts", json={"name": name, "currency": "EUR"})
    assert response.status_code == 201, response.text
    return response.json()


def _csv_file(name, content):
    return {"file": (name, io.BytesIO(content), "text/csv")}


def test_preview_autodetects_structure(client, admin):
    response = client.post(
        "/api/banking/import/preview",
        files=_csv_file("extracto_wizard.csv", WIZARD_CSV),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["encoding"] == "utf-8"
    assert body["delimiter"] == ";"
    assert body["header_row"] == 2  # two title rows above the real header
    assert body["headers"] == ["Fecha operación", "Concepto", "Beneficiario", "Importe", "Divisa"]
    assert body["total_rows"] == 3
    assert len(body["rows"]) == 3
    assert body["rows"][0][0] == "20/06/2047"

    suggestions = body["suggestions"]
    assert suggestions["mapping"]["booking_date"] == "Fecha operación"
    assert suggestions["mapping"]["amount"] == "Importe"
    assert suggestions["mapping"]["description"] == "Concepto"
    assert suggestions["mapping"]["counterparty_name"] == "Beneficiario"
    assert suggestions["mapping"]["currency"] == "Divisa"
    assert suggestions["date_format"] == "%d/%m/%Y"
    assert suggestions["decimal_separator"] == ","
    assert suggestions["debit_credit_mode"] is False


def test_debit_credit_import_signs(client, admin):
    account = _account(client, "Wizard Debe/Haber 2047")

    preview = client.post(
        "/api/banking/import/preview",
        files=_csv_file("debe_haber.csv", DEBIT_CREDIT_CSV),
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["header_row"] == 0
    suggestions = body["suggestions"]
    assert suggestions["debit_credit_mode"] is True
    assert suggestions["debit_column"] == "Debe"
    assert suggestions["credit_column"] == "Haber"
    assert "amount" not in suggestions["mapping"]
    assert suggestions["decimal_separator"] == ","

    result = client.post(
        "/api/banking/import/commit",
        data={
            "account_id": account["id"],
            "mapping": json.dumps({"booking_date": "Fecha", "description": "Concepto"}),
            "date_format": "%d/%m/%Y",
            "decimal_separator": ",",
            "delimiter": ";",
            "header_row": "0",
            "debit_column": "Debe",
            "credit_column": "Haber",
        },
        files=_csv_file("debe_haber.csv", DEBIT_CREDIT_CSV),
    )
    assert result.status_code == 200, result.text
    assert result.json()["rows_imported"] == 2

    txs = client.get(
        "/api/banking/transactions", params={"account_id": account["id"]}
    ).json()["items"]
    amounts = {t["description"]: t["amount"] for t in txs}
    assert amounts["COMPRA MATERIAL WIZARD"] == "-250.00"  # debit → negative
    assert amounts["COBRO CLIENTE WIZARD"] == "1500.00"  # credit → positive


def test_validate_reports_bad_dates(client, admin):
    bad_csv = (
        b"Fecha;Concepto;Importe\n"
        b"10/04/2047;MOVIMIENTO OK WIZARD;100,00\n"
        b"not-a-date;MOVIMIENTO ROTO WIZARD;50,00\n"
        b"12/04/2047;OTRO OK WIZARD;-25,00\n"
    )

    response = client.post(
        "/api/banking/import/validate",
        data={
            "mapping": json.dumps(
                {"booking_date": "Fecha", "amount": "Importe", "description": "Concepto"}
            ),
            "date_format": "%d/%m/%Y",
            "decimal_separator": ",",
            "delimiter": ";",
            "header_row": "0",
        },
        files=_csv_file("bad_dates.csv", bad_csv),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["valid_rows"] == 2
    assert len(body["error_rows"]) == 1
    assert body["error_rows"][0]["row_number"] == 3  # 1-based, header is row 1
    assert "not-a-date" in body["error_rows"][0]["error"]
    assert body["sample"][0] == {
        "booking_date": "2047-04-10",
        "amount": "100.00",
        "description": "MOVIMIENTO OK WIZARD",
        "counterparty_name": None,
        "currency": None,
    }


def test_commit_saves_profile_and_dedupes_file(client, admin):
    account = _account(client, "Wizard Commit 2047")
    form = {
        "account_id": account["id"],
        "mapping": json.dumps({
            "booking_date": "Fecha operación",
            "amount": "Importe",
            "description": "Concepto",
            "counterparty_name": "Beneficiario",
            "currency": "Divisa",
        }),
        "date_format": "%d/%m/%Y",
        "decimal_separator": ",",
        "delimiter": ";",
        "header_row": "2",
        "save_profile_name": "Wizard MoraBanc 2047",
    }
    result = client.post(
        "/api/banking/import/commit",
        data=form,
        files=_csv_file("extracto_wizard.csv", WIZARD_CSV),
    )
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["rows_total"] == 3
    assert body["rows_imported"] == 3
    assert body["rows_duplicated"] == 0
    assert body["profile_id"]

    # The saved profile carries the wizard configuration (header offset folded
    # into skip_rows so the classic importer starts at the header line).
    profiles = client.get("/api/banking/profiles").json()
    saved = next(p for p in profiles if p["id"] == body["profile_id"])
    assert saved["name"] == "Wizard MoraBanc 2047"
    assert saved["skip_rows"] == 2
    assert saved["delimiter"] == ";"
    assert saved["decimal_separator"] == ","
    assert saved["date_format"] == "%d/%m/%Y"
    assert saved["column_mapping"]["booking_date"] == "Fecha operación"

    # Exact same file again → whole-file sha256 dedup, like the classic import
    repeat = client.post(
        "/api/banking/import/commit",
        data={k: v for k, v in form.items() if k != "save_profile_name"},
        files=_csv_file("extracto_wizard_bis.csv", WIZARD_CSV),
    )
    assert repeat.status_code == 409

    # The saved profile is reusable through the classic per-account endpoint
    other = _account(client, "Wizard Reuse 2047")
    reuse = client.post(
        f"/api/banking/accounts/{other['id']}/import",
        params={"profile_id": body["profile_id"]},
        files=_csv_file("extracto_wizard.csv", WIZARD_CSV),
    )
    assert reuse.status_code == 200, reuse.text
    assert reuse.json()["rows_imported"] == 3


def test_xlsx_roundtrip_preview_and_commit(client, admin):
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Movimientos 2047"])  # title row above the header
    sheet.append(["Date", "Description", "Amount"])
    sheet.append([date(2047, 7, 1), "WIZARD WIRE IN", 1097.25])
    sheet.append([date(2047, 7, 2), "WIZARD CARD FEE", -3.5])
    buffer = io.BytesIO()
    workbook.save(buffer)
    xlsx_bytes = buffer.getvalue()
    xlsx_mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    preview = client.post(
        "/api/banking/import/preview",
        files={"file": ("movimientos.xlsx", io.BytesIO(xlsx_bytes), xlsx_mime)},
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["header_row"] == 1
    assert body["headers"] == ["Date", "Description", "Amount"]
    assert body["total_rows"] == 2
    # Dates come back as ISO strings, numbers without float noise
    assert body["rows"] == [
        ["2047-07-01", "WIZARD WIRE IN", "1097.25"],
        ["2047-07-02", "WIZARD CARD FEE", "-3.5"],
    ]
    suggestions = body["suggestions"]
    assert suggestions["mapping"]["booking_date"] == "Date"
    assert suggestions["mapping"]["amount"] == "Amount"
    assert suggestions["mapping"]["description"] == "Description"
    assert suggestions["date_format"] == "%Y-%m-%d"
    assert suggestions["decimal_separator"] == "."

    account = _account(client, "Wizard XLSX 2047")
    form = {
        "account_id": account["id"],
        "mapping": json.dumps(
            {"booking_date": "Date", "amount": "Amount", "description": "Description"}
        ),
        "date_format": "%Y-%m-%d",
        "decimal_separator": ".",
        "header_row": "1",
    }
    result = client.post(
        "/api/banking/import/commit",
        data=form,
        files={"file": ("movimientos.xlsx", io.BytesIO(xlsx_bytes), xlsx_mime)},
    )
    assert result.status_code == 200, result.text
    assert result.json()["rows_imported"] == 2

    txs = client.get(
        "/api/banking/transactions", params={"account_id": account["id"]}
    ).json()["items"]
    assert sorted(t["amount"] for t in txs) == ["-3.50", "1097.25"]

    # Whole-file sha dedup hashes the raw uploaded bytes, Excel included
    repeat = client.post(
        "/api/banking/import/commit",
        data=form,
        files={"file": ("movimientos_bis.xlsx", io.BytesIO(xlsx_bytes), xlsx_mime)},
    )
    assert repeat.status_code == 409


# Wise's Spanish statement: the counterparty sits in a different column per
# movement type (payee / payer / merchant), and the card holder is the owner.
WISE_ES_CSV = (
    "Documento de identidad,Fecha,Cantidad,Divisa,Descripción,"
    "Nombre del pagador,Nombre del beneficiario,Número de cuenta del beneficiario,"
    "Comercio,Nombre completo del titular de la tarjeta\n"
    "CARD-2048001,03-02-2048,-7.50,EUR,Transacción con tarjeta de 7,,,,"
    "Gas Station Demo,Wizard Owner\n"
    "TRANSFER-2048002,04-02-2048,-120.00,EUR,Dinero enviado,,"
    "Proveedor Wizard SL,AD1200012030200359100100,,\n"
    "TRANSFER-2048003,05-02-2048,300.00,EUR,Dinero recibido,Cliente Wizard SL,,,,\n"
    "BALANCE-2048004,06-02-2048,-1.00,EUR,Comisión,,,,,\n"
).encode()


def test_wise_counterparty_falls_back_across_columns(client, admin):
    preview = client.post(
        "/api/banking/import/preview", files=_csv_file("wise_es.csv", WISE_ES_CSV)
    )
    assert preview.status_code == 200, preview.text
    suggested = preview.json()["suggestions"]["mapping"]
    assert suggested["counterparty_name"] == "Nombre del pagador"
    assert suggested["counterparty_iban"] == "Número de cuenta del beneficiario"
    assert suggested["external_id"] == "Documento de identidad"

    account = _account(client, "Wizard Wise 2048")
    result = client.post(
        "/api/banking/import/commit",
        data={
            "account_id": account["id"],
            "mapping": json.dumps(suggested),
            "date_format": "%d-%m-%Y",
            "decimal_separator": ".",
            "delimiter": ",",
            "save_profile_name": "Wizard Wise 2048",
        },
        files=_csv_file("wise_es.csv", WISE_ES_CSV),
    )
    assert result.status_code == 200, result.text
    assert result.json()["rows_imported"] == 4

    listed = client.get(
        "/api/banking/transactions",
        params={"account_id": account["id"], "date_from": "2048-02-01", "date_to": "2048-02-28"},
    ).json()
    by_amount = {tx["amount"]: tx for tx in listed["items"]}
    assert by_amount["-7.50"]["counterparty_name"] == "Gas Station Demo"
    assert by_amount["-120.00"]["counterparty_name"] == "Proveedor Wizard SL"
    assert by_amount["-120.00"]["counterparty_iban"] == "AD1200012030200359100100"
    assert by_amount["300.00"]["counterparty_name"] == "Cliente Wizard SL"
    # No counterparty column filled: the card holder must not be used instead
    assert by_amount["-1.00"]["counterparty_name"] is None

    profiles = client.get("/api/banking/profiles").json()
    saved = next(p for p in profiles if p["id"] == result.json()["profile_id"])
    assert saved["column_mapping"]["counterparty_name"] == [
        "Nombre del pagador", "Nombre del beneficiario", "Comercio",
    ]


def test_transactions_direction_filter(client, admin):
    account = next(
        a for a in client.get("/api/banking/accounts").json() if a["name"] == "Wizard Wise 2048"
    )
    params = {"account_id": account["id"]}
    incoming = client.get("/api/banking/transactions", params={**params, "direction": "in"}).json()
    outgoing = client.get("/api/banking/transactions", params={**params, "direction": "out"}).json()
    assert [tx["amount"] for tx in incoming["items"]] == ["300.00"]
    assert outgoing["total"] == 3
    # Sums cover the whole filtered set, per currency
    everything = client.get("/api/banking/transactions", params={**params, "limit": 1}).json()
    assert everything["sums"] == [
        {"currency": "EUR", "count": 4, "inflow": "300.00", "outflow": "-128.50",
         "net": "171.50"}
    ]
    assert outgoing["sums"][0]["count"] == 3
    assert outgoing["sums"][0]["inflow"] == "0.00"
    assert outgoing["sums"][0]["net"] == "-128.50"
    assert all(tx["amount"].startswith("-") for tx in outgoing["items"])


# MoraBanc export: "Concepto" is the operation type and "Detalle" names the
# counterparty; no column carries a counterparty-like header.
MORABANC_CSV = (
    "Fecha operación,Fecha valor,Concepto,Detalle,Importe,Divisa,Saldo,Cuenta:\n"
    "03/05/2049,03/05/2049,TRANSFERENCIA RECIBIDA,CLIENTE WIZARD DETALLE SL,1500.00,EUR,2500.00,\n"
    "04/05/2049,04/05/2049,RECIBO DOMICILIADO,PROVEEDOR WIZARD DETALLE SA,-80.25,EUR,2419.75,\n"
    "05/05/2049,05/05/2049,COMISION MANTENIMIENTO,,-6.00,EUR,2413.75,\n"
).encode()


def test_morabanc_detail_column_is_the_counterparty(client, admin):
    preview = client.post(
        "/api/banking/import/preview", files=_csv_file("morabanc.csv", MORABANC_CSV)
    )
    assert preview.status_code == 200, preview.text
    suggestions = preview.json()["suggestions"]
    suggested = suggestions["mapping"]
    assert suggested["booking_date"] == "Fecha operación"
    assert suggested["description"] == "Concepto"
    assert suggested["counterparty_name"] == "Detalle"
    assert suggested["amount"] == "Importe"
    assert suggested["currency"] == "Divisa"

    account = _account(client, "Wizard MoraBanc Detalle 2049")
    result = client.post(
        "/api/banking/import/commit",
        data={
            "account_id": account["id"],
            "mapping": json.dumps(suggested),
            "date_format": suggestions["date_format"],
            "decimal_separator": suggestions["decimal_separator"],
            "delimiter": ",",
            "header_row": "0",
        },
        files=_csv_file("morabanc.csv", MORABANC_CSV),
    )
    assert result.status_code == 200, result.text
    assert result.json()["rows_imported"] == 3

    listed = client.get(
        "/api/banking/transactions", params={"account_id": account["id"]}
    ).json()
    by_amount = {tx["amount"]: tx for tx in listed["items"]}
    assert by_amount["1500.00"]["description"] == "TRANSFERENCIA RECIBIDA"
    assert by_amount["1500.00"]["counterparty_name"] == "CLIENTE WIZARD DETALLE SL"
    assert by_amount["-80.25"]["counterparty_name"] == "PROVEEDOR WIZARD DETALLE SA"
    assert by_amount["-6.00"]["counterparty_name"] is None


def test_lone_detail_column_stays_the_description(client, admin):
    only_detail = (
        b"Fecha;Detalle;Importe\n"
        b"10/06/2049;MOVIMIENTO WIZARD SOLO DETALLE;100,00\n"
        b"11/06/2049;OTRO WIZARD SOLO DETALLE;-25,00\n"
    )
    preview = client.post(
        "/api/banking/import/preview", files=_csv_file("solo_detalle.csv", only_detail)
    )
    assert preview.status_code == 200, preview.text
    suggested = preview.json()["suggestions"]["mapping"]
    assert suggested["description"] == "Detalle"
    assert "counterparty_name" not in suggested


def test_detail_column_of_amounts_is_not_the_counterparty(client, admin):
    from app.modules.banking.wizard import _suggest

    headers = ["Fecha", "Concepto", "Importe", "Detalle del importe original"]
    for cells in (("12,50 USD", "-3,00 USD"), ("12,50", "-3,00"), ("$ 12.50", "USD 3.00")):
        data = [
            ["01/08/2049", "COMPRA WIZARD DETALLE", "-11,40", cells[0]],
            ["02/08/2049", "OTRA COMPRA WIZARD DETALLE", "-2,75", cells[1]],
        ]
        mapping = _suggest(headers, data).mapping
        assert mapping["description"] == "Concepto"
        assert mapping["amount"] == "Importe"
        assert "counterparty_name" not in mapping
        assert "Detalle del importe original" not in mapping.values()

    # Same header holding names is still the counterparty
    named = [
        ["01/08/2049", "TRANSFERENCIA", "100,00", "CLIENTE WIZARD DETALLE SL"],
        ["02/08/2049", "COMISION", "-2,75", ""],
    ]
    assert _suggest(headers, named).mapping["counterparty_name"] == (
        "Detalle del importe original"
    )


def test_transaction_sums_count_each_currency(client, admin):
    eur = _account(client, "Wizard Sumas EUR 2050")
    usd = client.post(
        "/api/banking/accounts",
        json={"name": "Wizard Sumas USD 2050", "currency": "USD"},
    )
    assert usd.status_code in (200, 201), usd.text
    for account, rows in (
        (eur, b"01/03/2050;SUMAS WIZARD UNO;10,00\n02/03/2050;SUMAS WIZARD DOS;-4,00\n"
              b"03/03/2050;SUMAS WIZARD TRES;1,00\n"),
        (usd.json(), b"04/03/2050;SUMAS WIZARD USD;-9,00\n"),
    ):
        result = client.post(
            "/api/banking/import/commit",
            data={
                "account_id": account["id"],
                "mapping": json.dumps(
                    {"booking_date": "Fecha", "description": "Concepto", "amount": "Importe"}
                ),
                "date_format": "%d/%m/%Y",
                "decimal_separator": ",",
                "delimiter": ";",
                "header_row": "0",
            },
            files=_csv_file("sumas.csv", b"Fecha;Concepto;Importe\n" + rows),
        )
        assert result.status_code == 200, result.text

    listed = client.get(
        "/api/banking/transactions", params={"q": "SUMAS WIZARD", "limit": 1}
    ).json()
    assert listed["total"] == 4
    assert listed["sums"] == [
        {"currency": "EUR", "count": 3, "inflow": "11.00", "outflow": "-4.00", "net": "7.00"},
        {"currency": "USD", "count": 1, "inflow": "0.00", "outflow": "-9.00", "net": "-9.00"},
    ]


def test_wise_details_type_is_never_the_counterparty(client, admin):
    for header in ("Tipo de detalles de transacción", "Transaction Details Type"):
        wise = (
            f"Documento de identidad,Fecha,Cantidad,Divisa,Descripción,{header}\n"
            "CARD-2049001,03-07-2049,-7.50,EUR,Transacción con tarjeta Wizard,CARD\n"
            "TRANSFER-2049002,04-07-2049,-120.00,EUR,Dinero enviado Wizard,TRANSFER\n"
            "DEPOSIT-2049003,05-07-2049,300.00,EUR,Dinero recibido Wizard,DEPOSIT\n"
        ).encode()
        preview = client.post(
            "/api/banking/import/preview", files=_csv_file("wise_tipo.csv", wise)
        )
        assert preview.status_code == 200, preview.text
        suggested = preview.json()["suggestions"]["mapping"]
        assert suggested["description"] == "Descripción"
        assert "counterparty_name" not in suggested
        assert header not in suggested.values()

    # Nor a per-row fallback when the user maps a real counterparty column
    from app.modules.banking.wizard import _counterparty_fallbacks

    headers = ["Fecha", "Descripción", "Beneficiario", "Tipo de detalles de transacción",
               "Transaction Details Type", "Detalle"]
    assert _counterparty_fallbacks(headers, {"counterparty_name": "Beneficiario"}) == []
