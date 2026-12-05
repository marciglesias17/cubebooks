"""Merchant-name normalization for bank counterparties.

Card and SEPA descriptors wrap the real merchant in scheme prefixes ("VISA "),
per-transaction reference tokens ("P28BBDEA98") and location/routing suffixes
("/Stockholm"), so the same subscription looks different every month. Collapsing
them to a stable merchant key lets recurrence detection and rule-based
categorization group the movements that belong together.
"""

import re
import unicodedata

# Leading payment-scheme / operation words that sit before the real merchant.
_PREFIX = re.compile(
    r"^(?:"
    r"visa|mastercard|maestro|mc|"
    r"rebut\s+de|rebut|"
    r"domicili\w*|domiciliacio\w*|sepa(?:\s+\w+){0,2}|"
    r"carrec\s+targetes(?:\s+de\s+credit)?(?:\s+\w+)?|carrec|"
    r"pago|compra|transferencia|bizum(?:\s+\w+)?"
    r")\b[\s.:-]*",
    re.IGNORECASE,
)

# Trailing legal-form suffixes ("ANDORRA TELECOM, S.A.U", "NETFLIX ... B.V").
_LEGAL = re.compile(
    r"[\s,]+(?:s\.?a\.?u?|s\.?l\.?u?|b\.?v\.?|s\.?c\.?p|inc|ltd|llc|gmbh|"
    r"sarl|sau|slu|sa|sl)\.?\s*$",
    re.IGNORECASE,
)

# A whitespace token that contains a digit is almost always a transaction ref.
_REF = re.compile(r"\b\S*\d\S*\b")


def _strip_accents(value: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKD", value) if not unicodedata.combining(c)
    )


def normalize_merchant(counterparty: str | None, description: str | None = None) -> str | None:
    """Stable upper-case merchant key, or None when nothing usable is present.

    'VISA Spotify P28BBDEA98/Stockholm'   -> 'SPOTIFY'
    'VISA Amazon Prime*ZD9226W44/amazon.' -> 'AMAZON PRIME'
    'VISA NETFLIX.COM/'                    -> 'NETFLIX'
    'Rebut de ANDORRA TELECOM, S.A.U'      -> 'ANDORRA TELECOM'
    """
    raw = (counterparty or description or "").strip()
    if not raw:
        return None
    text = _strip_accents(raw).split("/", 1)[0]     # drop "/Stockholm", "/LUXEMBO"
    text = _PREFIX.sub("", text).strip()            # drop "VISA ", "Rebut de "
    text = _LEGAL.sub("", text)                     # drop ", S.A.U" while dots survive
    text = re.sub(r"[*_.,;:#]+", " ", text)         # glued punctuation -> space
    text = _REF.sub(" ", text)                      # drop ref tokens "P28BBDEA98"
    text = re.sub(r"\s+", " ", text).strip().upper()
    text = re.sub(r"^WWW\s+", "", text)             # "WWW AMAZON" -> "AMAZON"
    text = re.sub(r"\s+(?:COM|NET|ORG)$", "", text)  # "NETFLIX COM" -> "NETFLIX"
    # A bare number or a 1-2 char leftover is not a usable merchant name.
    return text if len(text) >= 3 else None


def display_merchant(normalized: str) -> str:
    """Human-facing casing for a normalized merchant key ('SPOTIFY' -> 'Spotify')."""
    return normalized.title()
