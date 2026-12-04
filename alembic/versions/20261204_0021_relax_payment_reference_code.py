"""Allow 4-12 char alphanumeric operation codes in payments.reference_code."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261204_0021"
down_revision: str | Sequence[str] | None = "20261204_0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_PAYMENT_METHOD_CHECK = (
    "(kind = 'ADVANCE' AND reference_code IS NULL) OR "
    "(kind = 'COLLECTION' AND method_code IS NOT NULL AND ("
    "(method_code = 'EFECTIVO' AND reference_code IS NULL) OR "
    "(method_code IN ('YAPE','PLIN','TARJETA') AND reference_code IS NOT NULL "
    "AND reference_code ~ '^[A-Za-z0-9-]{4,12}$')))"
)

OLD_PAYMENT_METHOD_CHECK = (
    "(kind = 'ADVANCE' AND reference_code IS NULL) OR "
    "(kind = 'COLLECTION' AND method_code IS NOT NULL AND ("
    "(method_code = 'EFECTIVO' AND reference_code IS NULL) OR "
    "(method_code IN ('YAPE','PLIN') AND reference_code IS NOT NULL "
    "AND reference_code ~ '^9[0-9]{8}$') OR "
    "(method_code = 'TARJETA' AND reference_code IS NOT NULL "
    "AND reference_code ~ '^[0-9]{9}$')))"
)


def upgrade() -> None:
    op.execute(
        "ALTER TABLE public.payments DROP CONSTRAINT IF EXISTS ck_payments_method_reference"
    )
    op.alter_column(
        "payments",
        "reference_code",
        existing_type=sa.String(length=9),
        type_=sa.String(length=12),
        existing_nullable=True,
        schema="public",
    )
    op.execute(
        "ALTER TABLE public.payments ADD CONSTRAINT "
        "ck_payments_method_reference CHECK (" + NEW_PAYMENT_METHOD_CHECK + ") NOT VALID"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE public.payments DROP CONSTRAINT IF EXISTS ck_payments_method_reference"
    )
    op.alter_column(
        "payments",
        "reference_code",
        existing_type=sa.String(length=12),
        type_=sa.String(length=9),
        existing_nullable=True,
        schema="public",
    )
    op.execute(
        "ALTER TABLE public.payments ADD CONSTRAINT "
        "ck_payments_method_reference CHECK (" + OLD_PAYMENT_METHOD_CHECK + ") NOT VALID"
    )
