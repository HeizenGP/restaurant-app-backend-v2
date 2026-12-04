"""Read all table figures from one consistent database statement."""

from decimal import Decimal
from itertools import groupby

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from restaurant_app.modules.m03_tables.adapters.outbound.models import (
    RestaurantTableModel,
    TableAccountModel,
)
from restaurant_app.modules.m04_orders.adapters.outbound.models import OrderItemModel, OrderModel
from restaurant_app.modules.m05_kitchen.adapters.outbound.item_service import tracks_item_service
from restaurant_app.modules.m05_kitchen.adapters.outbound.models import KitchenTicketModel
from restaurant_app.modules.m06_payments.adapters.outbound.models import (
    PaymentModel,
    TablePaymentAllocation,
)
from restaurant_app.modules.m06_payments.adapters.outbound.valid_payments import active_payment
from restaurant_app.modules.m06_payments.domain.table_overview import (
    ZERO,
    StaffTableOverview,
    TableKitchenOrder,
    TableKitchenProduct,
    TableOverviewFigures,
    TableOverviewOrder,
)
from restaurant_app.modules.m07_fulfillment.adapters.outbound.models import FulfillmentModel


def _kitchen_stage(order_status: str, kitchen_status: str | None) -> str:
    match order_status:
        case "REQUESTED":
            return "REQUESTED"
        case "APPROVED":
            return "APPROVED"
    return kitchen_status or "PENDING"


class SqlAlchemyTableOverviewReader:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_table_overviews(self) -> list[StaffTableOverview]:
        open_accounts = (
            select(TableAccountModel.id, TableAccountModel.table_id)
            .join(RestaurantTableModel, RestaurantTableModel.id == TableAccountModel.table_id)
            .where(TableAccountModel.status == "OPEN", RestaurantTableModel.is_occupied)
            .cte("overview_accounts")
        )
        orders = (
            select(
                OrderModel.id,
                OrderModel.table_account_id,
                OrderModel.status,
                OrderModel.total_amount,
                OrderModel.created_at,
            )
            .where(
                OrderModel.table_account_id.in_(select(open_accounts.c.id)),
                OrderModel.status.notin_(["REJECTED", "CANCELLED"]),
            )
            .cte("overview_orders")
        )
        payment_account = func.coalesce(PaymentModel.table_account_id, orders.c.table_account_id)
        paid_totals = (
            select(payment_account.label("account_id"), func.sum(PaymentModel.amount).label("paid"))
            .select_from(PaymentModel)
            .outerjoin(orders, orders.c.id == PaymentModel.order_id)
            .where(payment_account.in_(select(open_accounts.c.id)), active_payment())
            .group_by(payment_account)
            .cte("overview_paid_totals")
        )
        paid_items = (
            select(
                TablePaymentAllocation.item_id,
                func.sum(TablePaymentAllocation.quantity).label("paid_quantity"),
            )
            .join(
                PaymentModel, PaymentModel.operation_request_id == TablePaymentAllocation.request_id
            )
            .join(OrderItemModel, OrderItemModel.id == TablePaymentAllocation.item_id)
            .join(orders, orders.c.id == OrderItemModel.order_id)
            .where(active_payment())
            .group_by(TablePaymentAllocation.item_id)
            .cte("overview_paid_items")
        )
        served = (
            select(FulfillmentModel.id)
            .where(FulfillmentModel.order_id == orders.c.id, FulfillmentModel.kind == "SERVED")
            .correlate(orders)
            .exists()
        )
        statement = (
            select(
                RestaurantTableModel,
                orders.c.id,
                orders.c.status,
                orders.c.total_amount,
                KitchenTicketModel.status,
                served,
                OrderItemModel,
                func.coalesce(paid_items.c.paid_quantity, 0),
                func.coalesce(paid_totals.c.paid, ZERO),
                tracks_item_service(orders.c.id).correlate(orders),
            )
            .select_from(RestaurantTableModel)
            .outerjoin(open_accounts, open_accounts.c.table_id == RestaurantTableModel.id)
            .outerjoin(orders, orders.c.table_account_id == open_accounts.c.id)
            .outerjoin(KitchenTicketModel, KitchenTicketModel.order_id == orders.c.id)
            .outerjoin(OrderItemModel, OrderItemModel.order_id == orders.c.id)
            .outerjoin(paid_items, paid_items.c.item_id == OrderItemModel.id)
            .outerjoin(paid_totals, paid_totals.c.account_id == open_accounts.c.id)
            .order_by(
                RestaurantTableModel.area_label,
                RestaurantTableModel.code,
                RestaurantTableModel.id,
                orders.c.created_at,
                orders.c.id,
                OrderItemModel.id,
            )
        )
        result = []
        for _, rows in groupby(
            (await self._session.execute(statement)).all(), key=lambda row: row[0].id
        ):
            table = None
            paid_amount = ZERO
            order_views = []
            for order_id, order_rows in groupby(rows, key=lambda row: row[1]):
                lines = list(order_rows)
                table, _, status, total, kitchen, is_served, _, _, paid_amount, tracked = lines[0]
                if order_id is None:
                    continue
                can_charge = status == "CONFIRMED" and (
                    is_served or (kitchen == "READY" and not tracked)
                )
                items = [(row[6], row[7]) for row in lines if row[6] is not None]
                allocated = sum((item.unit_price_snapshot * paid for item, paid in items), ZERO)
                remaining = sum(
                    (
                        item.unit_price_snapshot * max(0, item.quantity - paid)
                        for item, paid in items
                    ),
                    ZERO,
                )
                kitchen_order = None
                kitchen_products = tuple(
                    TableKitchenProduct(item.product_name_snapshot, item.quantity)
                    for item, _ in items
                    if item.requires_kitchen
                )
                if (
                    kitchen_products
                    and kitchen != "READY"
                    and status
                    in (
                        "REQUESTED",
                        "APPROVED",
                        "CONFIRMED",
                    )
                ):
                    kitchen_order = TableKitchenOrder(
                        id=order_id,
                        stage=_kitchen_stage(status, kitchen),
                        products=kitchen_products,
                    )
                order_views.append(
                    TableOverviewOrder(total, can_charge, allocated, remaining, kitchen_order)
                )
            assert table is not None
            result.append(
                StaffTableOverview(
                    id=table.id,
                    code=table.code,
                    area_label=table.area_label,
                    is_occupied=table.is_occupied,
                    occupancy_started_at=table.occupancy_started_at,
                    updated_at=table.updated_at,
                    overview=TableOverviewFigures.calculate(order_views, Decimal(paid_amount)),
                )
            )
        return result
