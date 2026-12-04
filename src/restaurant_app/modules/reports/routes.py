"""Reports and KPIs endpoint for KAIRO Admin Dashboard."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, case, func, or_, select

from restaurant_app.core.dependencies import DatabaseSession
from restaurant_app.modules.m01_access.adapters.inbound.http.dependencies import (
    CurrentPrincipal,
)
from restaurant_app.modules.m01_access.application.use_cases.authorize_roles import AuthorizeRoles
from restaurant_app.modules.m01_access.domain.entities import Principal, RoleCode
from restaurant_app.modules.m02_catalog_stock.adapters.outbound.models import ProductModel
from restaurant_app.modules.m03_tables.adapters.outbound.models import RestaurantTableModel
from restaurant_app.modules.m04_orders.adapters.outbound.models import OrderItemModel, OrderModel
from restaurant_app.modules.m05_kitchen.adapters.outbound.models import KitchenTicketModel
from restaurant_app.modules.m06_payments.adapters.outbound.models import (
    CashShiftModel,
    CashShiftMovementModel,
    PaymentModel,
)
from restaurant_app.modules.m06_payments.adapters.outbound.valid_payments import active_payment

router = APIRouter(prefix="/reports", tags=["Reports & Analytics"])

DashboardPeriod = Literal["today", "7d", "30d"]


async def require_dashboard_viewer(principal: CurrentPrincipal) -> Principal:
    """Allow all staff roles (Admin, Cashier, Waiter, Kitchen) to view dashboard metrics."""
    AuthorizeRoles(RoleCode.ADMIN, RoleCode.CASHIER, RoleCode.WAITER, RoleCode.KITCHEN)(principal)
    return principal


DashboardPrincipal = Annotated[Principal, Depends(require_dashboard_viewer)]


class TopProductStat(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    total_quantity: int


class DashboardOrderSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    modality: str
    channel: str
    status: str
    total_amount: float
    created_at: str
    contact_name: str | None = None
    table_id: str | None = None
    table_code: str | None = None


class DashboardStatsResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    period: DashboardPeriod = "today"
    today_sales: float
    previous_period_sales: float = 0.0
    sales_delta_pct: float | None = None
    average_ticket: float = 0.0
    today_orders_count: int
    active_orders_count: int
    kitchen_pending_count: int = 0
    occupied_tables_count: int
    total_tables_count: int
    total_products_count: int
    low_stock_count: int
    out_of_stock_count: int = 0
    cash_shift_open: bool = False
    cash_shift_opened_at: str | None = None
    petty_cash_balance: float = 0.0
    petty_cash_in: float = 0.0
    petty_cash_out: float = 0.0
    sales_by_method: dict[str, float] = {}
    orders_by_modality: dict[str, int]
    orders_by_status: dict[str, int]
    top_products: list[TopProductStat]
    recent_orders: list[DashboardOrderSummary]


def _resolve_period_bounds(
    period: DashboardPeriod,
    now_local: datetime | None = None,
) -> tuple[datetime, datetime, datetime]:
    """Return (period_start_utc, previous_start_utc, previous_end_utc)."""
    local_now = now_local or datetime.now(ZoneInfo("America/Lima"))
    today_local = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    days = {"today": 1, "7d": 7, "30d": 30}[period]
    period_start_local = today_local - timedelta(days=days - 1)
    previous_start_local = period_start_local - timedelta(days=days)
    return (
        period_start_local.astimezone(UTC),
        previous_start_local.astimezone(UTC),
        period_start_local.astimezone(UTC),
    )


def _settled_payment_filter():
    """Include direct collections and advances settled into a cash shift."""
    return or_(
        PaymentModel.kind == "COLLECTION",
        and_(PaymentModel.kind == "ADVANCE", PaymentModel.cash_shift_id.is_not(None)),
    )


@router.get("/dashboard", response_model=DashboardStatsResponse)
async def get_dashboard_stats(
    actor: DashboardPrincipal,
    session: DatabaseSession,
    period: Annotated[DashboardPeriod, Query()] = "today",
) -> DashboardStatsResponse:
    period_start, prev_start, prev_end = _resolve_period_bounds(period)

    # 1. Total sales in selected period (collections + settled advances)
    sales_query = select(func.coalesce(func.sum(PaymentModel.amount), Decimal("0"))).where(
        _settled_payment_filter(),
        active_payment(),
        PaymentModel.recorded_at >= period_start,
    )
    period_sales_val = await session.scalar(sales_query) or Decimal("0")

    # 1b. Previous period sales for trend delta
    prev_sales_query = select(func.coalesce(func.sum(PaymentModel.amount), Decimal("0"))).where(
        _settled_payment_filter(),
        active_payment(),
        PaymentModel.recorded_at >= prev_start,
        PaymentModel.recorded_at < prev_end,
    )
    prev_sales_val = await session.scalar(prev_sales_query) or Decimal("0")
    sales_delta_pct: float | None = None
    if prev_sales_val > 0:
        sales_delta_pct = round(
            float((period_sales_val - prev_sales_val) / prev_sales_val * Decimal("100")),
            1,
        )

    # 1c. Sales by payment method in selected period
    method_rows = (
        await session.execute(
            select(
                PaymentModel.method_code,
                func.coalesce(func.sum(PaymentModel.amount), Decimal("0")),
            )
            .where(
                _settled_payment_filter(),
                active_payment(),
                PaymentModel.recorded_at >= period_start,
            )
            .group_by(PaymentModel.method_code)
        )
    ).all()
    sales_by_method = {
        str(row[0] or "OTHER"): float(row[1] or Decimal("0")) for row in method_rows
    }

    # 2. Total orders created in selected period + average ticket
    period_orders_query = select(func.count(OrderModel.id)).where(
        OrderModel.created_at >= period_start
    )
    period_orders_count = int(await session.scalar(period_orders_query) or 0)
    average_ticket = (
        round(float(period_sales_val) / period_orders_count, 2)
        if period_orders_count > 0
        else 0.0
    )

    # 3. Active orders count (real-time) & kitchen pending tickets (real-time)
    active_orders_query = select(func.count(OrderModel.id)).where(
        OrderModel.status.in_(["REQUESTED", "APPROVED", "CONFIRMED"])
    )
    active_orders_count = int(await session.scalar(active_orders_query) or 0)

    kitchen_pending_query = select(func.count(KitchenTicketModel.id)).where(
        KitchenTicketModel.status.in_(["RECEIVED", "PREPARING"])
    )
    kitchen_pending_count = int(await session.scalar(kitchen_pending_query) or 0)

    # 4. Tables count & occupancy (real-time)
    total_tables_count = int(await session.scalar(select(func.count(RestaurantTableModel.id))) or 0)
    occupied_tables_count = int(
        await session.scalar(
            select(func.count(RestaurantTableModel.id)).where(
                RestaurantTableModel.is_occupied.is_(True)
            )
        )
        or 0
    )

    # 5. Products count, low stock & out of stock (real-time)
    total_products_count = int(await session.scalar(select(func.count(ProductModel.id))) or 0)
    low_stock_count = int(
        await session.scalar(
            select(func.count(ProductModel.id)).where(
                ProductModel.stock_qty <= ProductModel.minimum_stock
            )
        )
        or 0
    )
    out_of_stock_count = int(
        await session.scalar(
            select(func.count(ProductModel.id)).where(ProductModel.stock_qty <= 0)
        )
        or 0
    )

    # 5b. Active cash shift status (real-time)
    open_shift_opened_at = await session.scalar(
        select(CashShiftModel.opened_at)
        .where(CashShiftModel.closed_at.is_(None))
        .order_by(CashShiftModel.opened_at.desc())
        .limit(1)
    )

    # 5c. Petty cash (caja chica aparte): current accumulated balance + period IN/OUT
    petty_total_row = (
        await session.execute(
            select(
                func.coalesce(
                    func.sum(
                        case(
                            (CashShiftMovementModel.kind == "IN", CashShiftMovementModel.amount),
                            else_=Decimal(0),
                        )
                    ),
                    Decimal(0),
                ),
                func.coalesce(
                    func.sum(
                        case(
                            (CashShiftMovementModel.kind == "OUT", CashShiftMovementModel.amount),
                            else_=Decimal(0),
                        )
                    ),
                    Decimal(0),
                ),
            )
        )
    ).one()
    petty_cash_balance = float(
        Decimal(petty_total_row[0] or 0) - Decimal(petty_total_row[1] or 0)
    )

    petty_period_row = (
        await session.execute(
            select(
                func.coalesce(
                    func.sum(
                        case(
                            (CashShiftMovementModel.kind == "IN", CashShiftMovementModel.amount),
                            else_=Decimal(0),
                        )
                    ),
                    Decimal(0),
                ),
                func.coalesce(
                    func.sum(
                        case(
                            (CashShiftMovementModel.kind == "OUT", CashShiftMovementModel.amount),
                            else_=Decimal(0),
                        )
                    ),
                    Decimal(0),
                ),
            ).where(CashShiftMovementModel.recorded_at >= period_start)
        )
    ).one()
    petty_cash_in = float(petty_period_row[0] or 0)
    petty_cash_out = float(petty_period_row[1] or 0)

    # 6. Orders by modality (selected period)
    modality_rows = (
        await session.execute(
            select(OrderModel.modality, func.count(OrderModel.id))
            .where(OrderModel.created_at >= period_start)
            .group_by(OrderModel.modality)
        )
    ).all()
    orders_by_modality = {str(row[0]): int(row[1]) for row in modality_rows}

    # 7. Orders by status (selected period)
    status_rows = (
        await session.execute(
            select(OrderModel.status, func.count(OrderModel.id))
            .where(OrderModel.created_at >= period_start)
            .group_by(OrderModel.status)
        )
    ).all()
    orders_by_status = {str(row[0]): int(row[1]) for row in status_rows}

    # 8. Top 5 selling products (selected period, confirmed/closed non-cancelled orders)
    top_rows = (
        await session.execute(
            select(OrderItemModel.product_name_snapshot, func.sum(OrderItemModel.quantity))
            .join(OrderModel, OrderModel.id == OrderItemModel.order_id)
            .where(
                OrderModel.created_at >= period_start,
                OrderModel.status.in_(["CONFIRMED", "CLOSED"]),
            )
            .group_by(OrderItemModel.product_name_snapshot)
            .order_by(func.sum(OrderItemModel.quantity).desc())
            .limit(5)
        )
    ).all()
    top_products = [
        TopProductStat(name=str(row[0]), total_quantity=int(row[1])) for row in top_rows
    ]

    # 9. Recent 10 orders with real table code
    recent_rows = (
        await session.execute(
            select(OrderModel, RestaurantTableModel.code)
            .outerjoin(RestaurantTableModel, RestaurantTableModel.id == OrderModel.table_id)
            .order_by(OrderModel.created_at.desc())
            .limit(10)
        )
    ).all()
    recent_orders = [
        DashboardOrderSummary(
            id=str(order.id),
            modality=order.modality,
            channel=order.channel,
            status=order.status,
            total_amount=float(order.total_amount),
            created_at=order.created_at.isoformat(),
            contact_name=order.contact_name,
            table_id=str(order.table_id) if order.table_id else None,
            table_code=str(table_code) if table_code else None,
        )
        for order, table_code in recent_rows
    ]

    return DashboardStatsResponse(
        period=period,
        today_sales=float(period_sales_val),
        previous_period_sales=float(prev_sales_val),
        sales_delta_pct=sales_delta_pct,
        average_ticket=average_ticket,
        today_orders_count=period_orders_count,
        active_orders_count=active_orders_count,
        kitchen_pending_count=kitchen_pending_count,
        occupied_tables_count=occupied_tables_count,
        total_tables_count=total_tables_count,
        total_products_count=total_products_count,
        low_stock_count=low_stock_count,
        out_of_stock_count=out_of_stock_count,
        cash_shift_open=open_shift_opened_at is not None,
        cash_shift_opened_at=(
            open_shift_opened_at.isoformat() if open_shift_opened_at is not None else None
        ),
        petty_cash_balance=petty_cash_balance,
        petty_cash_in=petty_cash_in,
        petty_cash_out=petty_cash_out,
        sales_by_method=sales_by_method,
        orders_by_modality=orders_by_modality,
        orders_by_status=orders_by_status,
        top_products=top_products,
        recent_orders=recent_orders,
    )
