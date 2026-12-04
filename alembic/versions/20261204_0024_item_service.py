"""Snapshot the service destination and record per-item preparation and delivery."""

from alembic import op

revision = "20261204_0024"
down_revision = "20261204_0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE public.products ADD COLUMN requires_kitchen boolean NOT NULL DEFAULT true"
    )
    op.execute(
        """
        UPDATE public.products SET requires_kitchen = false
        WHERE id IN (
            'b0010005-0000-4000-a000-000000000002',
            'b0010005-0000-4000-a000-000000000003'
        )
        """
    )
    op.execute(
        "ALTER TABLE public.order_items ADD COLUMN requires_kitchen boolean NOT NULL DEFAULT true"
    )
    op.execute(
        """
        CREATE TABLE public.item_service_events (
            item_id uuid NOT NULL REFERENCES public.order_items(id) ON DELETE RESTRICT,
            stage varchar(12) NOT NULL CHECK (stage IN ('STARTED','READY','DELIVERED')),
            quantity integer NOT NULL CHECK (quantity > 0),
            actor_id uuid NOT NULL REFERENCES public.users(id) ON DELETE RESTRICT,
            recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (item_id, stage, quantity)
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE public.item_service_events")
    op.execute("ALTER TABLE public.order_items DROP COLUMN requires_kitchen")
    op.execute("ALTER TABLE public.products DROP COLUMN requires_kitchen")
