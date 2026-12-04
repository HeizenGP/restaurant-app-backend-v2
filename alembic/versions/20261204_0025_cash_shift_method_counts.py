"""Persist optional per-method report counts (Yape, Plin, Tarjeta) on cash_shifts."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261204_0025"
down_revision: str | Sequence[str] | None = "20261204_0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "cash_shifts",
        sa.Column("counted_yape", sa.Numeric(12, 2), nullable=True),
        schema="public",
    )
    op.add_column(
        "cash_shifts",
        sa.Column("counted_plin", sa.Numeric(12, 2), nullable=True),
        schema="public",
    )
    op.add_column(
        "cash_shifts",
        sa.Column("counted_card", sa.Numeric(12, 2), nullable=True),
        schema="public",
    )
    op.create_check_constraint(
        "ck_cash_shift_digital_counts",
        "cash_shifts",
        "(counted_yape IS NULL OR counted_yape >= 0) "
        "AND (counted_plin IS NULL OR counted_plin >= 0) "
        "AND (counted_card IS NULL OR counted_card >= 0)",
        schema="public",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_cash_shift_digital_counts",
        "cash_shifts",
        schema="public",
        type_="check",
    )
    op.drop_column("cash_shifts", "counted_card", schema="public")
    op.drop_column("cash_shifts", "counted_plin", schema="public")
    op.drop_column("cash_shifts", "counted_yape", schema="public")
