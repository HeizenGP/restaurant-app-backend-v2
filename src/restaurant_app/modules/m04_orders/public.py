"""Read-only M04 contracts for consumers of order snapshots.

Consumers depend on this snapshot, never on M04 persistence or domain internals.
The caller supplies its shared transaction and decides whether to lock the order.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from restaurant_app.modules.m01_access.public import Principal, read_user_display_names
from restaurant_app.modules.m04_orders.adapters.outbound.models import OrderItemModel, OrderModel
from restaurant_app.modules.m04_orders.adapters.outbound.repositories import (
    SqlAlchemyOrderRepository,
)
from restaurant_app.modules.m04_orders.application.use_cases.get_order import GetOrder
from restaurant_app.modules.m04_orders.domain.errors import OrderNotFoundError


async def get_active_customer_table(session: AsyncSession, actor: Principal) -> UUID | None:
    return await SqlAlchemyOrderRepository(session).get_active_table_id_for_customer(
        customer_user_id=actor.user_id,
        guest_session_id=actor.session_id if actor.user_id is None else None,
    )


@dataclass(frozen=True, slots=True)
class OrderForAdvance:
    id: UUID
    modality: str
    status: str
    total_amount: Decimal
    customer_user_id: UUID | None
    guest_session_id: UUID | None


class AdvanceOrderReader(Protocol):
    async def get_order(self, order_id: UUID, *, lock: bool = False) -> OrderForAdvance | None: ...


class SqlAlchemyAdvanceOrderReader:
    def __init__(self, session: AsyncSession) -> None:
        self._orders = SqlAlchemyOrderRepository(session)

    async def get_order(self, order_id: UUID, *, lock: bool = False) -> OrderForAdvance | None:
        order = await self._orders.get_order(order_id, lock=lock)
        if order is None:
            return None
        return OrderForAdvance(
            id=order.id,
            modality=order.modality.value,
            status=order.status,
            total_amount=order.total_amount,
            customer_user_id=order.customer_user_id,
            guest_session_id=order.guest_session_id,
        )


@dataclass(frozen=True, slots=True)
class KitchenOrderLine:
    product_id: UUID
    product_name_snapshot: str
    quantity: int
    notes: str | None = None
    item_id: UUID | None = None
    requires_kitchen: bool = True


@dataclass(frozen=True, slots=True)
class OrderForKitchen:
    id: UUID
    modality: str
    lines: tuple[KitchenOrderLine, ...]
    table_id: UUID | None = None
    table_code: str | None = None
    registered_by_name: str | None = None


class KitchenOrderReader(Protocol):
    async def get_confirmed_orders(
        self, order_ids: Sequence[UUID]
    ) -> dict[UUID, OrderForKitchen]: ...


class SqlAlchemyKitchenOrderReader:
    """M04-owned batch snapshot; M05 never accesses M04 persistence directly."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_confirmed_orders(self, order_ids: Sequence[UUID]) -> dict[UUID, OrderForKitchen]:
        if not order_ids:
            return {}
        from restaurant_app.modules.m03_tables.adapters.outbound.models import RestaurantTableModel

        orders = (
            await self._session.scalars(
                select(OrderModel).where(
                    OrderModel.id.in_(order_ids), OrderModel.status == "CONFIRMED"
                )
            )
        ).all()
        if not orders:
            return {}
        actor_ids = {
            order.id: order.created_by_user_id or order.customer_user_id for order in orders
        }
        actor_names = await read_user_display_names(
            self._session, {user_id for user_id in actor_ids.values() if user_id is not None}
        )
        table_ids = [order.table_id for order in orders if order.table_id is not None]
        table_codes: dict[UUID, str] = {}
        if table_ids:
            rows = (
                await self._session.execute(
                    select(RestaurantTableModel.id, RestaurantTableModel.code).where(
                        RestaurantTableModel.id.in_(table_ids)
                    )
                )
            ).all()
            table_codes = {row[0]: row[1] for row in rows}
        lines = (
            await self._session.scalars(
                select(OrderItemModel)
                .where(OrderItemModel.order_id.in_([order.id for order in orders]))
                .order_by(OrderItemModel.order_id, OrderItemModel.id)
            )
        ).all()
        by_order: dict[UUID, list[KitchenOrderLine]] = {order.id: [] for order in orders}
        for line in lines:
            by_order[line.order_id].append(
                KitchenOrderLine(
                    line.product_id,
                    line.product_name_snapshot,
                    line.quantity,
                    notes=line.notes,
                    item_id=line.id,
                    requires_kitchen=line.requires_kitchen,
                )
            )
        return {
            order.id: OrderForKitchen(
                order.id,
                order.modality,
                tuple(by_order[order.id]),
                table_id=order.table_id,
                table_code=table_codes.get(order.table_id) if order.table_id else None,
                registered_by_name=actor_names.get(actor_id)
                if (actor_id := actor_ids[order.id])
                else None,
            )
            for order in orders
        }


# ---------------------------------------------------------------------------
# Collection contract (08.08 — cashier reads the confirmed/closed order)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OrderForCollection:
    id: UUID
    modality: str
    status: str
    total_amount: Decimal
    customer_user_id: UUID | None
    guest_session_id: UUID | None


class CollectionOrderReader(Protocol):
    async def get_order_for_collection(
        self, order_id: UUID, *, lock: bool = False
    ) -> OrderForCollection | None: ...


class SqlAlchemyCollectionOrderReader:
    """Read-only order snapshot for cashier; uses caller's session."""

    def __init__(self, session: AsyncSession) -> None:
        self._orders = SqlAlchemyOrderRepository(session)

    async def get_order_for_collection(
        self, order_id: UUID, *, lock: bool = False
    ) -> OrderForCollection | None:
        order = await self._orders.get_order(order_id, lock=lock)
        if order is None:
            return None
        return OrderForCollection(
            id=order.id,
            modality=order.modality.value,
            status=order.status,
            total_amount=order.total_amount,
            customer_user_id=order.customer_user_id,
            guest_session_id=order.guest_session_id,
        )


@dataclass(frozen=True, slots=True)
class OrderForFulfillment:
    id: UUID
    modality: str
    status: str
    total_amount: Decimal
    created_at: datetime
    closed_by_user_id: UUID | None
    closed_at: datetime | None
    delivery_driver_name: str | None = None
    dispatched_at: datetime | None = None


class FulfillmentOrderReader(Protocol):
    async def get_order(
        self, order_id: UUID, *, lock: bool = False
    ) -> OrderForFulfillment | None: ...

    async def get_visible_order(
        self, actor: Principal, order_id: UUID
    ) -> OrderForFulfillment | None: ...

    async def close_order(self, order_id: UUID, *, actor_id: UUID) -> OrderForFulfillment: ...


class SqlAlchemyFulfillmentOrderReader:
    """M04-owned order snapshot and existing M04 visibility policy for M07."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._orders = SqlAlchemyOrderRepository(session)

    @staticmethod
    def _snapshot(order: OrderModel) -> OrderForFulfillment:
        return OrderForFulfillment(
            id=order.id,
            modality=order.modality,
            status=order.status,
            total_amount=order.total_amount,
            created_at=order.created_at,
            closed_by_user_id=order.closed_by_user_id,
            closed_at=order.closed_at,
            delivery_driver_name=order.delivery_driver_name,
            dispatched_at=order.dispatched_at,
        )

    async def get_order(self, order_id: UUID, *, lock: bool = False) -> OrderForFulfillment | None:
        statement = select(OrderModel).where(OrderModel.id == order_id)
        if lock:
            statement = statement.with_for_update()
        order = (await self._session.scalars(statement)).one_or_none()
        return None if order is None else self._snapshot(order)

    async def get_visible_order(
        self, actor: Principal, order_id: UUID
    ) -> OrderForFulfillment | None:
        try:
            await GetOrder(self._orders)(actor=actor, order_id=order_id)
        except OrderNotFoundError:
            return None
        return await self.get_order(order_id)

    async def close_order(self, order_id: UUID, *, actor_id: UUID) -> OrderForFulfillment:
        from restaurant_app.modules.m03_tables.adapters.outbound.models import (
            RestaurantTableModel,
            TableAccountModel,
        )

        order = await self._session.get(OrderModel, order_id)
        assert order is not None
        now = func.clock_timestamp()
        order.status = "CLOSED"
        order.closed_by_user_id = actor_id
        order.closed_at = now
        order.version += 1
        await self._session.flush()

        if order.modality == "LOCAL" and order.table_id is not None:
            remaining_active = await self._session.scalar(
                select(func.count())
                .select_from(OrderModel)
                .where(
                    OrderModel.table_id == order.table_id,
                    OrderModel.id != order_id,
                    OrderModel.status.in_(["REQUESTED", "APPROVED", "CONFIRMED"]),
                )
            )
            if not remaining_active:
                if order.table_account_id is not None:
                    account = await self._session.get(TableAccountModel, order.table_account_id)
                    if account is not None and account.status == "OPEN":
                        account.status = "PAID"
                        account.closed_at = now
                        account.closed_by_user_id = actor_id
                table = await self._session.get(RestaurantTableModel, order.table_id)
                if table is not None and table.is_occupied:
                    table.is_occupied = False
                    table.occupancy_started_at = None
                    table.updated_at = now
                    table.updated_by_user_id = actor_id
                await self._session.flush()

        await self._session.refresh(order)
        return self._snapshot(order)
