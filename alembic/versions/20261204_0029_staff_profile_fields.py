"""Add staff profile columns (DNI, age, address, emergency contact, hire date, notes) to users."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261204_0029"
down_revision: str | None = "20261204_0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("document_number", sa.String(length=20), nullable=True),
        schema="public",
    )
    op.add_column(
        "users",
        sa.Column("age", sa.Integer(), nullable=True),
        schema="public",
    )
    op.add_column(
        "users",
        sa.Column("address", sa.String(length=240), nullable=True),
        schema="public",
    )
    op.add_column(
        "users",
        sa.Column("emergency_contact_name", sa.String(length=120), nullable=True),
        schema="public",
    )
    op.add_column(
        "users",
        sa.Column("emergency_contact_phone", sa.String(length=30), nullable=True),
        schema="public",
    )
    op.add_column(
        "users",
        sa.Column("position_title", sa.String(length=80), nullable=True),
        schema="public",
    )
    op.add_column(
        "users",
        sa.Column("hire_date", sa.String(length=20), nullable=True),
        schema="public",
    )
    op.add_column(
        "users",
        sa.Column("staff_notes", sa.String(length=400), nullable=True),
        schema="public",
    )
    op.create_index(
        "ix_users_document_number",
        "users",
        ["document_number"],
        unique=False,
        schema="public",
    )


def downgrade() -> None:
    op.drop_index("ix_users_document_number", table_name="users", schema="public")
    op.drop_column("users", "staff_notes", schema="public")
    op.drop_column("users", "hire_date", schema="public")
    op.drop_column("users", "position_title", schema="public")
    op.drop_column("users", "emergency_contact_phone", schema="public")
    op.drop_column("users", "emergency_contact_name", schema="public")
    op.drop_column("users", "address", schema="public")
    op.drop_column("users", "age", schema="public")
    op.drop_column("users", "document_number", schema="public")
