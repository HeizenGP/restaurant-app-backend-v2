"""SQLAlchemy mappings owned by M06 payments."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Index, Numeric, String, text
from sqlalchemy.dialects.postgresql import TIMESTAMP
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from restaurant_app.core.database import Base


class PaymentModel(Base):
    """Immutable simulated advance or collection record."""

    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint("kind IN ('ADVANCE','COLLECTION')", name="ck_payments_kind"),
        CheckConstraint("amount > 0", name="ck_payments_amount_positive"),
        CheckConstraint(
            "num_nonnulls(order_id, table_account_id) = 1",
            name="ck_payments_single_target",
        ),
        CheckConstraint(
            "(kind = 'ADVANCE' AND reference_code IS NULL) OR "
            "(kind = 'COLLECTION' AND method_code IS NOT NULL AND ("
            "(method_code = 'EFECTIVO' AND reference_code IS NULL) OR "
            "(method_code IN ('YAPE','PLIN','TARJETA') AND reference_code IS NOT NULL "
            "AND reference_code ~ '^[A-Za-z0-9-]{4,12}$')))",
            name="ck_payments_method_reference",
        ),
        CheckConstraint(
            "refund_decision IS NULL OR refund_decision IN ('APPROVED','DENIED')",
            name="ck_payments_refund_decision",
        ),
        CheckConstraint(
            "(refund_decision IS NULL AND refund_decided_by_user_id IS NULL "
            "AND refund_decided_at IS NULL) "
            "OR (kind = 'ADVANCE' AND refund_decision IS NOT NULL "
            "AND refund_decided_by_user_id IS NOT NULL "
            "AND refund_decided_at IS NOT NULL)",
            name="ck_payments_refund_fields",
        ),
        Index("ix_payments_order_recorded", "order_id", "recorded_at"),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    order_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("public.orders.id", ondelete="RESTRICT"),
        nullable=True,
    )
    table_account_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("public.table_accounts.id", ondelete="RESTRICT"),
        nullable=True,
    )
    allocation_request_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("public.idempotency_requests.id", ondelete="RESTRICT")
    )
    cash_shift_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("public.cash_shifts.id", ondelete="RESTRICT")
    )
    kind: Mapped[str] = mapped_column(String(12), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    method_code: Mapped[str | None] = mapped_column(String(24), nullable=True)
    reference_code: Mapped[str | None] = mapped_column(String(12), nullable=True)
    recorded_by_user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("public.users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    operation_request_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("public.idempotency_requests.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    )
    refund_decision: Mapped[str | None] = mapped_column(String(12), nullable=True)
    refund_decided_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("public.users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    refund_decided_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )


Index(
    "ux_payments_one_advance_per_order",
    PaymentModel.order_id,
    unique=True,
    postgresql_where=text("kind = 'ADVANCE'"),
)
Index(
    "ix_payments_table_account_recorded",
    PaymentModel.table_account_id,
    PaymentModel.recorded_at,
    postgresql_where=text("table_account_id IS NOT NULL"),
)


class CashShiftModel(Base):
    """One register shift with attributable opening and cash count."""

    __tablename__ = "cash_shifts"
    __table_args__ = {"schema": "public"}  # noqa: RUF012

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    opened_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    opened_by_id: Mapped[UUID] = mapped_column(ForeignKey("public.users.id", ondelete="RESTRICT"))
    initial_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    opening_notes: Mapped[str | None] = mapped_column(String(500))
    closed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    closed_by_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("public.users.id", ondelete="RESTRICT")
    )
    counted_cash: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    counted_yape: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    counted_plin: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    counted_card: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    closing_notes: Mapped[str | None] = mapped_column(String(500))


class CashShiftMovementModel(Base):
    """Manual petty-cash inflow (IN) or outflow (OUT) recorded inside an open shift."""

    __tablename__ = "cash_shift_movements"
    __table_args__ = {"schema": "public"}  # noqa: RUF012

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    cash_shift_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("public.cash_shifts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    reason: Mapped[str] = mapped_column(String(240), nullable=False)
    recorded_by_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("public.users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=text("clock_timestamp()")
    )


class TablePaymentAllocation(Base):
    __tablename__ = "table_payment_allocations"
    __table_args__ = {"schema": "public"}  # noqa: RUF012

    request_id: Mapped[UUID] = mapped_column(
        ForeignKey("public.idempotency_requests.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    item_id: Mapped[UUID] = mapped_column(
        ForeignKey("public.order_items.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    quantity: Mapped[int]


class PaymentVoidModel(Base):
    """Append-only reversal of a recorded collection."""

    __tablename__ = "payment_voids"
    __table_args__ = {"schema": "public"}  # noqa: RUF012

    payment_id: Mapped[UUID] = mapped_column(
        ForeignKey("public.payments.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("public.users.id", ondelete="RESTRICT"))
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=text("clock_timestamp()")
    )
    reason: Mapped[str] = mapped_column(String(300))
