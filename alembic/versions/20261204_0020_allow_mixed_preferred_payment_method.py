"""Allow MIXTO as customer-selected preferred_payment_method on orders."""

from alembic import op

revision = "20261204_0020"
down_revision = "20261202_0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint(
        "ck_orders_preferred_payment_method",
        "orders",
        type_="check",
        schema="public",
    )
    op.create_check_constraint(
        "ck_orders_preferred_payment_method",
        "orders",
        "preferred_payment_method IS NULL "
        "OR preferred_payment_method IN ('EFECTIVO', 'YAPE', 'PLIN', 'TARJETA', 'MIXTO')",
        schema="public",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_orders_preferred_payment_method",
        "orders",
        type_="check",
        schema="public",
    )
    op.create_check_constraint(
        "ck_orders_preferred_payment_method",
        "orders",
        "preferred_payment_method IS NULL "
        "OR preferred_payment_method IN ('EFECTIVO', 'YAPE', 'PLIN', 'TARJETA')",
        schema="public",
    )
