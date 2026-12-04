"""M05 endpoints for existing confirmed-order kitchen tickets."""

from uuid import UUID

from fastapi import APIRouter

from restaurant_app.core.dependencies import DatabaseSession
from restaurant_app.core.realtime import realtime_hub
from restaurant_app.modules.m01_access.public import CurrentPrincipal
from restaurant_app.modules.m05_kitchen.adapters.inbound.http.dependencies import (
    KitchenPrincipal,
    kitchen_handler,
)
from restaurant_app.modules.m05_kitchen.adapters.inbound.http.schemas import (
    AdvanceItemRequest,
    DeliverItemRequest,
    KitchenTicketResponse,
    ReadyRequest,
)
from restaurant_app.modules.m05_kitchen.adapters.outbound.item_service import (
    DirectItem,
    SqlAlchemyItemService,
    read_item_progress,
)
from restaurant_app.modules.m05_kitchen.application.use_cases.manage_tickets import (
    KitchenModality,
    KitchenTicketView,
)
from restaurant_app.modules.m06_payments.public import settle_paid_table_after_delivery

router = APIRouter(prefix="/kitchen/tickets", tags=["M05 kitchen"])


async def _ticket_views(
    session: DatabaseSession, views: list[KitchenTicketView]
) -> list[KitchenTicketResponse]:
    progress = await read_item_progress(
        session, [line.item_id for view in views for line in view.lines if line.item_id is not None]
    )
    return [KitchenTicketResponse.from_view(view, progress) for view in views]


@router.get("/tables/{table_id}/direct", response_model=list[DirectItem])
async def list_direct_items(
    table_id: UUID, actor: CurrentPrincipal, session: DatabaseSession
) -> list[DirectItem]:
    return await SqlAlchemyItemService(session).list_direct(actor, table_id)


@router.put("/tables/{table_id}/direct/{item_id}", response_model=list[DirectItem])
async def deliver_direct_item(
    table_id: UUID,
    item_id: UUID,
    body: DeliverItemRequest,
    actor: CurrentPrincipal,
    session: DatabaseSession,
) -> list[DirectItem]:
    service = SqlAlchemyItemService(session)
    completed = await service.advance(
        actor=actor, item_id=item_id, stage="DELIVERED", quantity=body.quantity, table_id=table_id
    )
    if completed is not None:
        assert actor.user_id is not None
        await settle_paid_table_after_delivery(
            session, table_id=completed[0], account_id=completed[1], actor_id=actor.user_id
        )
    return await service.list_direct(actor, table_id)


@router.put("/{ticket_id}/items/{item_id}", response_model=KitchenTicketResponse)
async def advance_kitchen_item(
    ticket_id: UUID,
    item_id: UUID,
    body: AdvanceItemRequest,
    actor: KitchenPrincipal,
    session: DatabaseSession,
) -> KitchenTicketResponse:
    completed = await SqlAlchemyItemService(session).advance(
        actor=actor, item_id=item_id, stage=body.stage, quantity=body.quantity, ticket_id=ticket_id
    )
    view = await kitchen_handler(session).get_ticket(actor=actor, ticket_id=ticket_id)
    await realtime_hub.notify_order_event_from_db(
        session,
        "kitchen.updated",
        order_id=view.ticket.order_id,
        extra={"ticket_id": str(view.ticket.id), "kitchen_status": view.ticket.status.value},
    )
    response = (await _ticket_views(session, [view]))[0]
    if completed is not None:
        assert actor.user_id is not None
        await settle_paid_table_after_delivery(
            session, table_id=completed[0], account_id=completed[1], actor_id=actor.user_id
        )
    return response


@router.get("", response_model=list[KitchenTicketResponse])
async def list_kitchen_tickets(
    actor: KitchenPrincipal, session: DatabaseSession, modality: KitchenModality | None = None
) -> list[KitchenTicketResponse]:
    views = await kitchen_handler(session).list_tickets(actor=actor, modality=modality)
    return await _ticket_views(session, views)


@router.get("/{ticket_id}", response_model=KitchenTicketResponse)
async def get_kitchen_ticket(
    ticket_id: UUID, actor: KitchenPrincipal, session: DatabaseSession
) -> KitchenTicketResponse:
    view = await kitchen_handler(session).get_ticket(actor=actor, ticket_id=ticket_id)
    return (await _ticket_views(session, [view]))[0]


@router.post("/{ticket_id}/start", response_model=KitchenTicketResponse)
async def start_kitchen_ticket(
    ticket_id: UUID, actor: KitchenPrincipal, session: DatabaseSession
) -> KitchenTicketResponse:
    view = await kitchen_handler(session).start(actor=actor, ticket_id=ticket_id)
    await realtime_hub.notify_order_event_from_db(
        session,
        "kitchen.updated",
        order_id=view.ticket.order_id,
        extra={"ticket_id": str(view.ticket.id), "kitchen_status": view.ticket.status.value},
    )
    return (await _ticket_views(session, [view]))[0]


@router.post("/{ticket_id}/ready", response_model=KitchenTicketResponse)
async def mark_kitchen_ticket_ready(
    ticket_id: UUID, body: ReadyRequest, actor: KitchenPrincipal, session: DatabaseSession
) -> KitchenTicketResponse:
    view = await kitchen_handler(session).mark_ready(
        actor=actor, ticket_id=ticket_id, all_items_prepared=body.all_items_prepared
    )
    await realtime_hub.notify_order_event_from_db(
        session,
        "kitchen.updated",
        order_id=view.ticket.order_id,
        extra={"ticket_id": str(view.ticket.id), "kitchen_status": view.ticket.status.value},
    )
    return (await _ticket_views(session, [view]))[0]
