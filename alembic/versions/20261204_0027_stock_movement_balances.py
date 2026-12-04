"""Record the stock balance after each new inventory movement."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261204_0027"
down_revision: str | Sequence[str] | None = "20261204_0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "stock_movements", sa.Column("quantity_after", sa.Integer(), nullable=True), schema="public"
    )


def downgrade() -> None:
    op.drop_column("stock_movements", "quantity_after", schema="public")
