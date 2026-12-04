"""Cancel an approved or confirmed order, restoring stock and releasing idle tables."""

from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from restaurant_app.modules.m01_access.public import AuthorizeRoles, Principal, RoleCode
from restaurant_app.modules.m02_catalog_stock.adapters.outbound.models import (
    ProductModel,
    StockMovementModel,
)
from restaurant_app.modules.m03_tables.adapters.outbound.models import (
    RestaurantTableModel,
    TableAccountModel,
)
from restaurant_app.modules.m04_orders.adapters.outbound.models import OrderItemModel, OrderModel
from restaurant_app.modules.m04_orders.adapters.outbound.repositories import (
    SqlAlchemyOrderRepository,
)
from restaurant_app.modules.m04_orders.domain.entities import Modality, Order, OrderStatus
from restaurant_app.modules.m04_orders.domain.errors import OrderConflictError, OrderNotFoundError
from restaurant_app.modules.m06_payments.adapters.outbound.models import PaymentModel
from restaurant_app.modules.m06_payments.adapters.outbound.valid_payments import active_payment
from restaurant_app.modules.m07_fulfillment.public import SqlAlchemyHandoverReader


class CancelOrder:
    """Cancel an approved or confirmed order that has no active payments."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._orders = SqlAlchemyOrderRepository(session)

    async def __call__(self, *, actor: Principal, order_id: UUID) -> Order:
        AuthorizeRoles(RoleCode.WAITER, RoleCode.ADMIN)(actor)
        assert actor.user_id is not None

        candidate = await self._session.scalar(select(OrderModel).where(OrderModel.id == order_id))
        if candidate is None:
            raise OrderNotFoundError

        if candidate.modality == Modality.LOCAL.value:
            AuthorizeRoles(RoleCode.WAITER, RoleCode.ADMIN)(actor)
        else:
            AuthorizeRoles(RoleCode.ADMIN)(actor)

        # Lock table before order to preserve the global table -> order lock ordering.
        table: RestaurantTableModel | None = None
        if candidate.modality == Modality.LOCAL.value and candidate.table_id is not None:
            table = await self._session.scalar(
                select(RestaurantTableModel)
                .where(RestaurantTableModel.id == candidate.table_id)
                .with_for_update()
            )

        model = await self._session.scalar(
            select(OrderModel)
            .where(OrderModel.id == order_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if model is None:
            raise OrderNotFoundError
        if model.status == OrderStatus.CANCELLED.value:
            return await self._orders._order(model)
        if model.status not in {OrderStatus.CONFIRMED.value, OrderStatus.APPROVED.value}:
            raise OrderConflictError(
                "Solo se pueden cancelar pedidos aprobados o enviados a cocina"
            )

        payment_predicate = PaymentModel.order_id == order_id
        if model.table_account_id is not None:
            payment_predicate = or_(
                payment_predicate, PaymentModel.table_account_id == model.table_account_id
            )
        has_active_payment = await self._session.scalar(
            select(PaymentModel.id).where(payment_predicate, active_payment()).limit(1)
        )
        if has_active_payment is not None:
            raise OrderConflictError(
                "No se puede cancelar un pedido que ya tiene cobros registrados"
            )

        if model.modality == Modality.LOCAL.value and await SqlAlchemyHandoverReader(
            self._session
        ).has_handover(order_id, kind="SERVED"):
            raise OrderConflictError("No se puede cancelar un pedido que ya fue servido.")

        from restaurant_app.modules.m05_kitchen.adapters.outbound.item_service import (
            SqlAlchemyItemService,
        )

        if await SqlAlchemyItemService(self._session).has_any_delivery(order_id):
            raise OrderConflictError("No se puede cancelar un pedido con productos ya entregados.")

        was_confirmed = model.status == OrderStatus.CONFIRMED.value
        if was_confirmed:
            lines = list(
                (
                    await self._session.scalars(
                        select(OrderItemModel)
                        .where(OrderItemModel.order_id == order_id)
                        .order_by(OrderItemModel.product_id)
                    )
                ).all()
            )
            short_id = str(order_id)[:8].upper()
            for line in lines:
                product = await self._session.scalar(
                    select(ProductModel)
                    .where(ProductModel.id == line.product_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if product is not None:
                    product.stock_qty += line.quantity
                    self._session.add(
                        StockMovementModel(
                            product_id=line.product_id,
                            kind="MANUAL",
                            quantity_delta=line.quantity,
                            quantity_after=product.stock_qty,
                            order_item_id=None,
                            reason=f"Cancelación de pedido #{short_id}",
                            actor_user_id=actor.user_id,
                        )
                    )

        model.status = OrderStatus.CANCELLED.value
        model.version += 1
        await self._session.flush()

        if table is not None:
            remaining_active = await self._session.scalar(
                select(func.count())
                .select_from(OrderModel)
                .where(
                    OrderModel.table_id == table.id,
                    OrderModel.id != order_id,
                    OrderModel.status.in_(["REQUESTED", "APPROVED", "CONFIRMED"]),
                )
            )
            if not remaining_active:
                now = func.clock_timestamp()
                if model.table_account_id is not None:
                    account = await self._session.get(TableAccountModel, model.table_account_id)
                    if account is not None and account.status == "OPEN":
                        account.status = "PAID"
                        account.closed_at = now
                        account.closed_by_user_id = actor.user_id
                table.is_occupied = False
                table.occupancy_started_at = None
                table.updated_at = now
                table.updated_by_user_id = actor.user_id
                await self._session.flush()

        await self._session.refresh(model)
        return await self._orders._order(model)
