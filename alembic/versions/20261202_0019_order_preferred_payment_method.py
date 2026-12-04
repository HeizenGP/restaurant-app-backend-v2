"""Store optional customer-selected preferred payment method on orders."""

import sqlalchemy as sa
from alembic import op

revision = "20261202_0019"
down_revision = "20261125_0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "orders",
        sa.Column("preferred_payment_method", sa.String(16), nullable=True),
        schema="public",
    )
    op.create_check_constraint(
        "ck_orders_preferred_payment_method",
        "orders",
        "preferred_payment_method IS NULL OR preferred_payment_method IN ('EFECTIVO', 'YAPE', 'PLIN', 'TARJETA')",
        schema="public",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_orders_preferred_payment_method",
        "orders",
        type_="check",
        schema="public",
    )
    op.drop_column("orders", "preferred_payment_method", schema="public")
