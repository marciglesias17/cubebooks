"""Merchant normalization used by subscription detection and categorization."""

import pytest

from app.modules.banking.merchants import display_merchant, normalize_merchant


@pytest.mark.parametrize(
    "counterparty,expected",
    [
        # Card descriptors carry a per-transaction ref that must be dropped so
        # the same subscription collapses to one key every month.
        ("VISA Spotify P28BBDEA98/", "SPOTIFY"),
        ("VISA Spotify P2A9D99F16/Stockholm", "SPOTIFY"),
        ("VISA NETFLIX.COM/", "NETFLIX"),
        ("VISA Amazon Prime*ZD9226W44/amazon.", "AMAZON PRIME"),
        ("VISA WWW.AMAZON.* R69GY8NM4/LUXEMBO", "AMAZON"),
        # SEPA direct debits: strip "Rebut de" and the legal suffix.
        ("Rebut de ANDORRA TELECOM, S.A.U", "ANDORRA TELECOM"),
        ("Rebut DKV SEGUROS Y REASEGUROS, S.A", "DKV SEGUROS Y REASEGUROS"),
        ("VISA CAFE DEMO/", "CAFE DEMO"),
        # Nothing usable.
        (None, None),
        ("", None),
        ("VISA 1234567/", None),  # only a reference number left
    ],
)
def test_normalize_merchant(counterparty, expected):
    assert normalize_merchant(counterparty) == expected


def test_spotify_variants_share_one_key():
    variants = [
        "VISA Spotify P28BBDEA98/",
        "VISA Spotify P29DD0500F/",
        "VISA Spotify P2A9D99F16/Stockholm",
        "VISA Spotify P2B6B5FFD7/",
    ]
    keys = {normalize_merchant(v) for v in variants}
    assert keys == {"SPOTIFY"}


def test_display_merchant():
    assert display_merchant("AMAZON PRIME") == "Amazon Prime"
