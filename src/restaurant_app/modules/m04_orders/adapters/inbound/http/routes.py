"""M04 registration, review, confirmation and ownership reads."""

from datetime import date, datetime, time, timedelta
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Header, HTTPException, Query, status

from restaurant_app.core.dependencies import DatabaseSession
from restaurant_app.core.realtime import realtime_hub
from restaurant_app.modules.administration.settings import enabled_modalities
from restaurant_app.modules.m01_access.public import (
    CurrentPrincipal,
    Principal,
    RoleCode,
    read_user_display_names,
)
from restaurant_app.modules.m04_orders.adapters.inbound.http.dependencies import (
    OrderAdmin,
    OrderReviewer,
    OrderTableOccupancy,
    confirm_order_handler,
    create_order_handler,
    create_waiter_order_handler,
)
from restaurant_app.modules.m04_orders.adapters.inbound.http.schemas import (
    ConfirmOrderRequest,
    DecisionRequest,
    ManualOrderCreateRequest,
    OrderCreateRequest,
    OrderResponse,
    WaiterOrderCreateRequest,
)
from restaurant_app.modules.m04_orders.adapters.outbound import SqlAlchemyOrderRepository
from restaurant_app.modules.m04_orders.application.use_cases.cancel_order import CancelOrder
from restaurant_app.modules.m04_orders.application.use_cases.decide_order import DecideOrder
from restaurant_app.modules.m04_orders.application.use_cases.get_order import GetOrder, ListOrders
from restaurant_app.modules.m04_orders.domain.entities import Channel, Order

router = APIRouter(prefix="/orders", tags=["M04 requests"])
RequestKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


async def _order_responses(
    orders: list[Order], actor: Principal, session: DatabaseSession
) -> list[OrderResponse]:
    actor_names = None
    if actor.has_any_role(RoleCode.WAITER, RoleCode.ADMIN, RoleCode.CASHIER):
        user_ids = {
            user_id
            for order in orders
            for user_id in (
                order.registered_by_user_id,
                order.decided_by_user_id,
                order.confirmed_by_user_id,
            )
            if user_id is not None
        }
        actor_names = await read_user_display_names(session, user_ids)
    return [OrderResponse.from_domain(order, actor_names=actor_names) for order in orders]


async def _ensure_modality_enabled(session: DatabaseSession, modality: str) -> None:
    allowed = await enabled_modalities(session)
    if modality not in allowed:
        labels = {
            "LOCAL": "Atención en salón",
            "PICKUP": "Recojo en tienda",
            "DELIVERY": "Delivery",
        }
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"La modalidad {labels.get(modality, modality)} está temporalmente deshabilitada.",
        )


@router.post("", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_app_request(
    payload: OrderCreateRequest,
    request_key: RequestKey,
    actor: CurrentPrincipal,
    session: DatabaseSession,
) -> OrderResponse:
    await _ensure_modality_enabled(session, payload.modality.value)
    order = await create_order_handler(session)(
        actor=actor,
        request_key=request_key,
        modality=payload.modality,
        channel=Channel.APP,
        items=tuple(item.to_domain() for item in payload.items),
        table_id=payload.table_id,
        delivery_address=payload.delivery_address,
        contact_name=payload.contact_name,
        contact_phone=payload.contact_phone,
        preferred_payment_method=payload.preferred_payment_method,
    )
    await realtime_hub.notify_order_event(
        "order.created",
        order_id=order.id,
        customer_user_id=order.customer_user_id,
        guest_session_id=order.guest_session_id,
        extra={"status": order.status, "modality": order.modality.value},
    )
    return OrderResponse.from_domain(order)


@router.post("/manual", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_manual_request(
    payload: ManualOrderCreateRequest,
    request_key: RequestKey,
    actor: OrderAdmin,
    session: DatabaseSession,
) -> OrderResponse:
    await _ensure_modality_enabled(session, payload.modality.value)
    order = await create_order_handler(session)(
        actor=actor,
        request_key=request_key,
        modality=payload.modality,
        channel=payload.channel,
        items=tuple(item.to_domain() for item in payload.items),
        table_id=payload.table_id,
        delivery_address=payload.delivery_address,
        contact_name=payload.contact_name,
        contact_phone=payload.contact_phone,
        preferred_payment_method=payload.preferred_payment_method,
    )
    await realtime_hub.notify_order_event(
        "order.created",
        order_id=order.id,
        customer_user_id=order.customer_user_id,
        guest_session_id=order.guest_session_id,
        extra={"status": order.status, "modality": order.modality.value},
    )
    return (await _order_responses([order], actor, session))[0]


@router.post("/waiter", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_waiter_order(
    payload: WaiterOrderCreateRequest,
    request_key: RequestKey,
    actor: OrderReviewer,
    session: DatabaseSession,
) -> OrderResponse:
    order = await create_waiter_order_handler(session)(
        actor=actor,
        request_key=request_key,
        table_id=payload.table_id,
        items=tuple(item.to_domain() for item in payload.items),
    )
    await realtime_hub.notify_order_event(
        "order.created",
        order_id=order.id,
        customer_user_id=order.customer_user_id,
        guest_session_id=order.guest_session_id,
        extra={"status": order.status, "modality": order.modality.value},
    )
    return (await _order_responses([order], actor, session))[0]


@router.get("", response_model=list[OrderResponse])
async def list_requests(
    actor: CurrentPrincipal,
    session: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=300)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    since: date | None = None,
    until: date | None = None,
) -> list[OrderResponse]:
    lima = ZoneInfo("America/Lima")
    since_dt = datetime.combine(since, time.min, lima) if since is not None else None
    until_dt = (
        datetime.combine(until + timedelta(days=1), time.min, lima)
        if until is not None and until < date.max
        else None
    )
    orders = await ListOrders(SqlAlchemyOrderRepository(session))(
        actor=actor,
        limit=limit,
        offset=offset,
        since=since_dt,
        until=until_dt,
    )
    return await _order_responses(orders, actor, session)


@router.get("/{order_id}", response_model=OrderResponse)
async def get_request(
    order_id: UUID, actor: CurrentPrincipal, session: DatabaseSession
) -> OrderResponse:
    order = await GetOrder(SqlAlchemyOrderRepository(session))(actor=actor, order_id=order_id)
    return (await _order_responses([order], actor, session))[0]


@router.post("/{order_id}/decision", response_model=OrderResponse)
async def decide_request(
    order_id: UUID,
    payload: DecisionRequest,
    actor: OrderReviewer,
    session: DatabaseSession,
) -> OrderResponse:
    order = await DecideOrder(SqlAlchemyOrderRepository(session), OrderTableOccupancy(session))(
        actor=actor,
        order_id=order_id,
        approved=payload.approved,
        table_verified=payload.table_verified,
    )
    await realtime_hub.notify_order_event(
        "order.updated",
        order_id=order.id,
        customer_user_id=order.customer_user_id,
        guest_session_id=order.guest_session_id,
        extra={"status": order.status},
    )
    return (await _order_responses([order], actor, session))[0]


@router.post("/{order_id}/confirm", response_model=OrderResponse)
async def confirm_request(
    order_id: UUID,
    request_key: RequestKey,
    actor: OrderReviewer,
    session: DatabaseSession,
    payload: ConfirmOrderRequest | None = None,
) -> OrderResponse:
    order = await confirm_order_handler(session)(
        actor=actor,
        order_id=order_id,
        request_key=request_key,
        skip_advance=bool(payload and payload.skip_advance),
    )
    await realtime_hub.notify_order_event(
        "order.confirmed",
        order_id=order.id,
        customer_user_id=order.customer_user_id,
        guest_session_id=order.guest_session_id,
        extra={"status": order.status},
    )
    return (await _order_responses([order], actor, session))[0]


@router.post("/{order_id}/cancel", response_model=OrderResponse)
async def cancel_request(
    order_id: UUID,
    actor: OrderReviewer,
    session: DatabaseSession,
) -> OrderResponse:
    order = await CancelOrder(session)(actor=actor, order_id=order_id)
    await realtime_hub.notify_order_event(
        "order.updated",
        order_id=order.id,
        customer_user_id=order.customer_user_id,
        guest_session_id=order.guest_session_id,
        extra={"status": order.status},
    )
    return (await _order_responses([order], actor, session))[0]
