"""One place that decides what a document looks like on the wire.

Invoices, credit notes and quotes share a table, and eight tools hand one back:
`invoice_get`, `quote_get`, and every write that returns the document it just
touched. When each of them decided independently what to send, the answer for
most of them was "everything" — `as_dict` on an ORM row walks
`__table__.columns`, so the row went out whole, `share_token` included.

`share_token` is the capability behind `{public_url}/share/{token}`: it reads the
document and downloads the PDF with **no authentication**, resolved
`untenanted()`. A capability like that in a model's transcript outlives the
conversation it appeared in.

The fix is not a longer denylist — `scrub` already drops key names it recognises,
and `share_token` is not the kind of name a denylist authors think to add. The
fix is that a document has one shape, defined here, and it is an allowlist: a
column added to `invoices` tomorrow is invisible to MCP until somebody puts it in
this tuple on purpose.
"""

from typing import Any

from app.mcp.shaping import project

DOCUMENT_FIELDS = (
    "id", "kind", "status", "full_number", "number", "series_id", "contact_id",
    "issue_date", "due_date", "currency", "fx_rate", "subtotal", "tax_total",
    "total", "tags", "payment_method", "notes", "issued_at", "sent_at",
    "rectifies_invoice_id", "source_quote_id",
)

DOCUMENT_LINE_FIELDS = (
    "position", "description", "qty", "unit_price", "discount_pct",
    "tax_rate_snapshot", "line_subtotal", "line_tax", "line_total",
)


def document(row: Any, *, include_lines: bool = True) -> dict[str, Any]:
    """Project an invoice/credit note/quote for the model.

    `include_lines` reads the relationship, which every caller reaches through
    `_load` (it eager-loads with `selectinload`), so this does not lazy-load
    inside the async session. Callers that did not go through `_load` must pass
    `include_lines=False`.
    """
    out = project(row, DOCUMENT_FIELDS)
    if include_lines:
        out["lines"] = [
            project(line, DOCUMENT_LINE_FIELDS) for line in getattr(row, "lines", [])
        ]
    return out
