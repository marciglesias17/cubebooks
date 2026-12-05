"""Response shaping: the primary defense against oversized tool payloads.

Applied *before* serialization, unlike the byte-level truncation in
`protocol.py`, which is the last-resort backstop. An ERP listing is verbose —
an invoice carries lines, taxes and snapshots — and a model asked "how much did
I bill in Q1" does not need any of it. Shaping picks the fields the question
needs; truncation only stops a runaway.

Every helper reports the **real total**, so 25 returned rows are never mistaken
for the whole set.
"""

from collections.abc import Iterable, Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Any


def money(value: object) -> str | None:
    """Render an amount the way the REST API does: a 2-decimal string.

    Never a float. `0.1 + 0.2` in a model's context becomes an answer about an
    invoice total that is wrong in the second decimal, and nobody notices until
    it is in a tax return.
    """
    if value is None:
        return None
    if not isinstance(value, Decimal):
        value = Decimal(str(value))
    return str(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def total_of(values: Iterable[object]) -> str:
    acc = Decimal("0")
    for value in values:
        if value is None:
            continue
        acc += value if isinstance(value, Decimal) else Decimal(str(value))
    return money(acc)


def project(record: object, fields: Sequence[str]) -> dict[str, Any]:
    """Keep only `fields` from a record, whether it is a dict, an ORM row or a
    Pydantic model. Missing fields are omitted rather than rendered as null:
    a null in a listing reads to the model as "this invoice has no number",
    which is a different statement from "I did not send you the number"."""
    out: dict[str, Any] = {}
    for name in fields:
        if isinstance(record, dict):
            if name in record:
                out[name] = record[name]
            continue
        value = getattr(record, name, None)
        if value is not None:
            out[name] = value
    return out


def page(
    rows: Sequence[Any],
    *,
    limit: int,
    offset: int = 0,
    fields: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Slice a result set and describe the slice honestly.

    `has_more` and `next_offset` exist so the model can ask for the rest
    without guessing; `total` is the size of the *filtered* set, not of the
    page, so "how many invoices are overdue" is answerable from one call.
    """
    total = len(rows)
    window = rows[offset : offset + limit]
    items = [project(row, fields) for row in window] if fields else list(window)
    has_more = offset + len(window) < total
    out: dict[str, Any] = {"items": items, "total": total, "returned": len(items)}
    if has_more:
        out["has_more"] = True
        out["next_offset"] = offset + len(window)
    return out


def top_n(rows: Sequence[Any], n: int, *, key: str | None = None) -> dict[str, Any]:
    """The n largest entries plus the real total, for rankings where the tail
    is noise (spending by supplier, sales by customer)."""
    ordered = rows
    if key is not None:
        ordered = sorted(
            rows,
            key=lambda r: Decimal(str((r.get(key) if isinstance(r, dict) else getattr(r, key, 0)) or 0)),
            reverse=True,
        )
    return {"items": list(ordered[:n]), "total": len(rows), "returned": min(n, len(rows))}


def summarize_series(points: Sequence[dict[str, Any]], value_key: str, keep: int = 24) -> dict[str, Any]:
    """Reduce a time series to statistics plus a downsampled curve.

    A 365-point cashflow series is 20 KB of JSON answering a question the
    statistics already answer. `downsample` always keeps the **last** point: a
    naive slice drops it whenever the length is not a multiple of the step, and
    the most recent value is the one most often asked about.
    """
    if not points:
        return {"samples": 0, "points": []}

    values = [Decimal(str(p.get(value_key) or 0)) for p in points]
    curve = points
    if len(points) > keep:
        step = max(1, len(points) // keep)
        curve = points[::step]
        if curve[-1] is not points[-1]:
            curve = [*curve, points[-1]]

    return {
        "samples": len(points),
        "min": money(min(values)),
        "max": money(max(values)),
        "avg": money(sum(values) / len(values)),
        "last": money(values[-1]),
        "points": curve,
        "downsampled": len(curve) < len(points),
    }


def truncation_note(shown: int, total: int, what: str) -> str | None:
    if shown >= total:
        return None
    return (
        f"Mostrando {shown} de {total} {what}. "
        "Filtra o pagina (usa `offset`) para ver el resto."
    )
