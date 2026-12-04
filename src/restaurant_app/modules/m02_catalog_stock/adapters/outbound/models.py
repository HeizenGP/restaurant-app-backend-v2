"""SQLAlchemy mappings owned by M02 catalog and stock."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from restaurant_app.core.database import Base


class CategoryModel(Base):
    """Product category."""

    __tablename__ = "categories"
    __table_args__ = (
        CheckConstraint("btrim(name) <> ''", name="ck_categories_name_not_blank"),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))


class ProductModel(Base):
    """Sellable finished product and its current stock."""

    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("btrim(name) <> ''", name="ck_products_name_not_blank"),
        CheckConstraint("price >= 0", name="ck_products_price_nonnegative"),
        CheckConstraint("stock_qty >= 0", name="ck_products_stock_nonnegative"),
        Index("ix_products_category_available", "category_id", "is_available"),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    category_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("public.categories.id", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    minimum_stock: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("10"))
    stock_qty: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    requires_kitchen: Mapped[bool] = mapped_column(Boolean, server_default=text("TRUE"))
    is_available: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    image_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)


class StockCountSessionModel(Base):
    """A closed count preserves the staff name and verified results as snapshots."""

    __tablename__ = "stock_count_sessions"
    __table_args__ = (
        Index("ix_stock_count_sessions_finished", text("finished_at DESC"), "id"),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("public.users.id", ondelete="RESTRICT"))
    actor_name: Mapped[str | None] = mapped_column(String(160))
    finished_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    entries: Mapped[list[dict[str, object]] | None] = mapped_column(JSONB)


class StockMovementModel(Base):
    """Immutable audit movement for finished-product stock."""

    __tablename__ = "stock_movements"
    __table_args__ = (
        CheckConstraint("kind IN ('MANUAL', 'ORDER')", name="ck_stock_movements_kind"),
        CheckConstraint(
            "(kind = 'MANUAL' AND order_item_id IS NULL AND quantity_delta <> 0) "
            "OR (kind = 'ORDER' AND order_item_id IS NOT NULL AND quantity_delta < 0)",
            name="ck_stock_movements_shape",
        ),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    product_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("public.products.id", ondelete="RESTRICT"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(String(12), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(300))
    quantity_delta: Mapped[int] = mapped_column(Integer, nullable=False)
    quantity_after: Mapped[int | None] = mapped_column(Integer, nullable=True)
    count_session_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("public.stock_count_sessions.id", ondelete="RESTRICT")
    )
    order_item_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("public.order_items.id", ondelete="RESTRICT"),
        nullable=True,
    )
    actor_user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("public.users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )


Index(
    "ux_stock_movements_order_item",
    StockMovementModel.order_item_id,
    unique=True,
    postgresql_where=text("kind = 'ORDER'"),
)
Index(
    "ix_stock_movements_product_recorded",
    StockMovementModel.product_id,
    StockMovementModel.recorded_at.desc(),
)

Index(
    "ux_stock_movements_count_session_product",
    StockMovementModel.count_session_id,
    StockMovementModel.product_id,
    unique=True,
    postgresql_where=StockMovementModel.count_session_id.is_not(None),
)
