"""Index and FK on bank_transactions.category_id -> categories.id.

The model always declared the foreign key (and the 0009 baseline creates it),
but production got that column through a manual ALTER without it. Guarded: it
does nothing when the FK already exists (fresh databases), and it never blocks
a start: with orphan rows (category_id pointing to no category) it only logs a
warning with the count and moves on.

Revision ID: 0010
Revises: 0009
"""

import logging

import sqlalchemy as sa

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

log = logging.getLogger("cubebooks.migrate")

TABLE = "bank_transactions"


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    has_fk = any(
        fk["constrained_columns"] == ["category_id"] and fk["referred_table"] == "categories"
        for fk in insp.get_foreign_keys(TABLE)
    )
    if has_fk:
        return
    orphans = bind.execute(
        sa.text(
            f"SELECT COUNT(*) FROM {TABLE} t "
            "LEFT JOIN categories c ON c.id = t.category_id "
            "WHERE t.category_id IS NOT NULL AND c.id IS NULL"
        )
    ).scalar()
    if orphans:
        log.warning(
            "No se crea la FK %s.category_id -> categories: %s filas con categoria inexistente.",
            TABLE,
            orphans,
        )
        return
    # Unnamed on purpose, like the baseline: MySQL names it bank_transactions_ibfk_N
    # and creates the supporting index `category_id` by itself.
    op.create_foreign_key(None, TABLE, "categories", ["category_id"], ["id"])


def downgrade() -> None:
    pass
