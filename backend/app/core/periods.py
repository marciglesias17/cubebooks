"""Period filtering for document lists (invoices, quotes, expenses).

Drafts, and expenses still in review, have no issue date yet. Filtering on
``issue_date`` alone would drop them from any list with a period, so whoever
created one would lose sight of it. Such a document belongs to the period in
which it was created, until it gets a real issue date.
"""

from datetime import date
from typing import Any

from sqlalchemy import ColumnElement, Date, func


def effective_date(model: Any) -> ColumnElement[date]:
    """Issue date, or the creation day when the document has none yet."""
    # date() exists on PostgreSQL and SQLite; CAST(.. AS DATE) is not portable
    # (SQLite would turn the timestamp into its year).
    return func.coalesce(model.issue_date, func.date(model.created_at, type_=Date))


def period_conditions(
    model: Any, date_from: date | None, date_to: date | None
) -> list[ColumnElement[bool]]:
    """WHERE conditions restricting `model` to the period, on its effective date."""
    day = effective_date(model)
    conditions: list[ColumnElement[bool]] = []
    if date_from is not None:
        conditions.append(day >= date_from)
    if date_to is not None:
        conditions.append(day <= date_to)
    return conditions
