"""Consolidating detected subscriptions: price changes and truncated names."""

from datetime import date
from decimal import Decimal

from app.modules.reports.router import _consolidate_subscriptions, _same_merchant


def _months(*pairs):
    return set(pairs)


def test_price_change_with_truncated_name_merges_into_one():
    rows = [
        {"merchant": "CRISTINA FONT IMMOBILIARIA", "amount": Decimal("-835.25"),
         "months": _months((2024, 1), (2024, 2), (2024, 3)), "last_date": date(2024, 3, 5)},
        {"merchant": "CRISTINA FONT IMMOBILIARI", "amount": Decimal("-877.45"),
         "months": _months((2024, 4), (2024, 5)), "last_date": date(2024, 5, 5)},
    ]
    out = _consolidate_subscriptions(rows)
    assert len(out) == 1
    assert out[0]["amount"] == "877.45"       # most recent price wins
    assert out[0]["occurrences"] == 5         # union of active months
    assert out[0]["counterparty_name"] == "CRISTINA FONT IMMOBILIARIA"  # fuller name


def test_concurrent_amounts_same_months_stay_separate():
    # Two DKV charges billed in the same months -> two real policies, not a dup.
    rows = [
        {"merchant": "DKV SEGUROS", "amount": Decimal("-99.28"),
         "months": _months((2024, 1), (2024, 2)), "last_date": date(2024, 2, 1)},
        {"merchant": "DKV SEGUROS", "amount": Decimal("-90.66"),
         "months": _months((2024, 1), (2024, 2)), "last_date": date(2024, 2, 1)},
    ]
    assert len(_consolidate_subscriptions(rows)) == 2


def test_same_merchant_prefix_rules():
    assert _same_merchant("NETFLIX", "NETFLIX INTERNATIONAL")
    assert _same_merchant("SPOTIFY", "SPOTIFY")
    assert not _same_merchant("ABC", "ABCDEF")  # too short to merge safely
