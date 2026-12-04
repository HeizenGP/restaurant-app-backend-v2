"""Add cash_shift_movements table and delivery dispatch fields on orders."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261204_0026"
down_revision: str | Sequence[str] | None = "20261204_0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "cash_shift_movements",
        sa.Column(
            "id",
            sa.Uuid(),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "cash_shift_id",
            sa.Uuid(),
            sa.ForeignKey("public.cash_shifts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("reason", sa.String(length=240), nullable=False),
        sa.Column(
            "recorded_by_id",
            sa.Uuid(),
            sa.ForeignKey("public.users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.CheckConstraint("kind IN ('IN', 'OUT')", name="ck_cash_shift_movements_kind"),
        sa.CheckConstraint("amount > 0", name="ck_cash_shift_movements_amount_positive"),
        sa.CheckConstraint(
            "btrim(reason) <> ''", name="ck_cash_shift_movements_reason_not_blank"
        ),
        schema="public",
    )
    op.create_index(
        "ix_cash_shift_movements_shift",
        "cash_shift_movements",
        ["cash_shift_id", "recorded_at"],
        schema="public",
    )
    op.add_column(
        "orders",
        sa.Column("delivery_driver_name", sa.String(length=120), nullable=True),
        schema="public",
    )
    op.add_column(
        "orders",
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        schema="public",
    )


def downgrade() -> None:
    op.drop_column("orders", "dispatched_at", schema="public")
    op.drop_column("orders", "delivery_driver_name", schema="public")
    op.drop_index(
        "ix_cash_shift_movements_shift",
        table_name="cash_shift_movements",
        schema="public",
    )
    op.drop_table("cash_shift_movements", schema="public")
