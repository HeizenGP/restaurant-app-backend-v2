"""Serialize and audit preparation and handover of individual quantities."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from restaurant_app.modules.m01_access.public import (
    AuthorizeRoles,
    Principal,
    RoleCode,
    read_user_display_names,
)
from restaurant_app.modules.m03_tables.public import TableOccupancy
from restaurant_app.modules.m04_orders.adapters.outbound.models import OrderItemModel, OrderModel
from restaurant_app.modules.m05_kitchen.adapters.outbound.models import (
    ItemServiceEventModel,
    KitchenTicketModel,
)
from restaurant_app.modules.m05_kitchen.adapters.outbound.repositories import (
    SqlAlchemyKitchenRepository,
)
from restaurant_app.modules.m05_kitchen.domain.errors import (
    KitchenTicketNotFound,
    KitchenTransitionConflict,
)
from restaurant_app.modules.m07_fulfillment.public import (
    SqlAlchemyHandoverReader,
    record_completed_table_service,
)

Stage = Literal["STARTED", "READY", "DELIVERED"]


@dataclass(frozen=True)
class ItemProgress:
    started: int = 0
    ready: int = 0
    delivered: int = 0

    def at(self, stage: Stage) -> int:
        return {
            "STARTED": self.started,
            "READY": self.ready,
            "DELIVERED": self.delivered,
        }[stage]


async def read_item_progress(
    session: AsyncSession, item_ids: list[UUID]
) -> dict[UUID, ItemProgress]:
    if not item_ids:
        return {}
    rows = await session.execute(
        select(
            ItemServiceEventModel.item_id,
            ItemServiceEventModel.stage,
            func.max(ItemServiceEventModel.quantity),
        )
        .where(ItemServiceEventModel.item_id.in_(item_ids))
        .group_by(ItemServiceEventModel.item_id, ItemServiceEventModel.stage)
    )
    by_item: dict[UUID, dict[str, int]] = {}
    for item_id, stage, quantity in rows:
        by_item.setdefault(item_id, {})[stage.lower()] = quantity
    return {item_id: ItemProgress(**counts) for item_id, counts in by_item.items()}


def effective_progress(
    item: OrderItemModel, progress: ItemProgress, ticket_status: str
) -> ItemProgress:
    # Older clients completed kitchen preparation in one step.
    if item.requires_kitchen and ticket_status == "READY":
        return ItemProgress(item.quantity, item.quantity, progress.delivered)
    return progress


def tracks_item_service(order_id):
    event = (
        select(ItemServiceEventModel.item_id)
        .where(ItemServiceEventModel.item_id == OrderItemModel.id)
        .correlate(OrderItemModel)
        .exists()
    )
    return (
        select(OrderItemModel.id)
        .where(OrderItemModel.order_id == order_id, or_(~OrderItemModel.requires_kitchen, event))
        .exists()
    )


async def tracked_order_ids(session: AsyncSession, order_ids: list[UUID]) -> set[UUID]:
    return set(
        await session.scalars(
            select(OrderModel.id).where(
                OrderModel.id.in_(order_ids), tracks_item_service(OrderModel.id)
            )
        )
    )


@dataclass(frozen=True)
class DirectItem:
    id: UUID
    order_id: UUID
    name: str
    quantity: int
    delivered: int
    registered_by_name: str | None = None


class SqlAlchemyItemService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _items(self, order_id: UUID) -> list[OrderItemModel]:
        return list(
            await self._session.scalars(
                select(OrderItemModel).where(OrderItemModel.order_id == order_id)
            )
        )

    async def has_any_delivery(self, order_id: UUID) -> bool:
        return bool(
            await self._session.scalar(
                select(
                    select(ItemServiceEventModel.item_id)
                    .join(OrderItemModel, OrderItemModel.id == ItemServiceEventModel.item_id)
                    .where(
                        OrderItemModel.order_id == order_id,
                        ItemServiceEventModel.stage == "DELIVERED",
                    )
                    .exists()
                )
            )
        )

    async def needs_delivery(self, order_id: UUID) -> bool:
        items = await self._items(order_id)
        counts = await read_item_progress(self._session, [item.id for item in items])
        tracks_items = bool(counts) or any(not item.requires_kitchen for item in items)
        return tracks_items and any(
            counts.get(item.id, ItemProgress()).delivered < item.quantity for item in items
        )

    async def list_direct(self, actor: Principal, table_id: UUID) -> list[DirectItem]:
        AuthorizeRoles(RoleCode.WAITER, RoleCode.ADMIN)(actor)
        from restaurant_app.modules.m07_fulfillment.adapters.outbound.models import FulfillmentModel

        served = (
            select(FulfillmentModel.id)
            .where(FulfillmentModel.order_id == OrderModel.id, FulfillmentModel.kind == "SERVED")
            .exists()
        )
        rows = (
            await self._session.execute(
                select(
                    OrderItemModel,
                    func.coalesce(OrderModel.created_by_user_id, OrderModel.customer_user_id),
                )
                .join(OrderModel, OrderModel.id == OrderItemModel.order_id)
                .where(
                    OrderModel.table_id == table_id,
                    OrderModel.modality == "LOCAL",
                    OrderModel.status == "CONFIRMED",
                    ~OrderItemModel.requires_kitchen,
                    ~served,
                )
                .order_by(OrderModel.created_at, OrderItemModel.id)
            )
        ).all()
        counts = await read_item_progress(self._session, [item.id for item, _ in rows])
        names = await read_user_display_names(
            self._session, {actor_id for _, actor_id in rows if actor_id is not None}
        )
        return [
            DirectItem(
                item.id,
                item.order_id,
                item.product_name_snapshot,
                item.quantity,
                counts.get(item.id, ItemProgress()).delivered,
                names.get(actor_id) if actor_id is not None else None,
            )
            for item, actor_id in rows
            if counts.get(item.id, ItemProgress()).delivered < item.quantity
        ]

    async def advance(
        self,
        *,
        actor: Principal,
        item_id: UUID,
        stage: Stage,
        quantity: int,
        table_id: UUID | None = None,
        ticket_id: UUID | None = None,
    ) -> tuple[UUID, UUID] | None:
        direct = table_id is not None
        if direct:
            AuthorizeRoles(RoleCode.WAITER, RoleCode.ADMIN)(actor)
        else:
            AuthorizeRoles(RoleCode.KITCHEN, RoleCode.ADMIN)(actor)
        assert actor.user_id is not None

        if stage == "DELIVERED":
            order_table_id = await self._session.scalar(
                select(OrderModel.table_id)
                .join(OrderItemModel, OrderItemModel.order_id == OrderModel.id)
                .where(OrderItemModel.id == item_id)
            )
            if order_table_id is not None:
                # Collection also locks the table before any order in the visit.
                await TableOccupancy(self._session).lock_table(order_table_id)

        order = await self._session.scalar(
            select(OrderModel)
            .join(OrderItemModel, OrderItemModel.order_id == OrderModel.id)
            .where(OrderItemModel.id == item_id)
            .with_for_update(of=OrderModel)
        )
        if order is None or order.status not in {"CONFIRMED", "CLOSED"}:
            raise KitchenTicketNotFound
        if direct and (order.table_id != table_id or order.modality != "LOCAL"):
            raise KitchenTicketNotFound

        ticket = await self._session.scalar(
            select(KitchenTicketModel)
            .where(KitchenTicketModel.order_id == order.id)
            .with_for_update()
        )
        if ticket is None or (not direct and ticket.id != ticket_id):
            raise KitchenTicketNotFound
        items = await self._items(order.id)
        item = next(line for line in items if line.id == item_id)
        if item.requires_kitchen == direct:
            raise KitchenTicketNotFound
        if stage == "DELIVERED" and order.modality != "LOCAL":
            raise KitchenTransitionConflict("La entrega por producto aplica al servicio en mesa.")

        counts = await read_item_progress(self._session, [line.id for line in items])
        progress = effective_progress(item, counts.get(item_id, ItemProgress()), ticket.status)
        current = progress.at(stage)
        if quantity <= current:
            return None
        if order.status == "CLOSED" or await SqlAlchemyHandoverReader(self._session).has_handover(
            order.id, kind="SERVED"
        ):
            raise KitchenTransitionConflict("El pedido ya fue entregado.")

        limit = item.quantity
        if stage == "READY":
            limit = progress.started
        elif stage == "DELIVERED" and not direct:
            limit = progress.ready
        if quantity != current + 1 or quantity > limit:
            raise KitchenTransitionConflict(
                "La unidad todavía no está disponible para esta acción."
            )

        self._session.add(
            ItemServiceEventModel(
                item_id=item_id, stage=stage, quantity=quantity, actor_id=actor.user_id
            )
        )
        await self._session.flush()

        repository = SqlAlchemyKitchenRepository(self._session)
        if stage == "STARTED" and ticket.status == "RECEIVED":
            await repository.start(ticket.id, actor_id=actor.user_id)
        elif stage == "READY":
            counts[item_id] = ItemProgress(progress.started, quantity, progress.delivered)
            if all(
                not line.requires_kitchen
                or counts.get(line.id, ItemProgress()).ready == line.quantity
                for line in items
            ):
                await repository.mark_ready(ticket.id, actor_id=actor.user_id)
        elif stage == "DELIVERED":
            counts[item_id] = ItemProgress(progress.started, progress.ready, quantity)
            if all(
                counts.get(line.id, ItemProgress()).delivered == line.quantity for line in items
            ):
                await record_completed_table_service(
                    self._session, order_id=order.id, actor_id=actor.user_id
                )
                if order.table_id is not None and order.table_account_id is not None:
                    return order.table_id, order.table_account_id
        return None
