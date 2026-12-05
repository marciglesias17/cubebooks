"""Merchant-dictionary categorization (the free, offline first pass)."""

import pytest

from app.modules.banking.categorize import rule_category


@pytest.mark.parametrize(
    "counterparty,description,expected",
    [
        ("VISA NETFLIX.COM/", "Càrrec targetes", "Suscripciones"),
        ("VISA Spotify P28BBDEA98/", "Càrrec targetes", "Suscripciones"),
        ("Rebut de ANDORRA TELECOM, S.A.U", "", "Telefonía e internet"),
        ("MERCADONA", "MERCADONA COMPRA", "Supermercado"),
        ("VISA REPSOL 1234/", "", "Gasolina"),
        ("Es Meroil Ordino ORDINO", "Transacción con tarjeta de 7,50 EUR", "Gasolina"),
        ("APARCAMENT VALIRA", "", "Parkings"),
        ("Es Moeve Rentatplus AV TA SANTA COLOMA", "", "Gasolina"),
        ("NORAUTO SANT BOI", "", "Taller"),
        ("Rebut de FINANCERA D ASSEGURANCES", "", "Seguros"),
        ("AUTOPISTAS AP7", "peaje", "Vehículo"),
        ("Estanc Tabacs N 229 BARCELONA", "", "Tabaco"),
        ("COTIT.AUTONOMS", "Recibo domiciliado", "Seguridad social"),
        ("DESP.D'ADMCIO", "Gastos de admin.", "Comisiones bancarias"),
        ("VISA AMAZON.ES/", "", "Compras"),
        ("VISA Amazon Prime*ZD9226W44/", "", "Suscripciones"),
        ("ZARA HOME ANDORRA", "", "Hogar"),
        ("ZARA ANDORRA", "", "Ropa y calzado"),
        ("VISA UBER TRIP/", "", "Transporte"),
        # Short keywords must not fire inside longer words
        ("Sushisom Viladencans Sl VILADECANS", "", "Restaurantes"),
        ("Paul SANT FRANCES", "Transacción con tarjeta de 16,29 GBP emitida", None),
        ("VISA CASSA DE LA SELVA/", "", None),
        ("Mangopay", "Has recibido dinero de Mangopay", None),
        ("Aws Emea aws.amazon.co", "", "Suscripciones"),
        ("Auto Escola Les Valls 2", "", "Vehículo"),
        ("Rebut DKV SEGUROS Y REASEGUROS, S.A", "", "Salud"),
        ("CRISTINA FONT IMMOBILIARIA", "", "Vivienda"),
        ("VISA GRANDVALIRA/", "", "Ocio"),
        ("BOOKING.COM", "", "Viajes"),
        ("", "TRANSFERENCIA NOMINA EMPRESA SL", "Nómina"),
        # Nothing recognizable -> left for the AI pass.
        ("VISA UNKNOWNSHOP Qbefore/", "random", None),
    ],
)
def test_rule_category(counterparty, description, expected):
    assert rule_category(counterparty, description) == expected


def test_rule_category_falls_back_when_the_org_lacks_the_specific_category():
    """An organization created before "Vehículo"/"Telefonía e internet" existed
    keeps getting the broader category the keyword used to map to."""
    old_set = {"transporte", "suscripciones", "otros gastos"}
    assert rule_category("VISA REPSOL 1234/", "", old_set) == "Transporte"
    assert rule_category("Rebut de ANDORRA TELECOM, S.A.U", "", old_set) == "Suscripciones"
    # With "Vehículo" but none of its finer categories, fuel stays in "Vehículo"
    assert rule_category("VISA REPSOL 1234/", "", old_set | {"vehículo"}) == "Vehículo"
    assert rule_category("Rebut BECIER ASSEGURANCES, S.A.U", "", {"salud"}) == "Salud"
    # A keyword whose only category is missing matches nothing
    assert rule_category("Estanc Tabacs N 229", "", old_set) is None


def test_income_categories_are_not_offered_to_charges():
    expense_only = {"comisiones bancarias", "otros gastos"}
    everything = expense_only | {"intereses y dividendos"}
    assert rule_category("INTS. N/FAVOR", "Cargo intereses", expense_only) is None
    assert rule_category("", "Abono intereses", everything) == "Intereses y dividendos"
