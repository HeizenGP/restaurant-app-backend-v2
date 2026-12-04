"""Archive completed physical counts and associate their inventory movements."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261204_0028"
down_revision = "20261204_0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "stock_count_sessions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "actor_id", sa.Uuid(),
            sa.ForeignKey("public.users.id", ondelete="RESTRICT"), nullable=False,
        ),
        sa.Column("actor_name", sa.String(160)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("entries", JSONB()),
        schema="public",
    )
    op.create_index(
        "ix_stock_count_sessions_finished", "stock_count_sessions",
        [sa.text("finished_at DESC"), "id"], schema="public",
    )
    op.add_column(
        "stock_movements",
        sa.Column(
            "count_session_id", sa.Uuid(),
            sa.ForeignKey("public.stock_count_sessions.id", ondelete="RESTRICT"),
        ),
        schema="public",
    )
    op.create_index(
        "ux_stock_movements_count_session_product", "stock_movements",
        ["count_session_id", "product_id"], unique=True,
        postgresql_where=sa.text("count_session_id IS NOT NULL"), schema="public",
    )


def downgrade() -> None:
    op.drop_index("ux_stock_movements_count_session_product", table_name="stock_movements", schema="public")
    op.drop_column("stock_movements", "count_session_id", schema="public")
    op.drop_index("ix_stock_count_sessions_finished", table_name="stock_count_sessions", schema="public")
    op.drop_table("stock_count_sessions", schema="public")
