"""Store optional per-dish notes on order_items."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261204_0022"
down_revision: str | Sequence[str] | None = "20261204_0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "order_items",
        sa.Column("notes", sa.String(length=240), nullable=True),
        schema="public",
    )


def downgrade() -> None:
    op.drop_column("order_items", "notes", schema="public")
